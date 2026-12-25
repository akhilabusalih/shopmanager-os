"""
ShopManager OS — Product Document Model (MongoDB)
"""

from decimal import Decimal

from pydantic import Field, model_validator

from backend.modules.billing.models import PriceBasis
from backend.shared.database.mongo_model import BaseMongoModel


class ProductDoc(BaseMongoModel):
    """
    MongoDB document entity for inventory items.
    Stored in collection 'products' with price and gst_rate as Decimal128.
    """

    code: str | None = Field(default=None, pattern=r"^[A-Z0-9]{5}$")
    description: str = ""
    category: str = ""
    name: str
    hsn: str
    price: Decimal
    stock: int = 0
    unit: str | None = None
    gst_rate: Decimal | None = None
    low_stock_threshold: int = 5
    price_basis: PriceBasis | None = None
    price_revision: str | None = None
    maximum_unit_payable: Decimal | None = None

    @model_validator(mode="after")
    def verify_price_metadata(self):
        if (self.price_basis is None) != (self.price_revision is None):
            raise ValueError("Verified catalog prices require a basis and a revision")
        if self.maximum_unit_payable is not None and (
            not self.maximum_unit_payable.is_finite() or self.maximum_unit_payable < 0
        ):
            raise ValueError("A product price cap must be finite and nonnegative")
        return self

    def __repr__(self) -> str:
        return f"<Product id={self.id} name={self.name!r} stock={self.stock}>"


Product = ProductDoc
