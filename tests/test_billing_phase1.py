import asyncio
import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import os
from uuid import uuid4
from unittest.mock import AsyncMock

import httpx
from bson.decimal128 import Decimal128
from fastapi import FastAPI
from pymongo import AsyncMongoClient
from pymongo.monitoring import CommandListener
from pydantic import ValidationError
import pytest

from backend.config.database import get_db, init_db_indexes
from backend.config.settings import get_settings
from backend.modules.backup.routes import router as backup_router
from backend.modules.billing.calculator import PricedLine, calculate_invoice
from backend.modules.billing.checkout import fingerprint
from backend.modules.billing import commit as checkout_commit
from backend.modules.billing.models import (
    BillingConfiguration, CalculationRevision, LineDiscountStage, PriceOverride,
    PricingProfile, PricingRevision, ProfileRate, SellingRate, TaxContext,
)
from backend.modules.billing.pricing import CatalogRate, PriceResolver
from backend.modules.billing.repository import BILLING_CONFIGURATION, CHECKOUT_ATTEMPTS, BillingRepository
from backend.modules.billing.routes import billing_status, router as billing_router
from backend.modules.invoices.models import InvoiceDoc
from backend.modules.invoices.repository import InvoiceRepository
from backend.modules.invoices.routes import create_invoice, router as invoice_router
from backend.modules.products.models import ProductDoc
from backend.modules.settings.repository import SettingsRepository
from backend.modules.templates.service import InvoiceTemplateService
from backend.shared.exceptions.app_exceptions import ConflictException, ValidationException
from backend.shared.middleware.auth_guard import AuthenticatedUser, get_current_user
from backend.shared.middleware.error_handler import register_exception_handlers


def approved():
    return dict(approval_reference="phase-0-fixture", approved_by="fixture-owner", approved_at=datetime.now(timezone.utc))


