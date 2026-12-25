"""
Phase 2 Test Suite — Base Models, Decimal128 & Core Repositories

Tests:
    1. BaseMongoModel Decimal128 serialization and BSON round-tripping
    2. init_db_indexes creation across all domain collections
    3. CustomerRepository CRUD operations and aggregation export
    4. ProductRepository CRUD, Decimal128 storage verification, and stock adjustment
    5. SettingsRepository retrieval and atomic upsert
    6. InvoiceTemplateRepository default template enforcement and seeding
"""

import asyncio
import csv
from decimal import Decimal
import io
import json
import uuid
import pytest
import pytest_asyncio
from bson.decimal128 import Decimal128
from pydantic import ValidationError

from backend.config.settings import get_settings
from backend.config.database import (
    close_database_connection,
    get_database,
    get_mongo_client,
    init_db_indexes,
)
from backend.modules.customers.dto import CustomerCreate, CustomerResponse, CustomerUpdate
from backend.modules.backup.service import BackupService
from backend.modules.customers.models import CustomerDoc
from backend.modules.customers.repository import CustomerRepository
from backend.modules.customers.service import CustomerService
from backend.modules.products.dto import ProductCreate, ProductResponse, ProductStockUpdate, ProductUpdate
from backend.modules.products.models import ProductDoc
from backend.modules.products.repository import ProductRepository
from backend.modules.products.service import ProductService
from backend.modules.settings.repository import SettingsRepository
from backend.modules.settings.service import SettingsService
from backend.modules.templates.models import InvoiceTemplateDoc
from backend.modules.templates.repository import InvoiceTemplateRepository
from backend.modules.templates.service import InvoiceTemplateService
from backend.shared.database.mongo_model import BaseMongoModel, convert_from_bson_types, convert_to_bson_types
from backend.shared.exceptions.app_exceptions import BadRequestException


@pytest_asyncio.fixture(loop_scope="function")
async def test_db():
    """Provides an isolated test database on local MongoDB."""
    client = get_mongo_client()
    db = client["shopmanager_phase2_test"]
    # Setup indexes
    await init_db_indexes(db)
    yield db
    # Cleanup after test
    await client.drop_database("shopmanager_phase2_test")
    await close_database_connection()


@pytest.mark.asyncio
async def test_base_mongo_model_and_decimal128_conversions():
    """Verify BaseMongoModel correctly maps _id <-> id and preserves Decimal128 precision."""
    class SampleDoc(BaseMongoModel):
        title: str
        amount: Decimal
        ratio: float

    sample = SampleDoc(
        title="Test Item",
        amount=Decimal("1234.56"),
        ratio=0.18,
    )

    # 1. to_mongo
    bson_dict = sample.to_mongo()
    assert "_id" in bson_dict
    assert bson_dict["_id"] == sample.id
    assert isinstance(bson_dict["amount"], Decimal128)
    assert str(bson_dict["amount"]) == "1234.56"

    # 2. from_mongo round-trip
    rehydrated = SampleDoc.from_mongo(bson_dict)
    assert rehydrated is not None
    assert rehydrated.id == sample.id
    assert rehydrated.amount == Decimal("1234.56")
    assert rehydrated.ratio == 0.18


@pytest.mark.asyncio
async def test_init_db_indexes_structure(test_db):
    """Verify all domain indexes are created with expected constraints."""
    # Verify templates partial unique index
    template_indexes = await test_db["invoice_templates"].index_information()
    assert "idx_templates_default_unique" in template_indexes
    assert template_indexes["idx_templates_default_unique"].get("unique") is True
    assert template_indexes["idx_templates_default_unique"].get("partialFilterExpression") == {"is_default": True}

    # Verify users unique index
    user_indexes = await test_db["users"].index_information()
    assert "idx_users_username_lower_unique" in user_indexes
    assert user_indexes["idx_users_username_lower_unique"].get("unique") is True

    # Verify products indexes
    prod_indexes = await test_db["products"].index_information()
    assert "idx_products_name" in prod_indexes
    assert "idx_products_hsn" in prod_indexes
    assert "idx_products_stock" in prod_indexes
    assert prod_indexes["uq_products_code"]["unique"] is True


