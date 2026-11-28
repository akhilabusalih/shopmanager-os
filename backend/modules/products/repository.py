"""
ShopManager OS — Product Repository (MongoDB)
"""

from datetime import datetime, timezone
from typing import Any, Sequence
from uuid import UUID
import uuid

from backend.config.database import get_database
from backend.modules.products.models import ProductDoc


class ProductRepository:
    def __init__(self, db: Any = None):
        if db is not None and hasattr(db, "__getitem__"):
            self.db = db
        else:
            self.db = get_database()
        self.collection = self.db["products"]

    async def create(self, product: Any) -> ProductDoc:
        if not isinstance(product, ProductDoc):
            pid = str(getattr(product, "id", None) or uuid.uuid4())
            product = ProductDoc(
                id=pid,
                name=product.name,
                hsn=product.hsn,
                price=product.price,
                stock=product.stock,
                unit=product.unit,
                gst_rate=product.gst_rate,
            )
        await self.collection.insert_one(product.to_mongo())
        return product

    async def get_by_id(self, product_id: UUID | str) -> ProductDoc | None:
        doc = await self.collection.find_one({"_id": str(product_id)})
        return ProductDoc.from_mongo(doc)

    async def get_all(self) -> Sequence[ProductDoc]:
        cursor = self.collection.find().sort("name", 1)
        docs = await cursor.to_list(length=None)
        return [ProductDoc.from_mongo(d) for d in docs if d]

    async def update(self, product: Any) -> ProductDoc:
        if not isinstance(product, ProductDoc):
            pid = str(getattr(product, "id", None) or uuid.uuid4())
            product = ProductDoc(
                id=pid,
                name=product.name,
                hsn=product.hsn,
                price=product.price,
                stock=product.stock,
                unit=product.unit,
                gst_rate=product.gst_rate,
                created_at=getattr(product, "created_at", datetime.now(timezone.utc)),
                updated_at=datetime.now(timezone.utc),
            )
        doc = product.to_mongo()
        doc["updated_at"] = datetime.now(timezone.utc)
        await self.collection.replace_one({"_id": str(product.id)}, doc)
        return product

    async def delete(self, product: Any) -> None:
        pid = str(getattr(product, "id", product))
        await self.collection.delete_one({"_id": pid})

    async def get_products_for_export(self, q: str | None = None) -> Sequence[ProductDoc]:
        query: dict[str, Any] = {}
        if q:
            search_regex = {"$regex": q, "$options": "i"}
            query = {"$or": [{"name": search_regex}, {"hsn": search_regex}]}
        cursor = self.collection.find(query).sort("name", 1)
        docs = await cursor.to_list(length=None)
        return [ProductDoc.from_mongo(d) for d in docs if d]