@pytest.mark.asyncio
async def test_production_flag_blocks_legacy_checkout_when_policy_is_missing(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    monkeypatch.setattr(settings, "BILLING_PRODUCTION_ENABLED", True)
    monkeypatch.setattr(BillingRepository, "get_active_pair", AsyncMock(return_value=(None, None, None)))
    actor = AuthenticatedUser(user_id="cashier", username="cashier", token_version=0, role="operator")

    database = type("ReplicaFixture", (), {"command": AsyncMock(return_value={"setName": "rs0", "isWritablePrimary": True})})()
    readiness = await billing_status(database, actor)
    assert readiness["issues"] == ["policy_missing"]
    assert readiness["checkout_blocked"] is True
    with pytest.raises(ConflictException):
        await create_invoice(None, None)


@pytest.mark.asyncio
@pytest.mark.parametrize(("hello", "issue"), [
    ({"isWritablePrimary": True}, "replica_set_required"),
    ({"setName": "shop", "isWritablePrimary": False}, "primary_required"),
    ({"setName": "shop", "isWritablePrimary": True}, None),
])
async def test_legacy_checkout_reports_database_readiness(monkeypatch, hello, issue):
    monkeypatch.setattr(get_settings(), "ENVIRONMENT", "development")
    monkeypatch.setattr(BillingRepository, "get_active_pair", AsyncMock(return_value=(None, None, None)))
    database = type("TopologyFixture", (), {"command": AsyncMock(return_value=hello)})()
    actor = AuthenticatedUser(user_id="cashier", username="cashier", token_version=0, role="operator")

    status = await billing_status(database, actor)
    assert status["active"] is False
    assert status["checkout_blocked"] is (issue is not None)
    if issue:
        assert issue in status["issues"]


def rate(amount, basis="exclusive"):
    return SellingRate(amount=Decimal(amount), basis=basis)


def line(pricing, catalog, qty=1, gst="18", profile=None):
    product = CatalogRate("product", "pcs", "catalog-revision", catalog)
    return PricedLine(id="line-1", product_id="product", description="Tea", hsn="0902", qty=qty,
                      unit="pcs", gst_percent=Decimal(gst), pricing=PriceResolver(pricing, profile).resolve(product))


def context(place="32"):
    return TaxContext(seller_state="32", place_of_supply=place, source="verified_destination")


@pytest.mark.parametrize(
    "amount,basis,qty,gst,place,expected",
    [
        ("500", "exclusive", 2, "18", "32", "1180.00"),  # C01
        ("500", "exclusive", 2, "18", "27", "1180.00"),  # C02
        ("100.055", "exclusive", 1, "18", "32", "118.06"),   # C03/C04
        ("100.06", "exclusive", 1, "18", "27", "118.08"),    # C05
        ("118", "inclusive", 1, "18", "32", "118.00"),  # C06
        ("100", "inclusive", 1, "18", "32", "100.01"),  # C07
        ("19.99", "exclusive", 3, "0", "32", "59.97"),  # C09
        ("10.004", "exclusive", 3, "18", "32", "35.41"),    # C11
        ("0.50", "exclusive", 1, "18", "32", "0.60"),   # C15
        ("1.16", "inclusive", 4, "28", "32", "4.64"),   # C16
        ("1", "inclusive", 1000, "18", "32", "1000.06"),    # C17
        ("0.99", "inclusive", 10000, "18", "32", "9900.20"), # C18
        ("1", "inclusive", 10000, "18", "32", "10000.50"),    # C19
    ],
)
def test_saved_compatibility(amount, basis, qty, gst, place, expected):
    pricing = PricingRevision(**approved())
    result = calculate_invoice(
        [line(pricing, rate(amount, basis), qty, gst)], pricing, CalculationRevision(**approved()), context(place),
    )
    assert result.total == Decimal(expected)
    assert result.total == result.subtotal + result.cgst + result.sgst + result.igst
    if place != "32":
        assert result.cgst == result.sgst == 0
        assert result.igst > 0


def local_offer():
    return PricingRevision(**approved(), profiles=(
        PricingProfile(id="local", name="Local Offer", rates=(
            ProfileRate(product_id="product", unit="pcs", rate=rate("88")),
        )),
    ))


def test_profile_fallback_override_and_discount():
    pricing = local_offer()
    resolver = PriceResolver(pricing, "local")
    assert resolver.resolve(CatalogRate("unlisted", "pcs", "catalog-revision", rate("50"))).source == "catalog_fallback"
    catalog = CatalogRate("product", "pcs", "catalog-revision", rate("100"))
    override = PriceOverride(rate=rate("85"), reason="Authorized special sale")
    with pytest.raises(ValidationException):
        resolver.resolve(catalog, override=override)
    with pytest.raises(ValidationException):
        resolver.resolve(None, manual_rate=rate("85"))
    with pytest.raises(ValidationException):
        PriceResolver(pricing, "inactive")
    applied = resolver.resolve(catalog, override=override, authorized_override_actor="fixture-owner")
    assert applied.rate.amount == 85
    assert applied.prior_rate.amount == 88 and applied.prior_source == "profile"

    item = line(pricing, rate("100"), qty=10, profile="local")
    for percent, expected in [(None, "1038.40"), (5, "986.48"), (10, "934.56")]:
        stage = None if percent is None else LineDiscountStage(percent=percent)
        result = calculate_invoice([item], pricing, CalculationRevision(**approved(), line_discount=stage), context())
        assert result.total == Decimal(expected)
        assert result.items[0].calculation.pricing.profile_name == "Local Offer"


def test_mixed_rates_and_verified_place_of_supply():
    pricing, policy = PricingRevision(**approved()), CalculationRevision(**approved())
    first = line(pricing, rate("100"), qty=2, gst="5")
    second = line(pricing, rate("199.99")).model_copy(update={"id": "line-2"})
    mixed = calculate_invoice([first, second], pricing, policy, context())
    assert (mixed.subtotal, mixed.cgst, mixed.sgst, mixed.total) == (Decimal("399.99"), 23, 23, Decimal("445.99"))
    local = calculate_invoice([line(pricing, rate("100"))], pricing, policy, context())
    assert (local.cgst, local.sgst, local.igst, local.total) == (9, 9, 0, 118)
    with pytest.raises(ValidationError):
        TaxContext(seller_state="32", place_of_supply=None, source="verified_destination")
    with pytest.raises(ValidationError):
        line(pricing, rate("100"), qty=Decimal("1.5"))


@pytest.mark.asyncio
async def test_versioned_invoice_read_print_and_backup_restore():
    uri = os.getenv("BILLING_TEST_MONGO_URI")
    if not uri:
        pytest.skip("Provide an isolated replica set URI to exercise billing persistence")
    assert uri.startswith("mongodb://127.0.0.1:")
    async with AsyncMongoClient(uri, tz_aware=True, serverSelectionTimeoutMS=5000) as client:
        db = client[f"billing_phase1_test_{uuid4().hex}"]
        app = FastAPI()
        register_exception_handlers(app)
        app.include_router(invoice_router, prefix="/api")
        app.include_router(backup_router, prefix="/api")
        app.dependency_overrides[get_db] = lambda: db
        app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(
            user_id="fixture-owner", username="fixture", token_version=0, role="billing_owner",
        )
        try:
            await init_db_indexes(db)
            await InvoiceTemplateService(db).seed_default_templates_if_missing()
            revisions = BillingRepository(db)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as http:
                historical_id = str(uuid4())
                await db["invoices"].insert_one({
                    "_id": historical_id, "invoice_no": "LEG-00008", "invoice_date": datetime.now(timezone.utc),
                    "customer_name": "Historical fixture", "subtotal": Decimal128("100.00"),
                    "igst": Decimal128("18.00"), "total": Decimal128("118.00"),
                    "items": [{"id": "historical-line", "description": "Tea", "hsn": "0902",
                               "qty": 1, "rate": Decimal128("100.0041"), "gst_rate": 18.0,
                               "cgst_amt": Decimal128("9.00"), "amount_sources": {"cgst_amt": "reconstructed"}}],
                })
                legacy_backup = (await http.get("/api/backup/export")).json()
                assert legacy_backup["metadata"]["backup_version"] == "2.0"
                pricing, policy = local_offer(), CalculationRevision(
                    **approved(), line_discount=LineDiscountStage(percent=10),
                )
                await revisions.insert_revision(pricing)
                await revisions.insert_revision(policy)
                await db[BILLING_CONFIGURATION].insert_one(BillingConfiguration(
                    pricing_revision_id=pricing.id, calculation_revision_id=policy.id, restore_generation="before",
                ).to_mongo())
                assert (await revisions.get_active()).pricing_revision_id == pricing.id
                pricing = await revisions.get_pricing(pricing.id)
                policy = await revisions.get_calculation(policy.id)
                assert pricing is not None and policy is not None
                result = calculate_invoice([line(pricing, rate("100"), qty=10, profile="local")], pricing, policy, context())
                stored = InvoiceDoc(invoice_no="TEST-00001", invoice_date=datetime.now(timezone.utc),
                                    customer_name="Staging fixture", **result.model_dump())
                async with client.start_session() as session:
                    async with await session.start_transaction():
                        await InvoiceRepository(db).create_invoice_in_transaction(stored, session=session)
                endpoint = f"/api/invoices/{stored.id}"
                fetched = await http.get(endpoint)
                assert fetched.status_code == 200 and fetched.json()["total"] == 934.56
                for template in ("a4", "thermal"):
                    printed = await http.get(endpoint + "/html", params={"template_type": template})
                    assert printed.status_code == 200
                    assert "934.56" in printed.text and "792.00" in printed.text
                    if template == "thermal":
                        assert "88.00" in printed.text
                    else:
                        assert "Discount:" not in printed.text

                saved = await http.get("/api/backup/export")
                backup = saved.json()
                assert backup["metadata"]["backup_version"] == "3.0"
                rejected = await http.post("/api/backup/import", files={"file": ("invalid.json", json.dumps(
                    {**backup, "billing_pricing_revisions": []},
                ))})
                assert rejected.status_code == 400
                assert (await http.get(endpoint)).status_code == 200
                restored = await http.post("/api/backup/import", files={"file": ("staged.json", saved.content)})
                assert restored.status_code == 200
                raw = await db["invoices"].find_one({"_id": stored.id})
                assert raw["items"][0]["calculation"]["pricing"]["rate"]["amount"] == Decimal128("88")
                assert raw["calculation"]["discount_total"] == Decimal128("88.00")
                assert (await revisions.get_active()).restore_generation != "before"
                assert (await http.get(endpoint)).json() == fetched.json()

                for version in ("1.0", "2.0"):
                    historical_backup = json.loads(json.dumps(legacy_backup))
                    historical_backup["metadata"]["backup_version"] = version
                    if version == "1.0":
                        items = historical_backup["invoices"][0].pop("items")
                        historical_backup["invoice_items"] = [{**item, "invoice_id": historical_id} for item in items]
                    result = await http.post("/api/backup/import", files={"file": ("legacy.json", json.dumps(historical_backup))})
                    assert result.status_code == 200
                    assert (await http.get("/api/backup/export")).json()["metadata"]["backup_version"] == "2.0"
                    historical = await db["invoices"].find_one({"_id": historical_id})
                    assert historical["total"] == Decimal128("118.00")
                    assert historical["igst"] == Decimal128("18.00")
                    assert historical["items"][0]["rate"] == Decimal128("100.0041")
                    assert historical["items"][0]["amount_sources"] == {"cgst_amt": "reconstructed"}
                    assert "igst_amt" not in historical["items"][0]
        finally:
            await client.drop_database(db.name)


@pytest.mark.asyncio
async def test_staging_quote_commit_races_and_restore(monkeypatch):
    monkeypatch.setattr(get_settings(), "STOCK_TRACKING_ENABLED", True)
    uri = os.getenv("BILLING_TEST_MONGO_URI")
    if not uri:
        pytest.skip("Provide an isolated replica set URI to exercise checkout")
    assert uri.startswith("mongodb://127.0.0.1:")
    class CommitCommands(CommandListener):
        def __init__(self):
            self.ids = []

        def started(self, event):
            if event.command_name == "commitTransaction":
                self.ids.append((event.command["lsid"]["id"], event.command["txnNumber"]))

        def succeeded(self, event):
            pass

        def failed(self, event):
            pass

    commands = CommitCommands()
    async with AsyncMongoClient(uri, tz_aware=True, serverSelectionTimeoutMS=5000, event_listeners=[commands]) as client:
        db = client[f"billing_checkout_test_{uuid4().hex}"]
        app = FastAPI()
        register_exception_handlers(app)
        app.include_router(billing_router, prefix="/api")
        app.include_router(invoice_router, prefix="/api")
        app.include_router(backup_router, prefix="/api")
        app.dependency_overrides[get_db] = lambda: db
        fixture_role = {"role": "admin"}
        app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(
            user_id="fixture-owner", username="fixture", role=fixture_role["role"],
        )
        try:
            await init_db_indexes(db)
            await InvoiceTemplateService(db).seed_default_templates_if_missing()
            product = ProductDoc(name="Tea", hsn="0902", price=100, price_basis="exclusive",
                                 price_revision="verified-1", gst_rate=18, stock=30, unit="pcs")
            await db["products"].insert_one(product.to_mongo())
            await SettingsRepository(db).save_settings({"gst": {"stateCode": "32"}})
            original, policy = PricingRevision(**approved()), CalculationRevision(**approved())
            repository = BillingRepository(db)
            await repository.insert_revision(original)
            await repository.insert_revision(policy)
            await db[BILLING_CONFIGURATION].insert_one(BillingConfiguration(
                pricing_revision_id=original.id, calculation_revision_id=policy.id, restore_generation="before",
            ).to_mongo())
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as http:
                def sale(profile=None, qty=10):
                    return {"checkout_attempt_id": str(uuid4()), "cart_revision": 1, "invoice_date": "2026-12-13",
                            "payment_method": "cash", "supply": "store", "walkin_name": "Test customer",
                            "items": [{"id": str(uuid4()), "product_id": product.id, "qty": qty}],
                            "profile_id": profile}

                async def quote(payload, expected):
                    response = await http.post("/api/v2/invoice-quotes", json=payload)
                    assert response.status_code == 200, response.text
                    assert Decimal(response.json()["breakdown"]["total"]) == Decimal(expected)
                    return {"sale": payload, "quote_ref": response.json()["quote_ref"]}

                async def submit(request, key):
                    response = await http.post("/api/v2/invoices", json=request, headers={"Idempotency-Key": key})
                    assert response.status_code in (200, 201, 202, 409), response.text
                    return response

                old_request = await quote(sale(), "1180")
                historical = await submit(old_request, str(uuid4()))
                assert historical.status_code == 201, historical.text
                stale = await quote(sale(), "1180")

                alternate = PricingRevision(**approved(), profiles=(PricingProfile(
                    id="market", name="Market", rates=(ProfileRate(product_id=product.id, unit="pcs", rate=rate("88")),),
                ),))
                discounted = CalculationRevision(**approved(), line_discount=LineDiscountStage(percent=10))
                await repository.insert_revision(alternate)
                await repository.insert_revision(discounted)
                await db[BILLING_CONFIGURATION].update_one({"_id": "active"}, {"$set": {
                    "pricing_revision_id": alternate.id, "calculation_revision_id": discounted.id,
                }, "$inc": {"pricing_generation": 1}})
                invalid = await submit(stale, str(uuid4()))
                assert invalid.status_code == 409
                assert await db["invoices"].count_documents({}) == 1
                assert await db["inventory_logs"].count_documents({}) == 1

                payload = sale("market")
                request = await quote(payload, "934.56")
                keys = [str(uuid4()) for _ in range(2)]
                responses = await asyncio.gather(*(submit(request, key) for key in keys))
                assert sorted(response.status_code for response in responses) in ([200, 201], [201, 202])
                attempt = f"/api/v2/checkout-attempts/{payload['checkout_attempt_id']}"
                outcome = (await http.get(attempt)).json()
                assert outcome["status"] == "committed" and outcome["invoice"]["total"] == 934.56
                committed_id = outcome["invoice"]["id"]
                for key in [*keys, str(uuid4())]:
                    replay = await submit(request, key)
                    assert replay.status_code == 200 and replay.json()["invoice"]["id"] == committed_id

                changed = {**request["sale"], "items": [{**request["sale"]["items"][0], "qty": 1}]}
                divergent = await submit(await quote(changed, "93.46"), str(uuid4()))
                assert divergent.status_code == 409

                identical = {**payload, "checkout_attempt_id": str(uuid4())}
                last_unit_race = [await quote({**identical, "checkout_attempt_id": str(uuid4())}, "934.56") for _ in range(2)]
                outcomes = await asyncio.gather(*(submit(entry, str(uuid4())) for entry in last_unit_race))
                assert sorted(response.status_code for response in outcomes) == [201, 409]
                assert next(response for response in outcomes if response.status_code == 201).json()["invoice"]["id"] != committed_id
                assert await db["invoices"].count_documents({}) == 3
                assert await db["inventory_logs"].count_documents({}) == 3
                assert (await db["products"].find_one({"_id": product.id}))["stock"] == 0

                saved_path = f"/api/invoices/{committed_id}/html"
                printed = await http.get(saved_path)
                assert printed.status_code == 200 and "934.56" in printed.text
                old_id = historical.json()["invoice"]["id"]
                assert (await http.get(f"/api/invoices/{old_id}")).json()["total"] == 1180
                saved = await http.get("/api/backup/export")
                restored = await http.post("/api/backup/import", files={"file": ("staged.json", saved.content)})
                assert restored.status_code == 200, restored.text
                assert (await http.get(attempt)).json() == outcome
                assert (await http.get(saved_path)).text == printed.text
                assert (await submit(request, str(uuid4()))).json() == outcome
                assert await db["invoices"].count_documents({}) == 3

                await db["products"].update_one({"_id": product.id}, {"$inc": {"stock": 10}})
                recovered_id = str(uuid4())
                pending = {**payload, "checkout_attempt_id": recovered_id}
                abandoned_request = await quote(pending, "934.56")
                now = datetime.now(timezone.utc)
                from backend.modules.billing.checkout import CheckoutInput
                normalized = CheckoutInput.model_validate(pending).fingerprint_values()
                await db[CHECKOUT_ATTEMPTS].insert_one({"_id": recovered_id, "actor": "fixture-owner", "revision": 1,
                    "status": "processing", "claim": 1, "lease_until": now - timedelta(seconds=1), "updated_at": now,
                    "request": abandoned_request, "fingerprint": fingerprint(normalized)})
                listed = {row["checkout_attempt_id"]: row["status"] for row in (await http.get("/api/v2/checkout-attempts")).json()}
                assert listed[recovered_id] == "processing"
                assert listed[payload["checkout_attempt_id"]] == "committed"
                assert (await http.post(attempt + "/acknowledge")).status_code == 204
                assert payload["checkout_attempt_id"] not in {row["checkout_attempt_id"] for row in (await http.get("/api/v2/checkout-attempts")).json()}
                resumed = await http.post(f"/api/v2/checkout-attempts/{recovered_id}/resume")
                assert resumed.status_code == 201, resumed.text
                receipt = resumed.json()["invoice"]
                assert receipt["total"] == 934.56
                assert (await db[CHECKOUT_ATTEMPTS].find_one({"_id": recovered_id}))["claim"] == 2
                assert await db["invoices"].count_documents({}) == 4
                assert await db["inventory_logs"].count_documents({}) == 4

                close_id = str(uuid4())
                closing = {**payload, "checkout_attempt_id": close_id}
                closing_request = await quote(closing, "934.56")
                await db[CHECKOUT_ATTEMPTS].insert_one({"_id": close_id, "actor": "fixture-owner", "revision": 1,
                    "status": "processing", "claim": 1, "lease_until": now - timedelta(seconds=1), "updated_at": now,
                    "request": closing_request, "fingerprint": fingerprint(CheckoutInput.model_validate(closing).fingerprint_values())})
                abandoned = await http.post(f"/api/v2/checkout-attempts/{close_id}/abandon")
                assert abandoned.status_code == 200 and abandoned.json()["status"] == "abandoned"
                assert (await submit(closing_request, str(uuid4()))).json()["status"] == "abandoned"
                assert await db["invoices"].count_documents({}) == 4

                if os.getenv("BILLING_TEST_MONGO_FAULTS") == "1":
                    await db["products"].update_one({"_id": product.id}, {"$inc": {"stock": 10}})
                    original_transaction = checkout_commit.checkout_transaction
                    observed = []

                    async def drop_first_commit_reply(mongo, callback, *, stage):
                        if stage != "sale":
                            return await original_transaction(mongo, callback, stage=stage)
                        start = len(commands.ids)
                        await mongo.admin.command({"configureFailPoint": "failCommand", "mode": {"times": 1}, "data": {
                            "failCommands": ["commitTransaction"], "errorCode": 251,
                            "errorLabels": ["UnknownTransactionCommitResult"],
                        }})
                        try:
                            return await original_transaction(mongo, callback, stage=stage)
                        finally:
                            observed.extend(commands.ids[start:])
                            await mongo.admin.command({"configureFailPoint": "failCommand", "mode": "off"})

                    monkeypatch.setattr(checkout_commit, "checkout_transaction", drop_first_commit_reply)
                    fault = await submit(await quote({**payload, "checkout_attempt_id": str(uuid4())}, "934.56"), str(uuid4()))
                    assert fault.status_code == 201, fault.text
                    assert len(observed) >= 2 and all(command == observed[0] for command in observed)
                    assert await db["invoices"].count_documents({}) == 5
                    assert await db["inventory_logs"].count_documents({}) == 5

                draft_path = f"/api/v2/billing/pricing/drafts/{uuid4()}"
                draft_input = {"active_revision_id": alternate.id, "active_calculation_id": discounted.id, "profiles": [
                    {"id": "market", "name": "Market", "rates": [{"product_id": product.id, "unit": "pcs", "rate": {"basis": "exclusive", "amount": "94"}}]},
                ], "line_discount": {"method": "pre_tax_percentage", "percent": "5"},
                    "example": {"product_id": product.id, "qty": 10, "profile_id": "market"}}
                fixture_role["role"] = "operator"
                assert (await http.get("/api/v2/billing/pricing")).status_code == 403
                assert (await http.put(draft_path, json=draft_input)).status_code == 403
                fixture_role["role"] = "admin"
                invalid_stage = {**draft_input, "line_discount": {"method": "unknown", "percent": "5"}}
                assert (await http.put(draft_path, json=invalid_stage)).status_code == 422
                sandbox = await http.post("/api/v2/billing/pricing/sandbox", json=draft_input)
                assert sandbox.status_code == 200 and sandbox.json()["proposed"]["total"] == "1053.74"
                saved = await http.put(draft_path, json=draft_input)
                assert saved.status_code == 200, saved.text
                first_review = (await http.get(draft_path + "/review")).json()
                request_approval = {field: first_review[field] for field in ("revision", "digest")}
                assert (await http.post(draft_path + "/activation", json=request_approval)).status_code == 409
                assert (await http.post(draft_path + "/approval", json=request_approval)).status_code == 200
                changed = await http.put(draft_path, json={**draft_input, "revision": saved.json()["revision"],
                    "example": {**draft_input["example"], "qty": 5}})
                assert changed.status_code == 200 and changed.json()["approved_by"] is None
                assert (await http.post(draft_path + "/activation", json=request_approval)).status_code == 409
                new_review = (await http.get(draft_path + "/review")).json()
                request_approval = {field: new_review[field] for field in ("revision", "digest")}
                assert (await http.post(draft_path + "/approval", json=request_approval)).status_code == 200
                activations = await asyncio.gather(*(http.post(draft_path + "/activation", json=request_approval) for _ in range(2)))
                assert all(response.status_code == 200 for response in activations), [response.text for response in activations]
                assert activations[0].json() == activations[1].json()
                assert activations[0].json()["calculation_revision_id"] != discounted.id
                assert (await http.get(f"/api/invoices/{committed_id}")).json()["total"] == 934.56

                unverified = ProductDoc(name="Packaged tea", hsn="0902", unit="pcs", price=Decimal("118"), gst_rate=18, stock=1)
                await db.products.insert_one(unverified.to_mongo())
                basis_path = f"/api/v2/billing/catalog/{unverified.id}/price-basis"
                basis_review = (await http.get(basis_path)).json()
                verification = {"basis": "inclusive", "comparison": basis_review["comparison"]}
                assert basis_review["cases"]["inclusive"]["payable"] == "112.10"
                fixture_role["role"] = "operator"
                assert (await http.post(basis_path, json=verification)).status_code == 403
                fixture_role["role"] = "admin"
                await db.products.update_one({"_id": unverified.id}, {"$set": {"price": Decimal128("120")}})
                assert (await http.post(basis_path, json=verification)).status_code == 409
                current = (await http.get(basis_path)).json()
                checked = await http.post(basis_path, json={**verification, "comparison": current["comparison"]})
                assert checked.status_code == 200, checked.text
                assert (await http.post(basis_path, json={**verification, "basis": "exclusive"})).status_code == 409
                stored = await db.products.find_one({"_id": unverified.id})
                assert stored["price"] == Decimal128("120") and stored["price_basis"] == "inclusive"

                large_cart = {**sale(), "items": [
                    {"id": str(uuid4()), "product_id": product.id, "qty": 1} for _ in range(500)
                ]}
                before_limits = await db.invoices.count_documents({})
                within_limits = await http.post("/api/v2/invoice-quotes", json=large_cart)
                assert within_limits.status_code == 200, within_limits.text
                assert len(within_limits.json()["breakdown"]["items"]) == 500
                large_cart["items"].append({"id": str(uuid4()), "product_id": product.id, "qty": 1})
                assert (await http.post("/api/v2/invoice-quotes", json=large_cart)).status_code == 422
                oversized = await http.post("/api/v2/invoice-quotes",
                                            content=b" " * (1024 * 1024 + 1), headers={"Content-Type": "application/json"})
                assert oversized.status_code == 413
                assert await db.invoices.count_documents({}) == before_limits
        finally:
            await client.drop_database(db.name)
