"""
ShopManager OS — Atomic Invoice Number Generator (MongoDB)
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone, timedelta

from pymongo import ReturnDocument
from pymongo.asynchronous.database import AsyncDatabase

logger = logging.getLogger(__name__)

COLLECTION = "counters"


def _financial_year_key(prefix: str, dt: datetime | None = None) -> str:
    """
    Return the counter _id for the given datetime under the Indian FY convention.
    Indian financial year starts April 1 (e.g. April 1 2026 -> INV_FY2026_27).
    """
    dt = dt or datetime.now(timezone(timedelta(hours=5, minutes=30)))
    fy_start = dt.year - 1 if dt.month < 4 else dt.year
    fy_end_short = (fy_start + 1) % 100
    return f"{prefix}_FY{fy_start}_{fy_end_short:02d}"


def _calendar_year_key(prefix: str, dt: datetime | None = None) -> str:
    """Return counter _id using calendar year (Jan 1 reset)."""
    dt = dt or datetime.now(timezone(timedelta(hours=5, minutes=30)))
    return f"{prefix}_{dt.year}"


async def next_invoice_number(
    db: AsyncDatabase,
    prefix: str = "INV",
    reset_policy: str = "financial_year",
    dt: datetime | None = None,
    session=None,
    starting_number: int = 1,
) -> str:
    """
    Atomically allocate the next invoice number for a given prefix and period.
    """
    counter_id = (
        _financial_year_key(prefix, dt)
        if reset_policy == "financial_year"
        else _calendar_year_key(prefix, dt)
    )
    col = db[COLLECTION]
    await col.update_one({"_id": counter_id}, {"$setOnInsert": {"seq": max(1, starting_number) - 1}}, upsert=True, session=session)
    doc = await col.find_one_and_update(
        {"_id": counter_id},
        {"$inc": {"seq": 1}},
        upsert=True,
        return_document=ReturnDocument.AFTER,
        session=session,
    )
    seq = doc["seq"]
    invoice_no = f"{counter_id}-{seq:05d}"
    logger.info("Allocated invoice number: %s", invoice_no)
    return invoice_no


async def peek_next_invoice_number(
    db: AsyncDatabase,
    prefix: str = "INV",
    reset_policy: str = "financial_year",
    dt: datetime | None = None,
    session=None,
    starting_number: int = 1,
) -> str:
    """
    Non-reserving preview of what the NEXT invoice number would be.
    """
    counter_id = (
        _financial_year_key(prefix, dt)
        if reset_policy == "financial_year"
        else _calendar_year_key(prefix, dt)
    )
    col = db[COLLECTION]
    doc = await col.find_one({"_id": counter_id})
    next_seq = max((doc["seq"] + 1) if doc else 1, starting_number)
    return f"{counter_id}-{next_seq:05d}"
