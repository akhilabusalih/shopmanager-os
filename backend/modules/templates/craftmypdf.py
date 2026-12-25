"""Render the registered CraftMyPDF A4 design without recreating its layout."""

import asyncio
from decimal import Decimal
from io import BytesIO

import httpx
from fastapi.responses import Response
from pypdf import PdfReader, PdfWriter
from pypdf.errors import PyPdfError
from reportlab.pdfgen.canvas import Canvas

from backend.config.settings import Settings
from backend.modules.billing.money_words import inr_words
from backend.modules.invoices.models import InvoiceDoc
from backend.shared.exceptions.app_exceptions import AppException, ValidationException
from backend.shared.validators.gstin_validator import STATE_CODE_NAMES

SAMPLE_INVOICE_NO = "SAMPLE-2026-0042"
MAX_PDF_BYTES = 8 * 1024 * 1024


async def render_a4_sample(settings: Settings) -> bytes:
    return await render_pdf(
        settings,
        {
            "invoice_number": SAMPLE_INVOICE_NO,
            "date": "24-12-2026",
            "GSTIN": "32ABCDE1234F1Z5",
            "place": {"supply": "Kerala"},
            "transportation_mode": "Road",
            "vehicle_number": "KL-00-XX-0000",
            "supply_datetime": "24-12-2026 02:30 PM",
            "buyer_name": "Sample buyer",
            "buyer_address": "Sample billing address",
            "buyer_state": "Kerala",
            "buyer_state_code": "32",
            "buyer_gstin": "32ABCDE4321F1Z5",
            "items": [
                {"sl_no": 1, "description": "Sample paper pouch", "hsn_code": "4819",
                 "quantity": 5000, "rate_per_1000": 1200, "taxable_value": 6000, "amount": 6000},
                {"sl_no": 2, "description": "Sample kraft bag", "hsn_code": "4819",
                 "quantity": 2000, "rate_per_1000": 1500, "taxable_value": 3000, "amount": 3000},
            ],
            "cgst_rate": 9,
            "cgst_amount": 810,
            "sgst_rate": 9,
            "sgst_amount": 810,
            "rounding_off": 0,
            "invoice_amount": 10620,
            "invoice_amount_in_words": "Rupees Ten Thousand Six Hundred and Twenty Only",
            "signatory_name": "Sample operator",
        },
    )


def invoice_data(invoice: InvoiceDoc, shop_settings: dict, *, draft: bool) -> dict:
    if invoice.igst:
        raise ValidationException("The CraftMyPDF A4 template needs an IGST field before it can print this invoice.")
    if invoice.line_reconciliation() != "matched":
        raise ValidationException("The saved invoice amounts could not be reconciled for this A4 template.")

    tax_context = invoice.calculation.tax_context if invoice.calculation else None
    supply = tax_context.place_of_supply if tax_context else invoice.customer_state_code
    rates = sorted({Decimal(str(item.gst_rate)) / 2 for item in invoice.items})
    rate_label = "% / ".join(f"{rate.normalize():f}" for rate in rates)
    return {
        "invoice_number": "DRAFT" if draft else invoice.invoice_no,
        "date": invoice.invoice_date.strftime("%d-%m-%Y"),
        "GSTIN": shop_settings.get("gst", {}).get("gstin", ""),
        "place": {"supply": STATE_CODE_NAMES.get(supply, supply) or invoice.customer_state or ""},
        "transportation_mode": invoice.transportation_mode or "",
        "vehicle_number": invoice.vehicle_number or "",
        "supply_datetime": invoice.supply_datetime.strftime("%d-%m-%Y %I:%M %p") if invoice.supply_datetime else "",
        "buyer_name": invoice.customer_name,
        "buyer_address": invoice.customer_address or "",
        "buyer_state": invoice.customer_state or "",
        "buyer_state_code": invoice.buyer_state_code or invoice.customer_state_code or "",
        "buyer_gstin": invoice.customer_gstin or "",
        "items": [
            {"sl_no": number, "description": item.description, "hsn_code": item.hsn,
             "quantity": item.qty, "rate_per_1000": f"{item.rate * 1000:.2f}",
             "taxable_value": f"{item.taxable_amt:.2f}", "amount": f"{item.taxable_amt:.2f}"}
            for number, item in enumerate(invoice.items, 1)
        ],
        "cgst_rate": rate_label,
        "cgst_amount": f"{invoice.cgst:.2f}",
        "sgst_rate": rate_label,
        "sgst_amount": f"{invoice.sgst:.2f}",
        "rounding_off": "",
        "invoice_amount": f"{invoice.total:.2f}",
        "invoice_amount_in_words": inr_words(invoice.total),
        "signatory_name": invoice.signatory_name or "",
    }


