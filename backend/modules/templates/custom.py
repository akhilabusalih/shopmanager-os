"""Restricted Jinja and static HTML for uploaded print layouts."""

from functools import lru_cache
from html.parser import HTMLParser
import re
from typing import Literal

from jinja2 import StrictUndefined, TemplateError, nodes
from jinja2.sandbox import ImmutableSandboxedEnvironment

from backend.modules.billing.money_words import inr_words
from backend.shared.exceptions.app_exceptions import ValidationException

TemplateKind = Literal["a4", "thermal"]
MAX_SOURCE = 64 * 1024
PRINT_POLICY = "default-src 'none'; img-src data:; font-src data:; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'"
PRINT_HEADERS = {"Content-Security-Policy": f"sandbox; {PRINT_POLICY}", "Cache-Control": "no-store"}
IMAGE = re.compile(r"data:image/(?:png|jpeg|gif|webp);base64,[A-Za-z0-9+/=]+\Z", re.ASCII)
FIELDS = {
    "shop": "name address city state pin_code phone email gstin logo terms footer bank_name account_number ifsc upi_id".split(),
    "invoice": "invoice_no invoice_date transaction_time customer_name customer_phone customer_address customer_gstin customer_state payment_method status subtotal discount cgst sgst igst total amount_in_words".split(),
    "item": "description hsn qty unit rate basis discount gst_rate taxable_amt cgst_amt sgst_amt igst_amt total_amt".split(),
    "tax": ["label", "amount"],
    "paper": ["width", "kind"],
}
REQUIRED = {"shop": {"name"}, "invoice": {"invoice_no", "invoice_date", "subtotal", "discount", "total"},
            "item": {"description", "qty", "rate", "total_amt"}, "tax": {"label", "amount"}}
NODES = (nodes.Template, nodes.Output, nodes.TemplateData, nodes.Name, nodes.Getattr, nodes.Const,
         nodes.Filter, nodes.If, nodes.For, nodes.Compare, nodes.Operand, nodes.And, nodes.Or, nodes.Not)
class PrintEnvironment(ImmutableSandboxedEnvironment):
    def getattr(self, obj, attribute):
        if isinstance(obj, dict) and attribute in obj:
            return obj[attribute]
        return self.undefined(obj=obj, name=attribute)


ENV = PrintEnvironment(autoescape=True, undefined=StrictUndefined)
ENV.globals.clear()
ENV.filters = {name: ENV.filters[name] for name in ("default", "upper", "lower", "trim", "escape", "e")}


def field(node):
    if isinstance(node, nodes.Getattr) and isinstance(node.node, nodes.Name):
        return node.node.name, node.attr
    return "", ""


