"""Durable submission and fenced, idempotent sale commit."""

import asyncio
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from random import uniform
from time import monotonic
from typing import Any
from uuid import uuid4

from bson import BSON
from pymongo import ReadPreference, timeout
from pymongo.errors import DuplicateKeyError, PyMongoError
from pymongo.read_concern import ReadConcern
from pymongo.write_concern import WriteConcern

from backend.modules.billing.checkout import SubmitCheckout, fence_checkout_inputs, fingerprint, prepare_checkout, verify_quote
from backend.modules.billing.repository import BILLING_CONFIGURATION, CHECKOUT_ATTEMPTS, CHECKOUT_KEYS
from backend.modules.invoices.dto import InvoiceResponse
from backend.modules.invoices.service import InvoiceService
from backend.monitoring.events import emit
from backend.shared.database.transactions import SessionDatabase
from backend.shared.exceptions.app_exceptions import AppException, ConflictException, NotFoundException
from backend.shared.middleware.auth_guard import AuthenticatedUser

ATTEMPTS = CHECKOUT_ATTEMPTS
KEYS = CHECKOUT_KEYS
DURABLE = WriteConcern(w="majority", j=True, wtimeout=2500)


class CommitUnresolved(Exception):
    """The attempt remains recoverable through its authoritative record."""


class CheckoutQueueTimeout(CommitUnresolved):
    """The sale has a durable claim but did not enter its transaction."""


async def checkout_transaction(client, callback, *, stage: str):
    started = monotonic()
    deadline = started + 5
    async with client.start_session() as session:
        for attempt in range(3):
            sent_commit = False
            try:
                with timeout(max(0.001, deadline - monotonic())):
                    await session.start_transaction(
                        read_concern=ReadConcern("snapshot"), write_concern=DURABLE,
                        read_preference=ReadPreference.PRIMARY, max_commit_time_ms=2000,
                    )
                    result = await callback(session)
                sent_commit = True
                while monotonic() < deadline:
                    try:
                        with timeout(max(0.001, deadline - monotonic())):
                            await session.commit_transaction()
                        emit("database", "INFO", __name__, "billing.transaction", outcome="committed",
                             stage=stage, duration_ms=(monotonic() - started) * 1000)
                        return result
                    except PyMongoError as exc:
                        if not exc.has_error_label("UnknownTransactionCommitResult"):
                            raise
                        emit("database", "WARNING", __name__, "billing.transaction_retry", stage="commit")
                        await asyncio.sleep(uniform(0.02, 0.05))
                raise CommitUnresolved()
            except (AppException, DuplicateKeyError):
                if session.in_transaction:
                    await session.abort_transaction()
                raise
            except PyMongoError as exc:
                transient = exc.has_error_label("TransientTransactionError")
                if sent_commit and (not transient or exc.has_error_label("UnknownTransactionCommitResult")):
                    raise CommitUnresolved() from exc
                if session.in_transaction:
                    await session.abort_transaction()
                if not transient or attempt == 2 or monotonic() >= deadline:
                    raise CommitUnresolved() from exc
                emit("database", "WARNING", __name__, "billing.transaction_retry", stage="body", retry=attempt + 1)
                await asyncio.sleep(uniform(0.01, 0.03) * (2 ** attempt))
            except TimeoutError as exc:
                raise CommitUnresolved() from exc
    raise CommitUnresolved()