async def render_a4_invoice(settings: Settings, invoice: InvoiceDoc, shop_settings: dict, *, draft: bool = False) -> Response:
    pdf = await render_pdf(settings, invoice_data(invoice, shop_settings, draft=draft))
    notice = "DRAFT - NOT A TAX INVOICE" if draft else "CANCELLED" if invoice.status == "Cancelled" else ""
    if notice:
        pdf = await asyncio.to_thread(mark_pdf, pdf, notice)
    return pdf_response(pdf)


def pdf_response(pdf: bytes) -> Response:
    return Response(pdf, media_type="application/pdf", headers={"Cache-Control": "no-store"})


def mark_pdf(pdf: bytes, notice: str) -> bytes:
    try:
        reader = PdfReader(BytesIO(pdf))
        writer = PdfWriter()
        if not len(reader.pages):
            raise ValueError("PDF has no pages")
        for source_page in reader.pages:
            page = writer.add_page(source_page)
            page.transfer_rotation_to_content()
            width, height = map(float, (page.mediabox.width, page.mediabox.height))
            overlay = BytesIO()
            canvas = Canvas(overlay, pagesize=(width, height))
            canvas.translate(width / 2, height / 2)
            canvas.rotate(30)
            canvas.setFillAlpha(0.3)
            canvas.setFont("Helvetica-Bold", 26)
            canvas.drawCentredString(0, 0, notice)
            canvas.save()
            page.merge_page(PdfReader(overlay).pages[0])
        output = BytesIO()
        writer.write(output)
        return output.getvalue()
    except (PyPdfError, ValueError) as exc:
        raise AppException("CraftMyPDF returned a PDF that could not be marked for printing.", status_code=502) from exc


async def render_pdf(settings: Settings, data: dict) -> bytes:
    key = settings.CRAFTMYPDF_API_KEY.get_secret_value().strip() if settings.CRAFTMYPDF_API_KEY else ""
    template_id = settings.CRAFTMYPDF_TEMPLATE_ID.strip()
    if not key or not template_id:
        raise AppException("Configure the CraftMyPDF API key and A4 template ID on the backend.", status_code=503)
    payload = {"template_id": template_id, "export_type": "file", "output_file": "invoice.pdf", "data": data}
    try:
        async with httpx.AsyncClient(timeout=15, follow_redirects=False) as client:
            async with client.stream("POST", "https://api.craftmypdf.com/v1/create",
                                     headers={"X-API-KEY": key}, json=payload) as response:
                if response.status_code in (401, 403, 404):
                    raise AppException("CraftMyPDF could not access this template. Check the backend key and template ID.",
                                       status_code=502)
                response.raise_for_status()
                pdf = bytearray()
                async for chunk in response.aiter_bytes():
                    if len(pdf) + len(chunk) > MAX_PDF_BYTES:
                        raise AppException("The CraftMyPDF preview exceeds the size limit.", status_code=502)
                    pdf.extend(chunk)
                if not pdf.startswith(b"%PDF-"):
                    raise AppException("CraftMyPDF did not return a PDF.", status_code=502)
                return bytes(pdf)
    except httpx.TimeoutException as exc:
        raise AppException("The CraftMyPDF preview timed out. Try again.", status_code=504) from exc
    except httpx.HTTPError as exc:
        raise AppException("CraftMyPDF could not generate the sample preview.", status_code=502) from exc