@lru_cache(maxsize=24)
def compile_custom(source: str, kind: TemplateKind):
    if not source or len(source.encode("utf-8")) > MAX_SOURCE:
        raise ValidationException("Use a UTF-8 template no larger than 64 KB.")
    header = re.match(r"\s*\{#\s*shopmanager:\s*(a4|thermal)\s*#\}", source)
    if not header or header[1] != kind:
        raise ValidationException(f"Start the file with {{# shopmanager: {kind} #}} to select its print format.")
    used = {root: set() for root in REQUIRED}
    count = 0

    def visit(node, scope=None, depth=0):
        nonlocal count
        count += 1
        if count > 1200 or depth > 24:
            raise ValidationException("Reduce the number or nesting of template expressions.")
        if not isinstance(node, NODES):
            raise ValidationException(f"Unsupported template operation on line {node.lineno}.")
        if isinstance(node, nodes.For):
            loop = {("invoice", "items"): "item", ("invoice", "tax_lines"): "tax"}.get(field(node.iter))
            if scope or not loop or not isinstance(node.target, nodes.Name) or node.target.name != loop or node.recursive or node.test or node.else_:
                raise ValidationException(f"Line {node.lineno}: use a single item or tax loop over the documented invoice lists.")
            for child in node.body:
                visit(child, loop, depth + 1)
            return
        if isinstance(node, nodes.Getattr):
            root, key = field(node)
            if root not in ("shop", "invoice", "paper", scope) or key not in FIELDS.get(root, ()):
                raise ValidationException(f"Unknown or unavailable template field on line {node.lineno}.")
            return
        if isinstance(node, nodes.Name):
            raise ValidationException(f"Use a documented field such as invoice.total on line {node.lineno}.")
        if isinstance(node, nodes.Filter) and (
            node.name not in ENV.filters or node.kwargs or node.dyn_args or node.dyn_kwargs
            or len(node.args) > (1 if node.name == "default" else 0)
            or any(not isinstance(arg, nodes.Const) for arg in node.args)
        ):
            raise ValidationException(f"Unsupported filter on line {node.lineno}.")
        if isinstance(node, nodes.Output):
            for value in node.nodes:
                while isinstance(value, nodes.Filter):
                    value = value.node
                root, key = field(value)
                if root in used:
                    used[root].add(key)
        for child in node.iter_child_nodes():
            visit(child, scope, depth + 1)

    try:
        visit(ENV.parse(source))
        missing = [f"{root}.{key}" for root, required in REQUIRED.items() for key in sorted(required - used[root])]
        if missing:
            raise ValidationException("Include these printable fields: " + ", ".join(missing))
        return ENV.from_string(source)
    except TemplateError as error:
        raise ValidationException(f"Jinja syntax error on line {getattr(error, 'lineno', 1)}. Check the expression and closing blocks.") from error
    except RecursionError as error:
        raise ValidationException("The template is nested too deeply.") from error


TAGS = set("html head body title style main header footer section article aside div p span h1 h2 h3 h4 h5 h6 strong b em i small table thead tbody tfoot tr td th colgroup col ul ol li dl dt dd br hr img".split())
VOID_TAGS = {"br", "hr", "img", "col"}
ATTRS = {"class", "id", "style", "alt", "src", "width", "height", "colspan", "rowspan", "scope", "lang", "dir"}
UNSAFE_CSS = re.compile(
    r"\\|[<>@]|/\*|\b(?:url|image-set|expression|src)\s*\(|"
    r"\b(?:display\s*:\s*none|visibility\s*:\s*hidden|opacity\s*:\s*0(?:\.0+)?\s*(?:[;!}]|$))",
    re.I,
)