class CheckoutCommit:
    def __init__(self, db: Any, *, sale_gate: asyncio.Lock | None = None):
        self.db = db
        self.sale_gate = sale_gate
        self.attempts = db[ATTEMPTS].with_options(read_concern=ReadConcern("majority"), write_concern=DURABLE)
        self.keys = db[KEYS].with_options(read_concern=ReadConcern("majority"), write_concern=DURABLE)

    async def status(self, attempt_id: str, actor: AuthenticatedUser) -> dict:
        current = await self.attempts.find_one({"_id": attempt_id})
        if not current or current["actor"] != actor.user_id:
            raise NotFoundException("This checkout attempt is not available.")
        if current["status"] == "committed":
            try:
                invoice = await InvoiceService(self.db).get_invoice(current["invoice_id"])
            except NotFoundException as exc:
                raise AppException("This committed invoice was removed.", status_code=410) from exc
            return {"status": "committed", "invoice": InvoiceResponse.from_mongo_doc(invoice).model_dump(mode="json")}
        return self._unresolved_summary(current)

    def _unresolved_summary(self, record: dict) -> dict:
        return {"status": record["status"], "checkout_attempt_id": record["_id"],
                "cart_revision": record["revision"], "message": record.get("message"),
                "updated_at": record["updated_at"].isoformat()}

    async def unresolved(self, actor: AuthenticatedUser) -> list[dict]:
        rows = await self.attempts.find({"actor": actor.user_id, "$or": [
            {"status": {"$in": ["processing", "review"]}},
            {"status": "committed", "acknowledged_at": None},
        ]}, {
            "status": 1, "revision": 1, "message": 1, "updated_at": 1,
        }).sort("updated_at", -1).limit(50).to_list(length=50)
        return [self._unresolved_summary(row) for row in rows]

    async def acknowledge(self, attempt_id: str, actor: AuthenticatedUser) -> None:
        await self.attempts.update_one({"_id": attempt_id, "actor": actor.user_id, "status": "committed", "acknowledged_at": None},
            {"$set": {"acknowledged_at": datetime.now(timezone.utc)}})

    async def resume(self, attempt_id: str, actor: AuthenticatedUser) -> tuple[int, dict]:
        record = await self.attempts.find_one({"_id": attempt_id, "actor": actor.user_id})
        if not record:
            raise NotFoundException("This checkout attempt is not available.")
        if record["status"] != "processing":
            return 200, await self.status(attempt_id, actor)
        if record.get("lease_until") and record["lease_until"] > datetime.now(timezone.utc):
            return 202, self._unresolved_summary(record)
        request = SubmitCheckout.model_validate(record["request"])
        emit("business", "INFO", __name__, "billing.checkout_resume", stage="server")
        return await self.submit(request, str(uuid4()), actor)

    async def abandon(self, attempt_id: str, actor: AuthenticatedUser) -> tuple[int, dict]:
        async def close(session):
            transaction = SessionDatabase(self.db, session)
            current = await transaction[ATTEMPTS].find_one({"_id": attempt_id, "actor": actor.user_id})
            if not current:
                raise NotFoundException("This checkout attempt is not available.")
            if current["status"] in {"committed", "abandoned"}:
                return current["status"]
            if current["status"] == "review":
                raise ConflictException("Review records issued after the backup before closing this checkout.")
            now = datetime.now(timezone.utc)
            if current.get("lease_until") and current["lease_until"] > now:
                raise ConflictException("This checkout may still be saving. Check the outcome again shortly.")
            if await transaction["invoices"].find_one({"checkout_attempt_id": attempt_id}, {"_id": 1}):
                emit("business", "CRITICAL", __name__, "billing.sale_invariant", reason="attempt_receipt_mismatch")
                raise CommitUnresolved()
            await transaction[ATTEMPTS].update_one({"_id": attempt_id, "claim": current["claim"]}, {
                "$inc": {"claim": 1}, "$set": {"status": "abandoned", "updated_at": now, "message": None},
                "$unset": {"request": "", "lease_until": ""},
            })
            return "abandoned"

        try:
            outcome = await checkout_transaction(self.db.client, close, stage="abandon")
        except CommitUnresolved:
            return 202, {"status": "processing", "checkout_attempt_id": attempt_id}
        emit("business", "INFO", __name__, "billing.checkout_abandon", outcome=outcome)
        return 200, await self.status(attempt_id, actor)

    async def submit(self, request: SubmitCheckout, key: str, actor: AuthenticatedUser) -> tuple[int, dict]:
        sale = request.sale
        attempt_id = str(sale.checkout_attempt_id)
        digest = fingerprint(sale.fingerprint_values())
        key_id = sha256(key.encode()).hexdigest()
        now = datetime.now(timezone.utc)
        binding = {"_id": key_id, "attempt_id": attempt_id, "fingerprint": digest, "actor": actor.user_id}

        async def register(session):
            transaction = SessionDatabase(self.db, session)
            existing_key = await transaction[KEYS].find_one({"_id": key_id})
            if existing_key and any(existing_key.get(field) != value for field, value in binding.items()):
                raise ConflictException("This retry key belongs to a different sale.")
            current = await transaction[ATTEMPTS].find_one({"_id": attempt_id})
            if current:
                if current["actor"] != actor.user_id:
                    raise NotFoundException("This checkout attempt is not available.")
                if current["status"] == "review":
                    raise ConflictException("This checkout was restored from backup and needs reconciliation.")
                if current["fingerprint"] != digest:
                    if current["status"] != "rejected" or current["revision"] >= sale.cart_revision or existing_key:
                        raise ConflictException("Resolve the previous checkout before confirming these changes.")
                elif current["status"] in ("committed", "rejected", "abandoned"):
                    if existing_key is None:
                        await transaction[KEYS].insert_one(binding)
                    return current["status"]
                elif current.get("lease_until") and current["lease_until"] > now:
                    if existing_key is None:
                        await transaction[KEYS].insert_one(binding)
                    return "processing"

            if existing_key is None:
                await transaction[KEYS].insert_one(binding)
            claim = (current["claim"] if current else 0) + 1
            record = {"actor": actor.user_id, "revision": sale.cart_revision, "fingerprint": digest,
                      "claim": claim, "status": "processing", "lease_until": now + timedelta(seconds=12),
                      "updated_at": now, "request": request.model_dump(mode="json"), "message": None}
            if len(BSON.encode({"_id": attempt_id, **record})) > 2 * 1024 * 1024:
                raise AppException("This checkout attempt exceeds the supported storage size.", status_code=413)
            if current:
                await transaction[ATTEMPTS].update_one({"_id": attempt_id}, {"$set": record})
            else:
                await transaction[ATTEMPTS].insert_one({"_id": attempt_id, **record})
            return claim

        try:
            claim = await checkout_transaction(self.db.client, register, stage="claim")
        except (CommitUnresolved, DuplicateKeyError):
            return 202, {"status": "processing", "checkout_attempt_id": attempt_id}
        if claim in ("committed", "rejected", "abandoned"):
            emit("business", "INFO", __name__, "billing.sale_replay", outcome=claim)
            return 200, await self.status(attempt_id, actor)
        if claim == "processing":
            return 202, {"status": "processing", "checkout_attempt_id": attempt_id}

        async def commit(session):
            transaction = SessionDatabase(self.db, session)
            claim_filter = {"_id": attempt_id, "claim": claim, "status": "processing"}
            claimed = await transaction[ATTEMPTS].update_one(claim_filter, {"$set": {"sale_started_at": datetime.now(timezone.utc)}})
            if not claimed.matched_count:
                raise CommitUnresolved()
            prepared = await prepare_checkout(transaction, sale, actor)
            verify_quote(request.quote_ref, sale, prepared, actor)
            configuration = prepared.configuration
            service = InvoiceService(self.db)
            totals = {field: getattr(prepared.result, field) for field in ("subtotal", "cgst", "sgst", "igst", "total")}
            invoice = await service._do_billing_writes(
                prepared.invoice, list(prepared.result.items), totals, prepared.products,
                prepared.numbering.get("prefix") or "INV",
                prepared.numbering.get("numbering_reset") or "financial_year", session,
                calculation=prepared.result.calculation, invoice_settings=prepared.numbering,
                checkout_attempt_id=attempt_id,
            )
            await fence_checkout_inputs(transaction, sale)
            fenced = await transaction[BILLING_CONFIGURATION].update_one({
                "_id": "active", "pricing_generation": configuration.pricing_generation,
                "restore_generation": configuration.restore_generation,
            }, {"$inc": {"sale_fence": 1}})
            if not fenced.matched_count:
                raise ConflictException("Billing rules changed. Review a new quote.")
            await transaction[ATTEMPTS].update_one(claim_filter, {
                "$set": {"status": "committed", "invoice_id": invoice.id, "updated_at": datetime.now(timezone.utc)},
                "$unset": {"request": "", "lease_until": ""},
            })
            return InvoiceResponse.from_mongo_doc(invoice)

        try:
            invoice = await self._commit_sale(commit)
        except AppException as exc:
            try:
                rejected = await self.attempts.update_one({"_id": attempt_id, "claim": claim, "status": "processing"},
                    {"$set": {"status": "rejected", "message": exc.user_message, "updated_at": datetime.now(timezone.utc)},
                     "$unset": {"lease_until": "", "request": ""}})
            except PyMongoError:
                return 202, {"status": "processing", "checkout_attempt_id": attempt_id}
            if not rejected.matched_count:
                return 202, {"status": "processing", "checkout_attempt_id": attempt_id}
            emit("business", "WARNING", __name__, "billing.sale_rejected", status=exc.status_code)
            return 409, {"status": "rejected", "message": exc.user_message, "checkout_attempt_id": attempt_id}
        except DuplicateKeyError:
            emit("business", "CRITICAL", __name__, "billing.sale_invariant", reason="invoice_constraint")
            return 202, {"status": "processing", "checkout_attempt_id": attempt_id}
        except CheckoutQueueTimeout:
            return 202, {"status": "processing", "checkout_attempt_id": attempt_id}
        except CommitUnresolved:
            emit("database", "WARNING", __name__, "billing.sale_uncertain", reason="commit_unknown")
            return 202, {"status": "processing", "checkout_attempt_id": attempt_id}

        emit("business", "INFO", __name__, "billing.sale_committed", outcome="success")
        return 201, {"status": "committed", "invoice": invoice.model_dump(mode="json")}

    async def _commit_sale(self, callback):
        gate = self.sale_gate
        if gate is None:
            return await checkout_transaction(self.db.client, callback, stage="sale")

        # The process-local queue reduces collisions on the shared invoice counter.
        # MongoDB still owns the durable claim and all sale and policy write fences.
        started = monotonic()
        try:
            await asyncio.wait_for(gate.acquire(), timeout=1.5)
        except TimeoutError as exc:
            emit("database", "WARNING", __name__, "billing.sale_queue_timeout", stage="sale")
            raise CheckoutQueueTimeout() from exc
        try:
            waited = (monotonic() - started) * 1000
            if waited >= 25:
                emit("database", "INFO", __name__, "billing.sale_queue_wait", stage="sale", duration_ms=waited)
            return await checkout_transaction(self.db.client, callback, stage="sale")
        finally:
            gate.release()


async def record_checkout_health(db: Any) -> None:
    attempts = db[ATTEMPTS].with_options(read_concern=ReadConcern("majority"))
    pending = {"status": {"$in": ["processing", "review"]}}
    now = datetime.now(timezone.utc)
    with timeout(1):
        total = await attempts.count_documents(pending)
        aged = await attempts.count_documents({**pending, "updated_at": {"$lt": now - timedelta(minutes=2)}})
        oldest = await attempts.find_one(pending, {"updated_at": 1}, sort=[("updated_at", 1)]) if total else None
    age = (now - oldest["updated_at"]).total_seconds() if oldest else None
    emit("business", "INFO", __name__, "billing.checkout_health", count=total, rows=aged, oldest_seconds=age)
