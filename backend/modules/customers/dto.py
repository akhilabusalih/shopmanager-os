"""
ShopManager OS — Customer DTOs
"""

from datetime import datetime
from uuid import UUID
from pydantic import BaseModel, ConfigDict, Field, model_validator, field_validator

from backend.shared.validators.gstin_validator import validate_gstin


class CustomerBase(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    phone: str = Field(default="", max_length=20)
    email: str | None = Field(default=None, max_length=100)
    
    address: str = Field(default="")
    city: str | None = Field(default=None, max_length=100)
    state: str = Field(..., min_length=1, max_length=50)
    state_code: str = Field(..., min_length=1, max_length=5)
    pincode: str | None = Field(default=None, max_length=20)
    
    gstin: str | None = Field(default=None, max_length=15)

    @field_validator("gstin")
    @classmethod
    def validate_gstin_format(cls, v: str | None) -> str | None:
        if v:
            v = v.strip().upper()
            if not validate_gstin(v):
                raise ValueError("Invalid GSTIN format")
        return v


class CustomerCreate(CustomerBase):
    pass


class CustomerUpdate(BaseModel):
    @model_validator(mode="before")
    @classmethod
    def reject_required_nulls(cls, values):
        if isinstance(values, dict) and any(k in values and values[k] is None for k in ['name', 'phone', 'address', 'state', 'state_code']):
            raise ValueError("Required fields cannot be null")
        return values

    name: str | None = Field(default=None, min_length=1, max_length=100)
    phone: str | None = Field(default=None, max_length=20)
    email: str | None = Field(default=None, max_length=100)
    
    address: str | None = Field(default=None)
    city: str | None = Field(default=None, max_length=100)
    state: str | None = Field(default=None, min_length=1, max_length=50)
    state_code: str | None = Field(default=None, min_length=1, max_length=5)
    pincode: str | None = Field(default=None, max_length=20)
    
    gstin: str | None = Field(default=None, max_length=15)

    @field_validator("gstin")
    @classmethod
    def validate_gstin_format(cls, v: str | None) -> str | None:
        if v:
            v = v.strip().upper()
            if not validate_gstin(v):
                raise ValueError("Invalid GSTIN format")
        return v


class CustomerResponse(CustomerBase):
    id: UUID
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)