class PrintMarkup(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tags = []
        self.text = []

    def handle_decl(self, decl):
        if decl.lower() != "doctype html":
            raise ValidationException("Only the HTML doctype is supported.")

    def handle_pi(self, data):
        raise ValidationException("Processing instructions are unavailable in print layouts.")

    unknown_decl = handle_pi

    def handle_starttag(self, tag, attrs):
        if tag not in TAGS or len({name for name, _ in attrs}) != len(attrs):
            raise ValidationException("Use supported static HTML elements and unique attributes.")
        if tag not in VOID_TAGS:
            self.tags.append(tag)
        for name, value in attrs:
            if name not in ATTRS or (name == "src" and (tag != "img" or not IMAGE.fullmatch(value or ""))):
                raise ValidationException("Use static attributes and embedded PNG, JPEG, GIF or WebP images.")
            if name == "style" and UNSAFE_CSS.search(value or ""):
                raise ValidationException("Use local CSS without imports, URL references or page-size rules.")

    def handle_endtag(self, tag):
        if not self.tags or self.tags.pop() != tag:
            raise ValidationException("Match each HTML opening tag with its closing tag.")

    def handle_startendtag(self, tag, attrs):
        if tag not in VOID_TAGS:
            raise ValidationException("Only void HTML elements such as img or br can self-close.")
        self.handle_starttag(tag, attrs)

    def close(self):
        super().close()
        if self.tags:
            raise ValidationException("Close each HTML element before the end of the file.")

    def handle_data(self, data):
        if self.tags and self.tags[-1] == "style":
            if UNSAFE_CSS.search(data):
                raise ValidationException("Use local CSS without imports, URL references or page-size rules.")
        else:
            self.text.append(data)


def width_for(kind, settings):
    width = settings.get("print", {}).get("thermalWidth", "80mm")
    return "210mm" if kind == "a4" else width if width in ("58mm", "80mm") else "80mm"


def amount(value):
    return f"{value:.2f}"


def print_context(invoice, settings, kind):
    shop, gst, details = (settings.get(key, {}) for key in ("shop", "gst", "invoice"))
    logo = settings.get("branding", {}).get("logoUrl", "")
    logo = logo if isinstance(logo, str) and len(logo) <= 524288 and IMAGE.fullmatch(logo) else ""
    lines = []
    for item in invoice.items:
        saved = item.calculation
        lines.append(dict(description=item.description, hsn=item.hsn, qty=item.qty, unit=item.unit or "",
                          rate=str(saved.pricing.rate.amount) if saved else str(item.rate),
                          basis=saved.pricing.rate.basis if saved else "exclusive",
                          discount=amount(saved.discount) if saved else "—", gst_rate=f"{item.gst_rate:g}",
                          **{key: amount(getattr(item, key)) if item.amount_source(key) != "unavailable" else "—"
                             for key in ("taxable_amt", "cgst_amt", "sgst_amt", "igst_amt", "total_amt")}))
    tax = [{"label": key.upper(), "amount": amount(getattr(invoice, key))}
           for key in ("cgst", "sgst", "igst") if getattr(invoice, key)]
    return {
        "shop": {**{key: shop.get(key, "") for key in ("address", "city", "state", "phone", "email")},
                 "name": shop.get("businessName", ""), "pin_code": shop.get("pinCode", ""), "gstin": gst.get("gstin", ""),
                 "logo": logo, "terms": details.get("terms", ""), "footer": details.get("signatureText", ""),
                 "bank_name": details.get("bankName", ""), "account_number": details.get("accountNumber", ""),
                 "ifsc": details.get("ifsc", ""), "upi_id": details.get("upiId", "")},
        "invoice": {**{key: getattr(invoice, key) or "" for key in ("invoice_no", "customer_name", "customer_phone",
                     "customer_address", "customer_gstin", "customer_state", "payment_method", "status")},
                    **{key: amount(getattr(invoice, key)) for key in ("subtotal", "cgst", "sgst", "igst", "total")},
                    "invoice_date": invoice.invoice_date.date().isoformat(),
                    "transaction_time": invoice.created_at.isoformat(timespec="seconds") if "created_at" in invoice.model_fields_set else "",
                    "discount": amount(invoice.calculation.discount_total) if invoice.calculation else "—",
                    "amount_in_words": inr_words(invoice.total), "items": lines, "tax_lines": tax},
        "paper": {"width": width_for(kind, settings), "kind": kind},
    }


def render_custom(source, invoice, settings, kind, *, validate_fields=False):
    context = print_context(invoice, settings, kind)
    chunks, size = [], 0
    try:
        for chunk in compile_custom(source, kind).generate(**context):
            size += len(chunk)
            if size > 4 * 1024 * 1024:
                raise ValidationException("The rendered layout exceeds the print size limit.")
            chunks.append(chunk)
        html = "".join(chunks)
        parser = PrintMarkup()
        parser.feed(html)
        parser.close()
    except (TemplateError, TypeError, ValueError, AssertionError) as error:
        raise ValidationException("The template could not render with the saved invoice fields.") from error
    if validate_fields:
        visible = " ".join(parser.text).casefold()
        sample = context["invoice"]
        fields = [sample[key] for key in ("invoice_no", "invoice_date", "subtotal", "discount", "total")]
        fields += [item[key] for item in sample["items"] for key in ("description", "total_amt")]
        fields += [line["label"] for line in sample["tax_lines"]]
        if any(str(value).casefold() not in visible for value in fields):
            raise ValidationException("The sample must visibly print its invoice details, discounts, lines, tax breakdown and payable amount.")
    width = context["paper"]["width"]
    page = "A4" if kind == "a4" else "auto"
    return (f'<!doctype html><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="{PRINT_POLICY}">'
            f'<style>@page{{size:{page};margin:0}} html,body{{margin:0;max-width:{width};overflow-wrap:anywhere}}'
            f'body{{width:{width};box-sizing:border-box}} img{{max-width:100%}}</style>{html}')
