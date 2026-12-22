"""
ShopManager OS — Product Service
"""

from typing import Sequence
from uuid import UUID, uuid4

from backend.monitoring.instrumentation import observe
from backend.modules.products.dto import ProductCreate, ProductStockUpdate, ProductUpdate
from backend.modules.products.models import Product
from backend.modules.products.repository import ProductRepository
from backend.shared.exceptions.app_exceptions import NotFoundException


class ProductService:
    def __init__(self, repository: ProductRepository):
        self.repository = repository

    @observe("business", "product.create")
    async def create_product(self, data: ProductCreate) -> Product:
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
        return product

    @observe("business", "product.update")
    async def update_product(self, product_id: UUID, data: ProductUpdate) -> Product:
        product = await self.get_product(product_id)
        
        from backend.shared.database.mongo_model import convert_to_bson_types
        from decimal import Decimal
        update_data = data.model_dump(exclude_unset=True)
        for key in ("price", "gst_rate"):
            if update_data.get(key) is not None:
                update_data[key] = Decimal(str(update_data[key]))
        update_data = convert_to_bson_types(update_data)
        from backend.shared.exceptions.app_exceptions import BadRequestException
        from backend.shared.database.transactions import run_transaction
        from backend.modules.invoices.models import InventoryLogDoc
        expected = update_data.pop("expected_stock", None)
        async def update(db):
            query = {"_id": str(product_id)}
            if {"price", "gst_rate", "unit", "hsn"} & update_data.keys():
                query["price_revision"] = product.price_revision
                if product.price_revision is not None:
                    update_data["price_revision"] = str(uuid4())
            if "stock" in update_data:
                if expected is None:
                    raise BadRequestException("Reload product before changing stock (expected_stock required)")
                query["stock"] = expected
            before = await db["products"].find_one_and_update(query, {"$set": update_data})
            if not before:
                raise BadRequestException("Product changed; reload and retry")
            if "stock" in update_data and update_data["stock"] != before["stock"]:
                log = InventoryLogDoc(product_id=str(product_id), change_type="MANUAL_ADJUSTMENT",
                    qty_before=before["stock"], qty_change=update_data["stock"]-before["stock"], qty_after=update_data["stock"], note="Product edit")
                await db["inventory_logs"].insert_one(log.to_mongo())
        await run_transaction(self.repository.db, update)
        return await self.get_product(product_id)

    @observe("business", "inventory.adjust")
    async def adjust_stock(self, product_id: UUID, data: ProductStockUpdate) -> Product:
        """
        Adjust stock levels.
        This is typically called after an invoice is saved or canceled.
        """
        from backend.shared.database.transactions import run_transaction
        from backend.modules.invoices.models import InventoryLogDoc
        async def adjust(db):
            before = await db["products"].find_one_and_update(
                {"_id": str(product_id), "stock": {"$gte": max(0, -data.stock_delta)}},
                {"$inc": {"stock": data.stock_delta}})
            if not before:
                from backend.shared.exceptions.app_exceptions import BadRequestException
                raise BadRequestException("Product missing or adjustment would make stock negative")
            log = InventoryLogDoc(product_id=str(product_id), change_type="MANUAL_ADJUSTMENT",
                                  qty_before=before["stock"], qty_change=data.stock_delta,
                                  qty_after=before["stock"] + data.stock_delta, note=data.reason)
            await db["inventory_logs"].insert_one(log.to_mongo())
        await run_transaction(self.repository.db, adjust)
        return await self.get_product(product_id)

    @observe("business", "product.delete")
    async def delete_product(self, product_id: UUID) -> None:
        product = await self.get_product(product_id)
        await self.repository.delete(product)

    @observe("business", "product.export")
    async def export_products(self, q: str | None = None) -> str:
        import csv
        import io
        
        products = await self.repository.get_products_for_export(q)
        
        output = io.StringIO()
        writer = csv.writer(output)
        
        # Write header
        writer.writerow(["Product Name", "HSN Code", "Category", "Current Stock", "Unit", "Base Price", "GST Rate"])
        
        # Write data
        for p in products:
            writer.writerow([
                p.name,
                p.hsn,
                "", # No category field in model currently
                p.stock,
                p.unit or "",
                f"{p.price:.2f}",
                f"{p.gst_rate:.2f}" if p.gst_rate is not None else "0.00"
            ])
            
        return output.getvalue()