@pytest.mark.asyncio
async def test_customer_repository_and_service(test_db):
    """Verify Customers CRUD operations and DTO response contracts."""
    repo = CustomerRepository(test_db)
    service = CustomerService(repo)

    # 1. Create
    data = CustomerCreate(
        name="Ramesh Electronics",
        phone="+91 98765 11223",
        email="ramesh@elec.com",
        address="10 Commercial St",
        city="Bengaluru",
        state="Karnataka",
        state_code="29",
        pincode="560001",
        gstin="29ABCDE1234F1Z5",
    )
    customer = await service.create_customer(data)
    assert customer.id is not None
    assert customer.name == "Ramesh Electronics"

    # 2. Validate DTO compatibility
    dto_response = CustomerResponse.model_validate(customer)
    assert str(dto_response.id) == customer.id
    assert dto_response.phone == "+91 98765 11223"

    # 3. Read by ID
    found = await service.get_customer(uuid.UUID(customer.id))
    assert found.name == "Ramesh Electronics"

    # 4. Update
    updated = await service.update_customer(
        uuid.UUID(customer.id),
        CustomerUpdate(address="45 MG Road, Suite 2")
    )
    assert updated.address == "45 MG Road, Suite 2"

    # 5. List
    all_customers = await service.get_all_customers()
    assert len(all_customers) >= 1

    # 6. Export aggregation query
    export_rows = await repo.get_customers_for_export(q="Ramesh")
    assert len(export_rows) == 1
    assert export_rows[0]["name"] == "Ramesh Electronics"
    assert export_rows[0]["total_spent"] == 0.0

    # 7. Delete
    await service.delete_customer(uuid.UUID(customer.id))
    deleted = await repo.get_by_id(customer.id)
    assert deleted is None


@pytest.mark.asyncio
async def test_product_repository_and_decimal128_storage(test_db, monkeypatch):
    monkeypatch.setattr(get_settings(), "STOCK_TRACKING_ENABLED", True)
    """Verify Product CRUD, stock adjustments, and Decimal128 BSON type enforcement."""
    repo = ProductRepository(test_db)
    service = ProductService(repo)

    # 1. Create
    data = ProductCreate(
        name="Bluetooth Thermal Printer",
        hsn="8443",
        price=4500.00,
        stock=20,
        unit="PCS",
        gst_rate=18.0,
    )
    product = await service.create_product(data)
    assert product.id is not None
    assert product.name == "Bluetooth Thermal Printer"

    # Verify stored in MongoDB as Decimal128
    raw_doc = await test_db["products"].find_one({"_id": product.id})
    assert raw_doc is not None
    assert isinstance(raw_doc["price"], Decimal128)
    assert str(raw_doc["price"]) == "4500.0"

    # Verify DTO response serializes price cleanly as standard float
    resp = ProductResponse.model_validate(product)
    assert resp.price == 4500.00
    assert resp.gst_rate == 18.0

    if not (await test_db.client.admin.command("hello")).get("setName"):
        from backend.shared.exceptions.app_exceptions import BadRequestException
        with pytest.raises(BadRequestException):
            await service.adjust_stock(uuid.UUID(product.id), ProductStockUpdate(stock_delta=-5))
        assert (await repo.get_by_id(product.id)).stock == 20
        return

    # 2. Adjust Stock
    updated = await service.adjust_stock(
        uuid.UUID(product.id),
        ProductStockUpdate(stock_delta=-5, reason="Sale")
    )
    assert updated.stock == 15

    # 3. Delete
    await service.delete_product(uuid.UUID(product.id))
    assert await repo.get_by_id(product.id) is None


