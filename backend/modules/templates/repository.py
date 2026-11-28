"""
ShopManager OS — Invoice Template Repository (MongoDB)
"""

from datetime import datetime, timezone
from typing import Any, Sequence
from uuid import UUID
import uuid

from backend.config.database import get_database
from backend.modules.templates.models import InvoiceTemplateDoc


class InvoiceTemplateRepository:
    def __init__(self, db: Any = None):
        if db is not None and hasattr(db, "__getitem__"):
            self.db = db
        else:
            self.db = get_database()
        self.collection = self.db["invoice_templates"]

    async def get_all(self, template_type: str | None = None) -> Sequence[InvoiceTemplateDoc]:
        query = {"template_type": template_type} if template_type else {}
        cursor = self.collection.find(query).sort("created_at", -1)
        docs = await cursor.to_list(length=None)
        return [InvoiceTemplateDoc.from_mongo(d) for d in docs if d]

    async def get_by_id(self, template_id: UUID | str) -> InvoiceTemplateDoc | None:
        doc = await self.collection.find_one({"_id": str(template_id)})
        return InvoiceTemplateDoc.from_mongo(doc)

    async def get_default(self, template_type: str) -> InvoiceTemplateDoc | None:
        doc = await self.collection.find_one({
            "template_type": template_type,
            "is_default": True,
        })
        return InvoiceTemplateDoc.from_mongo(doc)

    async def create(self, template: Any) -> InvoiceTemplateDoc:
        if not isinstance(template, InvoiceTemplateDoc):
            tid = str(getattr(template, "id", None) or uuid.uuid4())
            template = InvoiceTemplateDoc(
                id=tid,
                name=template.name,
                template_type=template.template_type,
                content=template.content,
                is_default=bool(template.is_default),
            )
        if template.is_default:
            await self.collection.update_many(
                {"template_type": template.template_type, "is_default": True},
                {"$set": {"is_default": False}},
            )
        await self.collection.insert_one(template.to_mongo())
        return template

    async def update(self, template: Any) -> InvoiceTemplateDoc:
        if not isinstance(template, InvoiceTemplateDoc):
            tid = str(getattr(template, "id", None) or uuid.uuid4())
            template = InvoiceTemplateDoc(
                id=tid,
                name=template.name,
                template_type=template.template_type,
                content=template.content,
                is_default=bool(template.is_default),
                created_at=getattr(template, "created_at", datetime.now(timezone.utc)),
                updated_at=datetime.now(timezone.utc),
            )
        if template.is_default:
            await self.collection.update_many(
                {"template_type": template.template_type, "_id": {"$ne": str(template.id)}},
                {"$set": {"is_default": False}},
            )
        doc = template.to_mongo()
        doc["updated_at"] = datetime.now(timezone.utc)
        await self.collection.replace_one({"_id": str(template.id)}, doc)
        return template

    async def delete(self, template: Any) -> None:
        tid = str(getattr(template, "id", template))
        await self.collection.delete_one({"_id": tid})
