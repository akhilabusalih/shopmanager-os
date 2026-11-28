"""
ShopManager OS — Customer Document Model (MongoDB)
"""

from backend.shared.database.mongo_model import BaseMongoModel


class CustomerDoc(BaseMongoModel):
    """
    MongoDB document entity for clients/customers in ShopManager OS.
    Stored in collection 'customers'.
    """

    name: str
    phone: str
    email: str | None = None
    address: str = ""
    city: str | None = None
    state: str
    state_code: str
    pincode: str | None = None
    gstin: str | None = None

    def __repr__(self) -> str:
        return f"<Customer id={self.id} name={self.name!r}>"


Customer = CustomerDoc