def test_product_requests_reject_non_finite_money():
    for model, values in ((ProductCreate, {"name": "Test", "hsn": "4819"}), (ProductUpdate, {})):
        with pytest.raises(ValidationError):
            model(price="Infinity", **values)
        with pytest.raises(ValidationError):
            model(price=1, gst_rate="NaN", **values)


@pytest.mark.asyncio
async def test_product_edits_codes_and_stock_audit(test_db, monkeypatch):
    monkeypatch.setattr(get_settings(), "STOCK_TRACKING_ENABLED", True)
    repo = ProductRepository(test_db)
    service = ProductService(repo)
    legacy = ProductDoc(name="Legacy [paper]", hsn="4819", price=Decimal("1560"), stock=7)
    old_record = legacy.to_mongo()
    old_record.pop("code")
    await test_db.products.insert_one(old_record)

    existing = (await service.get_all_products())[0]
    assert existing.id == legacy.id
    assert len(existing.code) == 5 and existing.code.isalnum()
    assert await service.get_product(uuid.UUID(legacy.id)) == existing

    new_code = "ABC23" if existing.code != "ABC23" else "ABC24"
    choices = iter((existing.code, new_code))
    monkeypatch.setattr("backend.modules.products.repository.new_product_code", lambda: next(choices))
    second = await service.create_product(ProductCreate(name="New paper", hsn="4819", price=0))
    assert second.code == new_code
    exported = list(csv.DictReader(io.StringIO(await service.export_products(existing.code.lower()))))
    assert [row["Product Code"] for row in exported] == [existing.code]
    assert "Legacy [paper]" in await service.export_products("[paper]")

    product_id = uuid.UUID(existing.id)
    await test_db.products.update_one(
        {"_id": existing.id}, {"$set": {"price_revision": "a", "price_basis": "exclusive", "stock": 8}},
    )
    edited = await service.update_product(product_id, ProductUpdate(
        name="Renamed paper", description="Packing paper", category="Paper", hsn="4802",
        price=7800, gst_rate=12, unit="bdl", stock=7, expected_stock=7,
    ))
    assert (edited.name, edited.description, edited.category, edited.hsn) == (
        "Renamed paper", "Packing paper", "Paper", "4802",
    )
    assert (edited.price, edited.gst_rate, edited.unit, edited.stock, edited.code) == (
        7800, 12, "bdl", 8, existing.code,
    )
    assert edited.price_revision != "a"
    assert await test_db.inventory_logs.count_documents({}) == 0

    with pytest.raises(BadRequestException, match="expected_stock"):
        await service.update_product(product_id, ProductUpdate(stock=10))
    with pytest.raises(BadRequestException, match="Product changed"):
        await service.update_product(product_id, ProductUpdate(stock=10, expected_stock=7))
    change = ProductUpdate(stock=10, expected_stock=8, price=8000)
    if (await test_db.client.admin.command("hello")).get("setName"):
        from backend.modules.invoices.models import InventoryLogDoc

        def fail_audit(_log):
            raise RuntimeError("Audit write failed")

        with monkeypatch.context() as isolated_patch:
            isolated_patch.setattr(InventoryLogDoc, "to_mongo", fail_audit)
            with pytest.raises(RuntimeError, match="Audit write failed"):
                await service.update_product(product_id, change)
        assert (await service.get_product(product_id)).price == 7800
        assert (await service.get_product(product_id)).stock == 8
        assert (await service.update_product(product_id, change)).stock == 10
        assert (await service.adjust_stock(product_id, ProductStockUpdate(stock_delta=-2))).stock == 8
        with pytest.raises(BadRequestException, match="stock negative"):
            await service.adjust_stock(product_id, ProductStockUpdate(stock_delta=-9))
        logs = await test_db.inventory_logs.find({"product_id": existing.id}).to_list()
        assert {(row["qty_before"], row["qty_change"], row["qty_after"]) for row in logs} == {
            (8, 2, 10), (10, -2, 8),
        }
        assert (await service.get_product(product_id)).price == 8000
    else:
        with pytest.raises(BadRequestException, match="Stock changes require MongoDB replica set"):
            await service.update_product(product_id, change)
        assert (await service.get_product(product_id)).price == 7800
        assert (await service.get_product(product_id)).stock == 8
        assert await test_db.inventory_logs.count_documents({}) == 0

    await service.delete_product(product_id)
    assert await repo.get_by_id(legacy.id) is None


