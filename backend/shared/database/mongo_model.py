"""
ShopManager OS — Base MongoDB Model & BSON Decimal128 Converters

Purpose:
    Provides the BaseMongoModel for all MongoDB document entities.
    Ensures:
      - UUID string primary keys (_id <-> id mapping)
      - Native BSON UTC datetime storage (BSON Date type 0x09)
      - BSON Decimal128 storage for monetary precision
      - JSON float serialization for React frontend API contract compatibility
"""

from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, TypeVar
import uuid

from bson.decimal128 import Decimal128
from pydantic import BaseModel, ConfigDict, Field

T = TypeVar("T", bound="BaseMongoModel")


def convert_to_bson_types(val: Any) -> Any:
    """
    Recursively converts Python Decimal and UUID values to BSON-compatible
    Decimal128 and string representations.
    """
    if isinstance(val, Decimal):
        return Decimal128(val)
    if isinstance(val, uuid.UUID):
        return str(val)
    if isinstance(val, dict):
        return {k: convert_to_bson_types(v) for k, v in val.items()}
    if isinstance(val, (list, tuple)):
        return [convert_to_bson_types(v) for v in val]
    return val


def convert_from_bson_types(val: Any) -> Any:
    """
    Recursively converts BSON Decimal128 to Python Decimal / float
    and ensures ObjectId or UUIDs are strings.
    """
    if isinstance(val, Decimal128):
        # Return Decimal for lossless calculations
        return val.to_decimal()
    if isinstance(val, dict):
        return {k: convert_from_bson_types(v) for k, v in val.items()}
    if isinstance(val, list):
        return [convert_from_bson_types(v) for v in val]
    return val


class BaseMongoModel(BaseModel):
    """
    Base class for all domain documents stored in MongoDB.

    Provides:
      - `id`: str (UUID v4 default), stored in MongoDB as `_id`
      - `created_at`: UTC datetime
      - `updated_at`: UTC datetime
      - `to_mongo()`: Serializes model into BSON document dict
      - `from_mongo()`: Hydrates model from BSON document dict
    """
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

    model_config = ConfigDict(
        populate_by_name=True,
        arbitrary_types_allowed=True,
        from_attributes=True,
    )

    def to_mongo(self) -> dict[str, Any]:
        """
        Converts the Pydantic model into a BSON dictionary ready for PyMongo insertion.
        Maps `id` to `_id` and converts Decimals to Decimal128.
        """
        data = self.model_dump(by_alias=False)
        # Ensure _id is stored from id
        doc_id = data.pop("id", str(uuid.uuid4()))
        data["_id"] = str(doc_id)

        # Ensure dates are timezone-aware UTC
        if "created_at" in data and isinstance(data["created_at"], datetime):
            if data["created_at"].tzinfo is None:
                data["created_at"] = data["created_at"].replace(tzinfo=timezone.utc)
        if "updated_at" in data and isinstance(data["updated_at"], datetime):
            if data["updated_at"].tzinfo is None:
                data["updated_at"] = data["updated_at"].replace(tzinfo=timezone.utc)

        return convert_to_bson_types(data)

    @classmethod
    def from_mongo(cls: type[T], data: dict[str, Any] | None) -> T | None:
        """
        Constructs a model instance from a MongoDB document.
        Maps `_id` back to `id` and converts Decimal128 to Python numbers.
        """
        if not data:
            return None
        doc = dict(data)
        if "_id" in doc:
            doc["id"] = str(doc.pop("_id"))
        doc = convert_from_bson_types(doc)
        return cls.model_validate(doc)
