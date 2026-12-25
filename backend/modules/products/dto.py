"""
ShopManager OS — Product DTOs
"""

from datetime import datetime
from uuid import UUID
from pydantic import BaseModel, ConfigDict, Field, model_validator


class ProductBase(BaseModel):
    description: str = ""
    category: str = ""
    name: str = Field(..., min_length=1, max_length=200)
    hsn: str = Field(..., min_length=1, max_length=20)
    price: float = Field(..., ge=0, allow_inf_nan=False)
    stock: int = Field(default=0, ge=0)
    unit: str | None = Field(default=None, max_length=20)
    gst_rate: float | None = Field(default=None, ge=0, le=100, allow_inf_nan=False)


class ProductCreate(ProductBase):
    pass


class ProductUpdate(BaseModel):
    expected_stock: int | None = None
    description: str | None = None
    category: str | None = None
    @model_validator(mode="before")
    @classmethod
    def reject_required_nulls(cls, values):
        if isinstance(values, dict) and any(k in values and values[k] is None for k in ['name', 'hsn', 'price', 'stock', 'description', 'category']):
            raise ValueError("Required fields cannot be null")
        return values

    name: str | None = Field(default=None, min_length=1, max_length=200)
    hsn: str | None = Field(default=None, min_length=1, max_length=20)
    price: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    stock: int | None = Field(default=None, ge=0)
    unit: str | None = Field(default=None, max_length=20)
    gst_rate: float | None = Field(default=None, ge=0, le=100, allow_inf_nan=False)


class ProductStockUpdate(BaseModel):
    stock_delta: int = Field(...)
    reason: str | None = Field(default=None)


class ProductResponse(ProductBase):
    id: UUID
    code: str | None = None
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)