@pytest.mark.asyncio
async def test_concurrent_legacy_product_code_assignment(test_db):
    repo = ProductRepository(test_db)
    legacy = ProductDoc(name="Legacy stock", hsn="4819", price=Decimal("1.00"))
    await test_db.products.insert_one(legacy.to_mongo())
    one, two = await asyncio.gather(repo.ensure_code(legacy), repo.ensure_code(legacy))
    assert one.code == two.code
    assert (await repo.get_by_id(legacy.id)).code == one.code


@pytest.mark.asyncio
async def test_backup_rejects_duplicate_product_codes_before_restore(test_db):
    repo = ProductRepository(test_db)
    original = await repo.create(ProductDoc(name="Original", hsn="4819", price=Decimal("1.00")))
    backup_service = BackupService(test_db)
    backup = await backup_service.create_backup()
    backup["products"].append({**backup["products"][0], "_id": str(uuid.uuid4())})
    with pytest.raises(BadRequestException, match="Duplicate product codes"):
        await backup_service.restore_backup(json.dumps(backup))
    assert await test_db.products.count_documents({}) == 1
    assert (await repo.get_by_id(original.id)).code == original.code


@pytest.mark.asyncio
async def test_settings_repository_and_service(test_db):
    """Verify SettingsRepository get/save operations."""
    repo = SettingsRepository(test_db)
    service = SettingsService(test_db)

    # Initial get returns defaults
    settings_resp = await service.get_settings()
    assert settings_resp.settings["shop"]["businessName"] == "ShopManager OS"

    # Save updated settings
    custom_settings = dict(settings_resp.settings)
    custom_settings["shop"]["businessName"] = "Super Retail Mart"
    await repo.save_settings(custom_settings)

    # Retrieve again
    saved = await repo.get_settings()
    assert saved is not None
    assert saved["shop"]["businessName"] == "Super Retail Mart"


@pytest.mark.asyncio
async def test_invoice_templates_and_default_enforcement(test_db):
    """
    Verify template CRUD and enforce that only one default template per type
    is active, satisfying the partial unique index.
    """
    repo = InvoiceTemplateRepository(test_db)
    service = InvoiceTemplateService(test_db)

    # 1. Run template seeding
    await service.seed_default_templates_if_missing()

    # Verify seeded templates exist
    a4_default = await service.get_default_template("a4")
    assert a4_default is not None
    assert a4_default.template_type == "a4"
    assert a4_default.is_default is True

    thermal_default = await service.get_default_template("thermal")
    assert thermal_default is not None
    assert thermal_default.template_type == "thermal"

    # 2. Create a second A4 template set as default
    # Repository should reset existing default so partial unique index is satisfied
    new_template = InvoiceTemplateDoc(
        name="Custom Modern A4 Template",
        template_type="a4",
        content="<html><body>Modern Template</body></html>",
        is_default=True,
    )
    created = await repo.create(new_template)
    assert created.is_default is True

    # Verify the new template is the active default
    active_default = await service.get_default_template("a4")
    assert active_default.id == created.id

    # Verify old A4 default was reset to is_default=False
    old_a4 = await repo.get_by_id(a4_default.id)
    assert old_a4.is_default is False

    # 3. Seeding again is idempotent and doesn't recreate
    await service.seed_default_templates_if_missing()
    templates = await service.get_all_templates("a4")
    assert len(templates) == 2  # exactly the 2 we created
