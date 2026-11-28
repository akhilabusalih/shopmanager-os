"""
ShopManager OS — Template Rendering Service
"""

from jinja2 import Environment, BaseLoader

from backend.modules.invoices.models import Invoice
from backend.modules.settings.models import AppSettings
from backend.modules.templates.models import InvoiceTemplate


class DatabaseTemplateLoader(BaseLoader):
    """
    Load templates directly from our database model content string.
    In a more complex setup, this could query the DB, but we pass the content directly.
    """
    def __init__(self, template_content: str):
        self.template_content = template_content

    def get_source(self, environment, template):
        return self.template_content, template, lambda: True


class TemplateRenderingService:
    @staticmethod
    def render_html(template: InvoiceTemplate, invoice: Invoice, settings: dict) -> str:
        """
        Takes an InvoiceTemplate, an Invoice, and AppSettings.
        Returns the compiled HTML string.
        """
        # Existing installations may still contain the original shipped templates.
        # Supply their flat aliases while all new templates use the canonical schema.
        settings = {**settings,
                    "shop_name": settings.get("shop", {}).get("businessName", ""),
                    "shop_address": settings.get("shop", {}).get("address", ""),
                    "shop_phone": settings.get("shop", {}).get("phone", ""),
                    "shop_city": settings.get("shop", {}).get("city", ""),
                    "shop_gstin": settings.get("gst", {}).get("gstin", "")}
        content = template.content
        if invoice.igst and template.template_type == "thermal" and "invoice.igst" not in content:
            content = content.replace('<div class="totals">', '<div class="totals"><p>IGST: {{ "%.2f"|format(invoice.igst) }}</p>')
        if template.template_type == "thermal":
            width = settings.get("print", {}).get("thermalWidth", "80mm")
            if width not in ("58mm", "80mm"):
                width = "80mm"
            content = content.replace("width: 80mm", f"box-sizing: border-box; width: {width}")
        env = Environment(loader=DatabaseTemplateLoader(content), autoescape=True)
        
        # We also pass a format filter for currency if needed, though Jinja2 has string formatting
        jinja_template = env.get_template("invoice_template")
        
        # Pass MongoDB document models/dicts directly since Jinja supports attribute & dict access
        html_content = jinja_template.render(
            invoice=invoice,
            settings=settings
        )
        
        return html_content
