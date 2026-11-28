"""
ShopManager OS — Customer Repository (MongoDB)
"""

from datetime import datetime, timezone
from typing import Any, Sequence
from uuid import UUID
import uuid

from backend.config.database import get_database
from backend.modules.customers.models import CustomerDoc


class CustomerRepository:
    def __init__(self, db: Any = None):
        if db is not None and hasattr(db, "__getitem__"):
            self.db = db
        else:
            self.db = get_database()
        self.collection = self.db["customers"]

    async def create(self, customer: Any) -> CustomerDoc:
        if not isinstance(customer, CustomerDoc):
            cid = str(getattr(customer, "id", None) or uuid.uuid4())
            customer = CustomerDoc(
                id=cid,
                name=customer.name,
                phone=customer.phone,
                email=customer.email,
                address=customer.address,
                city=customer.city,
                state=customer.state,
                state_code=customer.state_code,
                pincode=customer.pincode,
                gstin=customer.gstin,
            )
        await self.collection.insert_one(customer.to_mongo())
        return customer

    async def get_by_id(self, customer_id: UUID | str) -> CustomerDoc | None:
        doc = await self.collection.find_one({"_id": str(customer_id)})
        return CustomerDoc.from_mongo(doc)

    async def get_all(self) -> Sequence[CustomerDoc]:
        cursor = self.collection.find().sort("name", 1)
        docs = await cursor.to_list(length=None)
        return [CustomerDoc.from_mongo(d) for d in docs if d]

    async def update(self, customer: Any) -> CustomerDoc:
        if not isinstance(customer, CustomerDoc):
            cid = str(getattr(customer, "id", None) or uuid.uuid4())
            customer = CustomerDoc(
                id=cid,
                name=customer.name,
                phone=customer.phone,
                email=customer.email,
                address=customer.address,
                city=customer.city,
                state=customer.state,
                state_code=customer.state_code,
                pincode=customer.pincode,
                gstin=customer.gstin,
                created_at=getattr(customer, "created_at", datetime.now(timezone.utc)),
                updated_at=datetime.now(timezone.utc),
            )
        doc = customer.to_mongo()
        doc["updated_at"] = datetime.now(timezone.utc)
        await self.collection.replace_one({"_id": str(customer.id)}, doc)
        return customer

    async def delete(self, customer: Any) -> None:
        cid = str(getattr(customer, "id", customer))
        await self.collection.delete_one({"_id": cid})

    async def get_customers_for_export(self, q: str | None = None) -> Sequence[dict]:
        pipeline: list[dict[str, Any]] = [
            {
                "$lookup": {
                    "from": "invoices",
                    "let": {"cust_id": "$_id"},
                    "pipeline": [
                        {"$match": {"$expr": {"$and": [
                            {"$eq": ["$customer_id", "$$cust_id"]},
                            {"$eq": ["$status", "Paid"]},
                        ]}}}
                    ],
                    "as": "paid_invoices",
                }
            },
            {
                "$project": {
                    "name": 1,
                    "phone": 1,
                    "gstin": 1,
                    "state": 1,
                    "total_invoices": {"$size": "$paid_invoices"},
                    "total_spent": {"$sum": "$paid_invoices.total"},
                }
            },
            {"$sort": {"name": 1}},
        ]
        if q:
            search_regex = {"$regex": q, "$options": "i"}
            pipeline.insert(0, {"$match": {"$or": [
                {"name": search_regex},
                {"phone": search_regex},
                {"gstin": search_regex},
            ]}})

        cursor = await self.collection.aggregate(pipeline)
        results = await cursor.to_list(length=None)
        output = []
        for row in results:
            spent = row.get("total_spent", 0.0)
            if hasattr(spent, "to_decimal"):
                spent = float(spent.to_decimal())
            output.append({
                "name": row.get("name", ""),
                "phone": row.get("phone") or "",
                "gstin": row.get("gstin") or "",
                "state": row.get("state") or "",
                "total_invoices": int(row.get("total_invoices", 0)),
                "total_spent": float(spent or 0.0),
            })
        return output
