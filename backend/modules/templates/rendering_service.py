"""
ShopManager OS — Template Rendering Service
"""

from jinja2 import BaseLoader, Environment, TemplateError, meta
from jinja2.sandbox import ImmutableSandboxedEnvironment

from backend.monitoring.events import emit
from backend.modules.invoices.models import Invoice, LINE_AMOUNTS
from backend.modules.billing.money_words import inr_words
from backend.modules.templates.default_templates import A4_DEFAULT_TEMPLATE, THERMAL_DEFAULT_TEMPLATE
from backend.modules.templates.models import InvoiceTemplate
from backend.modules.templates.a4_design import A4_DESIGN, render_a4_design
from backend.modules.templates.custom import render_custom
from backend.shared.exceptions.app_exceptions import ValidationException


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
    def render_html(template: InvoiceTemplate, invoice: Invoice, settings: dict, *, validate_fields: bool = False) -> str:
        """
        Takes an InvoiceTemplate, an Invoice, and AppSettings.
        Returns the compiled HTML string.
        """
        if template.managed is True:
            return render_custom(template.content, invoice, settings, template.template_type, validate_fields=validate_fields)
        if template.template_type == "a4" and template.content in (A4_DEFAULT_TEMPLATE, A4_DESIGN):
            return render_a4_design(invoice, settings)
        # Existing installations may still contain the original shipped templates.
        # Supply their flat aliases while all new templates use the canonical schema.
        settings = {**settings,
                    "shop_name": settings.get("shop", {}).get("businessName", ""),
                    "shop_address": settings.get("shop", {}).get("address", ""),
                    "shop_phone": settings.get("shop", {}).get("phone", ""),
                    "shop_city": settings.get("shop", {}).get("city", ""),
                    "shop_gstin": settings.get("gst", {}).get("gstin", "")}
        content = template.content
        billing = None
        legacy_amount = '"%.2f"|format(item.qty * item.rate)'
        if invoice.calculation is not None:
            billing = {
                "version": invoice.calculation.schema_version,
                "discount": f"{invoice.calculation.discount_total:.2f}",
                "subtotal": f"{invoice.subtotal:.2f}", "cgst": f"{invoice.cgst:.2f}", "sgst": f"{invoice.sgst:.2f}",
                "igst": f"{invoice.igst:.2f}", "payable": f"{invoice.total:.2f}",
                "amount_in_words": inr_words(invoice.total),
                "lines": {
                    item.id: {
                        "rate": str(item.calculation.pricing.rate.amount),
                        "basis": item.calculation.pricing.rate.basis,
                        "discount": f"{item.calculation.discount:.2f}",
                        "taxable": f"{item.taxable_amt:.2f}", "total": f"{item.total_amt:.2f}",
                    }
                    for item in invoice.items if item.calculation is not None
                },
            }
            compatible_legacy = (legacy_amount in content and '<div class="totals">' in content
                                 and all(f"invoice.{field}" in content for field in ("subtotal", "cgst", "sgst", "total")))
            if content in (A4_DEFAULT_TEMPLATE, THERMAL_DEFAULT_TEMPLATE) or compatible_legacy:
                if template.template_type == "a4":
                    content = content.replace('<th>Amount</th>', '<th>Taxable</th><th>Amount</th>')
                    content = content.replace('<td>₹{{ "%.2f"|format(item.qty * item.rate) }}</td>',
                                              '<td>₹{{ billing.lines[item.id].taxable }}</td><td>₹{{ billing.lines[item.id].total }}</td>')
                content = content.replace(legacy_amount, 'billing.lines[item.id].total')
                content = content.replace('"%.2f"|format(item.rate)', 'billing.lines[item.id].rate')
                content = content.replace(
                    '{{ billing.lines[item.id].rate }}',
                    '{{ billing.lines[item.id].rate }} '
                    '{% if billing.lines[item.id].basis == "inclusive" %}(incl. GST){% endif %}',
                )
                content = content.replace(
                    '<div class="totals">',
                    '<div class="totals">{% if billing.discount != "0.00" %}'
                    '<p>Discount: ₹{{ billing.discount }}</p>{% endif %}<p>{{ billing.amount_in_words }}</p>',
                )
            try:
                uses_billing = "billing" in meta.find_undeclared_variables(Environment().parse(content))
            except TemplateError as exc:
                emit("business", "ERROR", __name__, "billing.snapshot_render_failed", reason="template_syntax", kind=template.template_type)
                raise ValidationException("The current invoice template has a syntax error.") from exc
            if "item.qty * item.rate" in content or not uses_billing:
                emit("business", "WARNING", __name__, "billing.snapshot_render_failed", reason="template_contract")
                raise ValidationException("This invoice template cannot show the saved billing calculation.")
            invoice = invoice.model_copy(update={"calculation": None, "items": [
                item.model_copy(update={"calculation": None}) for item in invoice.items
            ]})
        elif invoice.items and legacy_amount in content:
            billing = {"version": 0, "lines": {
                item.id: {"taxable": f"{item.taxable_amt:.2f}" if item.amount_source("taxable_amt") != "unavailable" else "—"}
                for item in invoice.items
            }}
            content = content.replace(legacy_amount, 'billing.lines[item.id].taxable')
            if any(item.amount_source(field) != "original" for item in invoice.items for field in LINE_AMOUNTS):
                content = content.replace('<div class="totals">', '<div class="totals">'
                    '<p>Historical line amounts may be unverified, reconstructed or unavailable. Invoice totals are shown as stored.</p>')
        if invoice.igst and template.template_type == "thermal" and "invoice.igst" not in content:
            content = content.replace('<div class="totals">', '<div class="totals"><p>IGST: {{ "%.2f"|format(invoice.igst) }}</p>')
        if template.template_type == "thermal":
            width = settings.get("print", {}).get("thermalWidth", "80mm")
            if width not in ("58mm", "80mm"):
                width = "80mm"
            content = content.replace("width: 80mm", f"box-sizing: border-box; width: {width}")
        env = ImmutableSandboxedEnvironment(loader=DatabaseTemplateLoader(content), autoescape=True)
        
        # We also pass a format filter for currency if needed, though Jinja2 has string formatting
        try:
            jinja_template = env.get_template("invoice_template")
            html_content = jinja_template.render(invoice=invoice, settings=settings, billing=billing)
        except TemplateError as exc:
            emit("business", "ERROR", __name__, "billing.snapshot_render_failed", reason="template_render", kind=template.template_type)
            raise ValidationException("The current invoice template could not render this invoice.") from exc
        if billing is not None and billing["version"] != 0:
            emit("business", "INFO", __name__, "billing.snapshot_rendered", outcome="success",
                 kind=template.template_type)
        
        return html_content
