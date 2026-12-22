"""
ShopManager OS — Invoice Template Document Model (MongoDB)
"""

from backend.shared.database.mongo_model import BaseMongoModel


class InvoiceTemplateDoc(BaseMongoModel):
    """
    MongoDB document entity for HTML/Jinja2 invoice templates.
    Stored in collection 'invoice_templates'.
    """

    name: str
    template_type: str  # "a4" or "thermal"
    content: str
    is_default: bool = False
    managed: bool = False

    def __repr__(self) -> str:
        return f"<InvoiceTemplate id={self.id} name={self.name!r} type={self.template_type}>"


InvoiceTemplate = InvoiceTemplateDoc
