"""Independent, atomic print-template histories in the existing settings store."""

from datetime import datetime, timezone
from decimal import Decimal
from functools import lru_cache
import re
from pathlib import PurePath
from uuid import UUID, uuid4

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator
from pymongo.errors import DuplicateKeyError

from backend.modules.billing.calculator import PricedLine, calculate_invoice
from backend.modules.billing.models import CalculationRevision, LineDiscountStage, PricingRevision, SellingRate, TaxContext
from backend.modules.billing.pricing import PriceResolver
from backend.modules.invoices.models import InvoiceDoc
from backend.modules.templates.custom import MAX_SOURCE, TemplateKind, width_for
from backend.modules.templates.a4_design import A4_DESIGN
from backend.modules.templates.default_templates import THERMAL_DEFAULT_TEMPLATE
from backend.modules.templates.models import InvoiceTemplate
from backend.modules.templates.rendering_service import TemplateRenderingService
from backend.monitoring.events import emit
from backend.shared.exceptions.app_exceptions import ConflictException, NotFoundException, ValidationException

STATE_IDS = {kind: f"invoice_template_versions_{kind}" for kind in ("a4", "thermal")}
MAX_VERSIONS = 100
DEFAULTS = {"a4": A4_DESIGN, "thermal": THERMAL_DEFAULT_TEMPLATE}
FILENAMES = {".html", ".htm", ".j2", ".jinja", ".jinja2"}


