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

from decimal import Decimal
import uuid
import pytest
import pytest_asyncio
from bson.decimal128 import Decimal128

from backend.config.database import (
    close_database_connection,
    get_database,
    get_mongo_client,
    init_db_indexes,
)
from backend.modules.customers.dto import CustomerCreate, CustomerResponse, CustomerUpdate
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
async def test_product_repository_and_decimal128_storage(test_db):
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
