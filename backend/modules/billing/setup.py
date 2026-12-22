"""Inspect readiness and install a signed, catalog-only billing baseline."""

import argparse
import asyncio
import json
from datetime import datetime, timezone
from uuid import uuid4

from backend.config.database import close_database_connection, get_database
from backend.config.settings import get_settings
from backend.modules.billing.checkout import OWNER_ROLES
from backend.modules.billing.commit import CommitUnresolved, checkout_transaction
from backend.modules.billing.models import BillingConfiguration, CalculationRevision, PricingRevision
from backend.modules.billing.repository import BILLING_CONFIGURATION, BillingRepository
from backend.modules.settings.repository import SettingsRepository
from backend.shared.database.transactions import SessionDatabase
from backend.shared.exceptions.app_exceptions import AppException, ConflictException, ValidationException
from backend.shared.validators.gstin_validator import VALID_STATE_CODES


UNVERIFIED_PRODUCTS = {"$or": [
    {"price_basis": {"$nin": ["inclusive", "exclusive"]}},
    {"price_revision": {"$in": [None, ""]}}, {"gst_rate": None},
]}


async def inspect(db):
    hello = await db.command("hello")
    shop = await SettingsRepository(db).get_settings() or {}
    seller = shop.get("gst", {}).get("stateCode")
    active, pricing, calculation = await BillingRepository(db).get_active_pair(None)
    return {
        "database": db.name,
        "replica_set": hello.get("setName"),
        "writable_replica_primary": bool(hello.get("setName") and hello.get("isWritablePrimary")),
        "seller_state_verified": isinstance(seller, str) and seller in VALID_STATE_CODES,
        "policy": "active" if pricing and calculation else "incomplete" if active else "missing",
        "catalog_products": await db["products"].count_documents({}),
        "unverified_products": await db["products"].count_documents(UNVERIFIED_PRODUCTS),
        "billing_owners": await db["users"].count_documents({"role": {"$in": sorted(OWNER_ROLES)}, "is_active": {"$ne": False}}),
    }


async def initialize(db, owner_name: str, approval: str, *, grant_billing_owner: bool = False):
    if not approval.strip() or len(approval) > 100:
        raise ValidationException("Enter the reference from the approved baseline decision.")
    readiness = await inspect(db)
    if not readiness["writable_replica_primary"] or not readiness["seller_state_verified"]:
        raise ValidationException("A writable replica-set primary and configured seller state are required.")

    async def create_baseline(session):
        transaction = SessionDatabase(db, session)
        repository = BillingRepository(transaction)
        if await repository.get_active():
            raise ConflictException("This installation already has a billing policy. Use Billing & Pricing to review changes.")
        owner = await transaction["users"].find_one({"username_lower": owner_name.strip().lower(), "is_active": {"$ne": False}})
        if not owner:
            raise ValidationException("The designated billing account is unavailable.")
        if owner.get("role") not in OWNER_ROLES:
            if not grant_billing_owner:
                raise ValidationException("Grant the approved account the Billing Owner role before installing a policy.")
            await transaction["users"].update_one({"_id": owner["_id"]}, {"$set": {"role": "billing_owner"}})
        approval_data = {"approval_reference": approval.strip(), "approved_by": owner["_id"], "approved_at": datetime.now(timezone.utc)}
        pricing = PricingRevision(**approval_data)
        calculation = CalculationRevision(**approval_data)
        await repository.insert_revision(pricing)
        await repository.insert_revision(calculation)
        await transaction[BILLING_CONFIGURATION].insert_one(BillingConfiguration(
            pricing_revision_id=pricing.id, calculation_revision_id=calculation.id, restore_generation=str(uuid4()),
        ).to_mongo())

    await checkout_transaction(db.client, create_baseline, stage="billing_baseline")


async def run(args):
    settings = get_settings()
    db = get_database()
    try:
        if args.apply:
            if settings.ENVIRONMENT not in {"staging", "production"} or args.database != db.name:
                raise ValidationException("Confirm the configured staging or production database with --database before applying.")
            await initialize(db, args.owner, args.approval_reference, grant_billing_owner=args.grant_billing_owner)
        print(json.dumps({"environment": settings.ENVIRONMENT, "release_enabled": settings.billing_enabled,
                          **await inspect(db)}, indent=2))
    finally:
        await close_database_connection()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="Install the approved baseline during the agreed rollout window")
    parser.add_argument("--database", help="Confirm the exact target database")
    parser.add_argument("--owner", help="Designated billing owner's existing username")
    parser.add_argument("--approval-reference", help="Reference to the signed baseline approval")
    parser.add_argument("--grant-billing-owner", action="store_true", help="Grant the approved account the Billing Owner role in the same transaction")
    args = parser.parse_args()
    if args.apply and not all((args.database, args.owner, args.approval_reference)):
        parser.error("--apply requires --database, --owner and --approval-reference")
    try:
        asyncio.run(run(args))
    except AppException as exc:
        parser.exit(1, f"{exc.user_message}\n")
    except CommitUnresolved:
        parser.exit(1, "Setup may have committed. Run the readiness inspection before retrying.\n")


if __name__ == "__main__":
    main()
