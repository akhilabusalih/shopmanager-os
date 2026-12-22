from backend.modules.billing.money_words import inr_words
from backend.modules.settings.service import DEFAULT_SETTINGS
from backend.modules.templates.rendering_service import TemplateRenderingService
from backend.modules.templates.versions import render_version, sample_invoice


def test_a4_design_prints_saved_total_words_and_operator_with_optional_transport():
    invoice = sample_invoice(True).model_copy(update={
        "signatory_name": "Issuing & Operator", "transportation_mode": "Road",
    })
    settings = {**DEFAULT_SETTINGS, "shop": {"businessName": "Test & Paper"}}
    html = TemplateRenderingService.render_html(render_version("a4", None), invoice, settings)
    assert "Test &amp; Paper" in html
    assert "Issuing &amp; Operator" in html
    assert f"{invoice.total:.2f}" in html
    assert inr_words(invoice.total) in html
    assert 'style="left:463px;top:778px;">IGST</div>' in html and "CGST" not in html
    assert "TRANSPORTATION MODE" in html and "Road" in html
    assert "VEHICLE NO." not in html and "Rounding Off" in html

    invoice = invoice.model_copy(update={"transportation_mode": None, "vehicle_number": None})
    html = TemplateRenderingService.render_html(render_version("a4", None), invoice, settings)
    assert "TRANSPORTATION MODE" not in html and "VEHICLE NO." not in html
    assert 'class="top no-transport"' in html


def test_a4_design_keeps_supplied_rate_heading_and_tax_footer():
    template = render_version("a4", None)
    invoice = sample_invoice(False, uniform_gst=True)
    html = TemplateRenderingService.render_html(template, invoice, DEFAULT_SETTINGS)
    assert "RATE / 1000" in html
    assert 'CGST @ <span class="r">9</span> %' in html
    assert 'SGST @ <span class="r">9</span> %' in html
    assert f">{invoice.cgst:.2f}</div>" in html and f">{invoice.sgst:.2f}</div>" in html
    assert "Goods once sold will not be taken back or exchanged." in html
    assert "Interest @18%" not in html and "Subject to local jurisdiction" not in html
    assert "Taxable subtotal:" not in html and "Discount:" not in html

    mixed = TemplateRenderingService.render_html(template, sample_invoice(False), DEFAULT_SETTINGS)
    assert "CGST @ " not in mixed and "SGST @ " not in mixed