class Version(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: UUID
    name: str = Field(min_length=1, max_length=100)
    content: str = Field(min_length=1, max_length=MAX_SOURCE)
    uploaded_by: str = Field(min_length=1, max_length=100)
    uploaded_at: AwareDatetime
    previewed: bool = False
    activated_by: str | None = Field(default=None, max_length=100)
    activated_at: AwareDatetime | None = None


class Activation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version_id: UUID | None
    actor: str = Field(min_length=1, max_length=100)
    at: AwareDatetime


class TemplateState(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: UUID = Field(default_factory=uuid4)
    versions: list[Version] = Field(default_factory=list, max_length=MAX_VERSIONS)
    activations: list[Activation] = Field(default_factory=list, max_length=500)

    @model_validator(mode="after")
    def valid_references(self):
        ids = {row.id for row in self.versions}
        tested = {row.id for row in self.versions if row.previewed}
        if len(ids) != len(self.versions) or any(
            event.version_id is not None and event.version_id not in tested for event in self.activations
        ):
            raise ValueError("Invalid template version references")
        return self

    def find(self, version_id: UUID) -> Version:
        for row in self.versions:
            if row.id == version_id:
                return row
        raise NotFoundException("Template version not found for this print format.")

@lru_cache(maxsize=4)
def sample_invoice(interstate: bool, *, uniform_gst: bool = False) -> InvoiceDoc:
    now = datetime(2026, 11, 12, 10, 45, tzinfo=timezone.utc)
    metadata = dict(approved_at=now, approved_by="sample", approval_reference="sample")
    pricing = PricingRevision(**metadata)
    policy = CalculationRevision(**metadata, line_discount=LineDiscountStage(percent=Decimal("10")))
    resolver = PriceResolver(pricing)
    lines = [
        PricedLine(id=key, description=name, hsn=hsn, qty=qty, unit="pcs", gst_percent=Decimal(gst),
                   pricing=resolver.resolve(None, manual_rate=SellingRate(amount=Decimal(rate), basis="exclusive"),
                                           authorized_manual_actor="sample"))
        for key, name, hsn, qty, rate, gst in (
            ("item-1", "Premium stainless-steel insulated delivery container with adjustable carrying handle", "7323", 2, "100", "18"),
            ("item-2", "Registered printed notebook", "4820", 3, "50", "18" if uniform_gst else "5"),
        )
    ]
    result = calculate_invoice(lines, pricing, policy, TaxContext(
        seller_state="32", place_of_supply="27" if interstate else "32", source="verified_destination",
    ))
    return InvoiceDoc(invoice_no="SAMPLE-2026-0042", invoice_date=now, created_at=now, customer_name="Example Retail Ltd.",
                      customer_address="12 Market Road", customer_gstin="32ABCDE1234F1Z5", payment_method="UPI",
                      signatory_name="Sample operator",
                      items=list(result.items), subtotal=result.subtotal, cgst=result.cgst, sgst=result.sgst,
                      igst=result.igst, total=result.total, calculation=result.calculation)


def render_version(kind, row):
    if row is None:
        return InvoiceTemplate(name="Built-in default", template_type=kind, content=DEFAULTS[kind], is_default=True)
    return InvoiceTemplate(id=str(row.id), name=row.name, template_type=kind, content=row.content, managed=True)


def verify_version(kind, row, settings):
    for interstate in (False, True):
        TemplateRenderingService.render_html(render_version(kind, row), sample_invoice(interstate),
                                             settings, validate_fields=True)


class TemplateVersions:
    def __init__(self, db):
        self.records = db["app_settings"]

    async def read(self, kind: TemplateKind):
        row = await self.records.find_one({"_id": STATE_IDS[kind]})
        return TemplateState.model_validate(row["value"]) if row else None

    async def active_layout(self, kind: TemplateKind):
        # Print requests need only the selected version, even with a long history.
        matching = {"$filter": {"input": "$versions", "as": "candidate",
                                "cond": {"$eq": ["$$candidate.id", "$event.version_id"]}}}
        cursor = await self.records.aggregate([
            {"$match": {"_id": STATE_IDS[kind]}},
            {"$project": {"event": {"$arrayElemAt": ["$value.activations", -1]}, "versions": "$value.versions"}},
            {"$match": {"event": {"$type": "object"}}},
            {"$project": {"selected": "$event.version_id", "version": {"$first": matching}}},
        ])
        rows = await cursor.to_list(length=1)
        if not rows:
            return None
        selected = rows[0]
        if selected.get("selected") is None:
            return render_version(kind, None)
        if "version" not in selected:
            raise ValidationException("The active template version is missing. Restore a valid layout in Invoice Templates.")
        return render_version(kind, Version.model_validate(selected["version"]))

    async def persist(self, kind, previous, updated):
        record = {"_id": STATE_IDS[kind], "value": updated.model_dump(mode="json")}
        try:
            if previous is None:
                await self.records.insert_one(record)
            else:
                saved = await self.records.replace_one(
                    {"_id": record["_id"], "value.revision": str(previous.revision)}, record)
                if saved.matched_count != 1:
                    raise ConflictException("This template history changed. Reload it before continuing.")
        except DuplicateKeyError as error:
            raise ConflictException("This template history changed. Reload it before continuing.") from error

    async def upload(self, kind, filename, raw, actor, settings):
        name = PurePath(filename.replace("\\", "/")).name
        if PurePath(name).suffix.lower() not in FILENAMES or not re.fullmatch(r"[\w .()\-]{1,100}", name):
            raise ValidationException("Choose an HTML or Jinja template with a simple file name.")
        if len(raw) > MAX_SOURCE:
            raise ValidationException("The template exceeds the 64 KB limit.")
        try:
            content = raw.decode("utf-8-sig")
        except UnicodeDecodeError as error:
            raise ValidationException("Save the template as UTF-8 and upload it again.") from error
        if not content.strip():
            raise ValidationException("The selected template file is empty.")
        row = Version(id=uuid4(), name=name, content=content, uploaded_by=actor, uploaded_at=datetime.now(timezone.utc))
        verify_version(kind, row, settings)
        previous = await self.read(kind)
        versions = previous.versions if previous else []
        if len(versions) >= MAX_VERSIONS:
            raise ConflictException("This print format has reached its template limit. Remove an unused draft first.")
        updated = TemplateState(versions=[*versions, row], activations=previous.activations if previous else [])
        await self.persist(kind, previous, updated)
        return row

    async def preview(self, kind, version_id, settings, interstate):
        state = await self.read(kind)
        row = state.find(version_id) if version_id and state else None
        if version_id and row is None:
            raise NotFoundException("Template version not found for this print format.")
        html = TemplateRenderingService.render_html(render_version(kind, row), sample_invoice(interstate), settings)
        return {"html": html, "width": width_for(kind, settings)}

    async def change(self, kind, revision, version_id, actor, settings, operation):
        previous = await self.read(kind)
        if (previous.revision if previous else None) != revision:
            raise ConflictException("This template history changed. Reload it before continuing.")
        state = previous or TemplateState()
        if operation == "previewed":
            row = state.find(version_id)
            verify_version(kind, row, settings)
            versions = [entry.model_copy(update={"previewed": True}) if entry.id == version_id else entry
                        for entry in state.versions]
            updated = TemplateState(versions=versions, activations=state.activations)
        elif operation == "delete":
            row = state.find(version_id)
            if row.activated_at or any(event.version_id == version_id for event in state.activations):
                raise ConflictException("Published template versions are retained for rollback.")
            updated = TemplateState(versions=[row for row in state.versions if row.id != version_id], activations=state.activations)
        else:
            if version_id:
                row = state.find(version_id)
                if not row.previewed:
                    raise ConflictException("Preview and confirm the sample print before activation.")
                verify_version(kind, row, settings)
            event = Activation(version_id=version_id, actor=actor, at=datetime.now(timezone.utc))
            versions = [row.model_copy(update={"activated_by": actor, "activated_at": event.at})
                        if row.id == version_id else row for row in state.versions]
            updated = TemplateState(versions=versions, activations=[*state.activations[-499:], event])
        await self.persist(kind, previous, updated)
        emit("application", "INFO", __name__, "template.version_change", kind=kind, stage=operation, outcome="success",
             actor_id=actor, version_id=str(version_id) if version_id else None)
        return updated
