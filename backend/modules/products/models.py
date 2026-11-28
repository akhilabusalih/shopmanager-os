"""
ShopManager OS — Product Document Model (MongoDB)
"""

from decimal import Decimal

from backend.shared.database.mongo_model import BaseMongoModel


class ProductDoc(BaseMongoModel):
    """
    MongoDB document entity for inventory items.
    Stored in collection 'products' with price and gst_rate as Decimal128.
    """

    description: str = ""
    category: str = ""
    name: str
    hsn: str
    price: Decimal
    stock: int = 0
    unit: str | None = None
    gst_rate: Decimal | None = None
    low_stock_threshold: int = 5

    def __repr__(self) -> str:
        return f"<Product id={self.id} name={self.name!r} stock={self.stock}>"


Product = ProductDoc
