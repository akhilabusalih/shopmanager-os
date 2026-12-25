"""
ShopManager OS — Product Repository (MongoDB)
"""

from datetime import datetime, timezone
import re
from secrets import choice
from typing import Any, Sequence
from uuid import UUID
import uuid

from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from backend.config.database import get_database
from backend.modules.products.models import ProductDoc


def new_product_code() -> str:
    return "".join(choice("23456789ABCDEFGHJKLMNPQRSTUVWXYZ") for _ in range(5))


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
        for _ in range(20):
            product.code = new_product_code()
            try:
                await self.collection.insert_one(product.to_mongo())
                return product
            except DuplicateKeyError as error:
                if (error.details or {}).get("keyPattern") != {"code": 1}:
                    raise
        raise RuntimeError("Could not allocate a product code")

    async def ensure_code(self, product: ProductDoc) -> ProductDoc | None:
        if product.code is not None:
            return product
        for _ in range(20):
            try:
                doc = await self.collection.find_one_and_update(
                    {"_id": product.id, "code": None},
                    {"$set": {"code": new_product_code()}},
                    return_document=ReturnDocument.AFTER,
                )
            except DuplicateKeyError as error:
                if (error.details or {}).get("keyPattern") != {"code": 1}:
                    raise
                continue
            return ProductDoc.from_mongo(doc) if doc else await self.get_by_id(product.id)
        raise RuntimeError("Could not allocate a product code")

    async def get_by_id(self, product_id: UUID | str) -> ProductDoc | None:
        doc = await self.collection.find_one({"_id": str(product_id)})
        return ProductDoc.from_mongo(doc)

    async def get_all(self) -> Sequence[ProductDoc]:
        return await self._list_products({})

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
        doc.pop("code", None)
        doc.pop("_id")
        doc["updated_at"] = datetime.now(timezone.utc)
        updated = await self.collection.find_one_and_update(
            {"_id": str(product.id)}, {"$set": doc}, return_document=ReturnDocument.AFTER
        )
        return ProductDoc.from_mongo(updated) or product

    async def delete(self, product: Any) -> None:
        pid = str(getattr(product, "id", product))
        await self.collection.delete_one({"_id": pid})

    async def get_products_for_export(self, q: str | None = None) -> Sequence[ProductDoc]:
        query: dict[str, Any] = {}
        if q:
            search_regex = {"$regex": re.escape(q), "$options": "i"}
            query = {"$or": [{"name": search_regex}, {"hsn": search_regex}, {"code": q.upper()}]}
        return await self._list_products(query)

    async def _list_products(self, query: dict[str, Any]) -> list[ProductDoc]:
        cursor = self.collection.find(query).sort("name", 1)
        products = []
        async for doc in cursor:
            product = await self.ensure_code(ProductDoc.from_mongo(doc))
            if product is not None:
                products.append(product)
        return products
