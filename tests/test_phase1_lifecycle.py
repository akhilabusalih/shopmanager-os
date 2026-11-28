"""
Phase 1 Test Suite — Configuration, Driver & Controlled Connection Lifecycle

Tests:
    1. Settings and configuration loading for MongoDB
    2. PyMongo AsyncMongoClient singleton and connection pool settings
    3. Fast connection failure detection and DatabaseConnectionError with diagnostic banner
    4. Clean connection pool closure
    5. Decimal128 conversion fidelity check for Indian GST rounding
"""

import asyncio
import io
import sys
import time
from decimal import Decimal, ROUND_HALF_UP

import pytest
from bson.decimal128 import Decimal128
from pymongo import AsyncMongoClient

from backend.config.database import (
    DatabaseConnectionError,
    close_database_connection,
    get_database,
    get_mongo_client,
    verify_database_connection,
)
from backend.config.settings import get_settings


def test_mongodb_settings_loading():
    """Verify that settings load with correct MongoDB defaults."""
    settings = get_settings()
    assert settings.MONGODB_URL.startswith("mongodb://")
    assert settings.MONGODB_DATABASE == "shopmanager"
    assert settings.DB_CONNECT_TIMEOUT_MS == 2000
    assert hasattr(settings, "MAINTENANCE_MODE")


def test_mongo_client_singleton_and_pool_config():
    """Verify AsyncMongoClient configuration parameters."""
    client = get_mongo_client()
    assert isinstance(client, AsyncMongoClient)

    # Verify pool configuration
    assert client.options.pool_options.min_pool_size == 0
    assert client.options.pool_options.max_pool_size == 20
    assert client.options.server_selection_timeout == 2.0  # 2000ms = 2.0s
    assert client.options.pool_options.connect_timeout == 2.0

    # Verify database handle
    db = get_database()
    assert db.name == "shopmanager"


@pytest.mark.asyncio
async def test_fast_connection_failure_and_banner():
    """
    Verify that an unreachable MongoDB endpoint fails within the timeout,
    outputs the diagnostic banner to stderr, and raises DatabaseConnectionError.
    """
    settings = get_settings()
    original_url = settings.MONGODB_URL
    original_timeout = settings.DB_CONNECT_TIMEOUT_MS

    # Redirect to an unreachable port with short 500ms timeout for test speed
    settings.MONGODB_URL = "mongodb://127.0.0.1:29999"
    settings.DB_CONNECT_TIMEOUT_MS = 500
    await close_database_connection()

    stderr_capture = io.StringIO()
    sys.stderr = stderr_capture

    t_start = time.perf_counter()
    try:
        with pytest.raises(DatabaseConnectionError):
            await verify_database_connection()

        elapsed_ms = (time.perf_counter() - t_start) * 1000
        # Should fail fast near 500ms (with small margin), not hang for 30s default
        assert elapsed_ms < 2500, f"Connection failure took too long: {elapsed_ms}ms"

        # Check banner content
        captured_output = stderr_capture.getvalue()
        assert "[ERROR] DATABASE CONNECTION FAILED" in captured_output
        assert "Troubleshooting & Remediation:" in captured_output
        assert "net start MongoDB" in captured_output

    finally:
        sys.stderr = sys.__stderr__
        settings.MONGODB_URL = original_url
        settings.DB_CONNECT_TIMEOUT_MS = original_timeout
        await close_database_connection()


@pytest.mark.asyncio
async def test_clean_client_closure():
    """Verify close_database_connection resets client state cleanly."""
    client = get_mongo_client()
    assert client is not None
    await close_database_connection()
    from backend.config import database as db_mod
    assert db_mod._mongo_client is None


def test_decimal128_gst_precision_fidelity():
    """
    Verify that Decimal128 correctly handles monetary calculations and
    avoids IEEE 754 floating-point rounding errors.
    """
    # Classic float precision bug: 0.1 + 0.2 != 0.3
    float_sum = 0.1 + 0.2
    assert float_sum != 0.3  # Standard float fails

    # Decimal / Decimal128 precision
    d1 = Decimal("0.1")
    d2 = Decimal("0.2")
    dec_sum = d1 + d2
    assert dec_sum == Decimal("0.3")

    # Round trip to BSON Decimal128
    bson_dec = Decimal128(dec_sum)
    restored = bson_dec.to_decimal()
    assert restored == Decimal("0.3")

    # GST Calculation example: rate=2499.00, gst_rate=18%
    # CGST (9%) = 2499.00 * 0.09 = 224.91
    rate = Decimal("2499.00")
    cgst_rate = Decimal("0.09")
    cgst_amount = (rate * cgst_rate).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    assert cgst_amount == Decimal("224.91")

    # Convert to Decimal128
    d128_cgst = Decimal128(cgst_amount)
    assert str(d128_cgst) == "224.91"

    # Frontend float serialization (2 decimal places)
    frontend_val = float(d128_cgst.to_decimal())
    assert frontend_val == 224.91
