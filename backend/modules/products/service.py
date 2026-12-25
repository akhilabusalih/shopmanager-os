"""
ShopManager OS — Product Service
"""

from datetime import datetime, timezone
from decimal import Decimal
from typing import Sequence
from uuid import UUID, uuid4

from pymongo import ReturnDocument

from backend.config.settings import get_settings
from backend.modules.invoices.models import InventoryLogDoc
from backend.monitoring.instrumentation import observe
from backend.modules.products.dto import ProductCreate, ProductStockUpdate, ProductUpdate
from backend.modules.products.models import Product
from backend.modules.products.repository import ProductRepository
from backend.shared.database.mongo_model import convert_to_bson_types
from backend.shared.database.transactions import run_transaction
from backend.shared.exceptions.app_exceptions import BadRequestException, NotFoundException


STOCK_TRANSACTION_REQUIRED = (
    "Stock changes require MongoDB replica set rs0 to save the quantity and its audit record together. "
    "No data was changed."
)


class ProductService:
    def __init__(self, repository: ProductRepository):
        self.repository = repository

    @observe("business", "product.create")
    async def create_product(self, data: ProductCreate) -> Product:
        if data.stock and not get_settings().STOCK_TRACKING_ENABLED:
            raise BadRequestException("Stock tracking is disabled.")
        product = Product(
            description=data.description,
            category=data.category,
            name=data.name,
            hsn=data.hsn,
            price=data.price,
            stock=data.stock,
            unit=data.unit,
            gst_rate=data.gst_rate,
        )
        return await self.repository.create(product)

    async def get_all_products(self) -> Sequence[Product]:
        return await self.repository.get_all()

    async def get_product(self, product_id: UUID) -> Product:
        product = await self.repository.get_by_id(product_id)
        if not product:
            raise NotFoundException("Product not found")
        product = await self.repository.ensure_code(product)
        if product is None:
            raise NotFoundException("Product not found")
        return product

    @observe("business", "product.update")
    async def update_product(self, product_id: UUID, data: ProductUpdate) -> Product:
        product = await self.repository.get_by_id(product_id)
        if product is None:
            raise NotFoundException("Product not found")

        update_data = data.model_dump(exclude_unset=True)
        expected_stock = update_data.pop("expected_stock", None)
        stock = update_data.pop("stock", None)
        if stock is not None and not get_settings().STOCK_TRACKING_ENABLED:
            raise BadRequestException("Stock tracking is disabled.")
        for key in ("price", "gst_rate"):
            if update_data.get(key) is not None:
                update_data[key] = Decimal(str(update_data[key]))

        query = {"_id": str(product_id)}
        changes_stock = stock is not None and stock != expected_stock
        if changes_stock:
            if expected_stock is None:
                raise BadRequestException("Reload product before changing stock (expected_stock required)")
            if expected_stock != product.stock:
                raise BadRequestException("Product changed; reload and retry")
            query["stock"] = expected_stock
            update_data["stock"] = stock
        if not update_data:
            return product
        if {"price", "gst_rate", "unit", "hsn"} & update_data.keys():
            query["price_revision"] = product.price_revision
            if product.price_revision is not None:
                update_data["price_revision"] = str(uuid4())
        update_data["updated_at"] = datetime.now(timezone.utc)
        update_data = convert_to_bson_types(update_data)

        async def update(db):
            updated = await db["products"].find_one_and_update(
                query, {"$set": update_data}, return_document=ReturnDocument.AFTER
            )
            if updated is None:
                raise BadRequestException("Product changed; reload and retry")
            if changes_stock:
                log = InventoryLogDoc(
                    product_id=str(product_id), change_type="MANUAL_ADJUSTMENT",
                    qty_before=expected_stock, qty_change=stock - expected_stock,
                    qty_after=stock, note="Product edit",
                )
                await db["inventory_logs"].insert_one(log.to_mongo())
            return Product.from_mongo(updated)

        if changes_stock:
            return await run_transaction(
                self.repository.db, update, unavailable_message=STOCK_TRANSACTION_REQUIRED
            )
        return await update(self.repository.db)

    @observe("business", "inventory.adjust")
    async def adjust_stock(self, product_id: UUID, data: ProductStockUpdate) -> Product:
        """Apply a manual quantity change and record its audit trail."""
        if not get_settings().STOCK_TRACKING_ENABLED:
            raise BadRequestException("Stock tracking is disabled.")
        if data.stock_delta == 0:
            return await self.get_product(product_id)

        async def adjust(db):
            updated = await db["products"].find_one_and_update(
                {"_id": str(product_id), "stock": {"$gte": max(0, -data.stock_delta)}},
                {"$inc": {"stock": data.stock_delta}, "$currentDate": {"updated_at": True}},
                return_document=ReturnDocument.AFTER,
            )
            if updated is None:
                raise BadRequestException("Product missing or adjustment would make stock negative")
            log = InventoryLogDoc(
                product_id=str(product_id), change_type="MANUAL_ADJUSTMENT",
                qty_before=updated["stock"] - data.stock_delta, qty_change=data.stock_delta,
                qty_after=updated["stock"], note=data.reason,
            )
            await db["inventory_logs"].insert_one(log.to_mongo())
            return Product.from_mongo(updated)

        return await run_transaction(
            self.repository.db, adjust, unavailable_message=STOCK_TRANSACTION_REQUIRED
        )

    @observe("business", "product.delete")
    async def delete_product(self, product_id: UUID) -> None:
        product = await self.repository.get_by_id(product_id)
        if product is None:
            raise NotFoundException("Product not found")
        await self.repository.delete(product)

    @observe("business", "product.export")
    async def export_products(self, q: str | None = None) -> str:
        import csv
        import io
        
        products = await self.repository.get_products_for_export(q)
        
        output = io.StringIO()
        writer = csv.writer(output)
        
        track_stock = get_settings().STOCK_TRACKING_ENABLED
        writer.writerow(["Product Name", "HSN Code", "Category",
                         *(["Current Stock"] if track_stock else []), "Unit", "Base Price", "GST Rate", "Product Code"])
        
        # Write data
        for p in products:
            writer.writerow([
                p.name,
                p.hsn,
                p.category,
                *([p.stock] if track_stock else []),
                p.unit or "",
                f"{p.price:.2f}",
                f"{p.gst_rate:.2f}" if p.gst_rate is not None else "0.00",
                p.code or "",
            ])
            
        return output.getvalue()
