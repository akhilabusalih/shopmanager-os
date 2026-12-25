"""
ShopManager OS — Database Configuration & Connection Lifecycle

Purpose:
    Configures database connectivity for ShopManager OS.
    Supports asynchronous MongoDB (PyMongo AsyncMongoClient) as primary backend,
    with backwards-compatible PostgreSQL/SQLAlchemy bridge during migration.

Responsibilities:
    - Manage AsyncMongoClient connection pool lifecycle (benchmarked: minPoolSize=0, maxPoolSize=20)
    - Perform fast pre-flight connection verification with controlled startup failure
    - Detect replica-set configuration required for multi-document ACID transactions
    - Provide dependency injection helpers for FastAPI routes and repositories
    - Maintain PostgreSQL compatibility bridge until migration is complete
"""

import asyncio
import logging
import sys
import time
from typing import Any, AsyncGenerator
from urllib.parse import urlparse

from pymongo import AsyncMongoClient
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.errors import ConnectionFailure, PyMongoError, ServerSelectionTimeoutError

from backend.config.settings import get_settings
from backend.monitoring.events import emit
from backend.monitoring.providers.mongo import DatabaseCommands

logger = logging.getLogger(__name__)
settings = get_settings()


class DatabaseConnectionError(RuntimeError):
    """Raised when the database connection cannot be established during startup."""
    pass


# =============================================================================
# MongoDB Async Client & Lifecycle
# =============================================================================

_mongo_client: AsyncMongoClient | None = None


def get_mongo_client() -> AsyncMongoClient:
    """
    Returns the singleton AsyncMongoClient instance, initializing it if needed.
    Benchmarked for retail desktop / local client usage:
      - minPoolSize=0: Avoids opening idle TCP sockets when quiet
      - maxPoolSize=20: Ample headroom for concurrent local requests
      - serverSelectionTimeoutMS=2000: Fails fast (2s) when offline
      - connectTimeoutMS=2000
      - maxIdleTimeMS=30000
    """
    global _mongo_client
    if _mongo_client is None:
        _mongo_client = AsyncMongoClient(
            settings.MONGODB_URL,
            tz_aware=True,
            minPoolSize=0,
            maxPoolSize=20,
            connectTimeoutMS=settings.DB_CONNECT_TIMEOUT_MS,
            serverSelectionTimeoutMS=settings.DB_CONNECT_TIMEOUT_MS,
            maxIdleTimeMS=30000,
            event_listeners=[DatabaseCommands()],
        )
    return _mongo_client


def get_database(name: str | None = None) -> AsyncDatabase:
    """
    Returns the active AsyncDatabase handle.
    """
    client = get_mongo_client()
    db_name = name or settings.MONGODB_DATABASE
    return client[db_name]


async def close_database_connection() -> None:
    """
    Gracefully closes all connections in the MongoDB client connection pool.
    """
    global _mongo_client
    if _mongo_client is not None:
        await _mongo_client.close()
        _mongo_client = None
        emit("database", "INFO", __name__, "mongo.pool_close")
        logger.info("MongoDB client connection pool closed cleanly.")


def _print_connection_failure_banner(db_url: str, exc: Exception) -> None:
    """
    Prints a prominent, actionable diagnostic banner to stderr explaining that MongoDB
    is offline and providing platform-specific recovery commands.
    """
    try:
        parsed = urlparse(db_url)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or 27017
    except Exception:
        host, port = "127.0.0.1", 27017

    banner = f"""
================================================================================
 [ERROR] DATABASE CONNECTION FAILED
================================================================================
 ShopManager OS backend cannot connect to MongoDB.

 Target:
   • URI:  mongodb://{host}:{port}
   • Error class: {type(exc).__name__}

 Troubleshooting & Remediation:
   1. Windows (Local Service):
      - Open Services (services.msc) and ensure 'MongoDB' is Running.
      - Or run in an administrator terminal:
          net start MongoDB

   2. Docker (Containerized MongoDB):
      - Verify container is running:
          docker ps -a --filter name=mongo
      - Start container with single-node replica set 'rs0':
          docker run -d -p 27017:27017 --name shopmanager-mongo mongo:7.0 --replSet rs0
      - Initialize replica set (wait 2s after container start):
          docker exec shopmanager-mongo mongosh --eval "rs.initiate({{_id:'rs0',members:[{{_id:0,host:'127.0.0.1:27017'}}]}})"

   3. Linux / macOS:
      - Linux: sudo systemctl start mongod
      - macOS: brew services start mongodb-community

   4. Verify backend/.env configuration:
      Verify the configured host, port, database name and replica set.
================================================================================
"""
    sys.stderr.write(banner)
    sys.stderr.flush()


async def verify_database_connection() -> dict[str, Any]:
    """
    Pre-flight database health check:
      1. Pings the server with a strict timeout (settings.DB_CONNECT_TIMEOUT_MS)
      2. Checks replica-set status (required for multi-document ACID transactions)
      3. Returns diagnostic metadata (ping latency, replica-set name, server version)

    Raises DatabaseConnectionError on failure after emitting the actionable banner.
    """
    client = get_mongo_client()
    t_start = time.perf_counter()

    try:
        # Step 1: Server ping
        await client.admin.command("ping")
        ping_ms = round((time.perf_counter() - t_start) * 1000, 2)

        # Step 2: Replica-set inspection
        hello_doc = await client.admin.command("hello")
        is_repl_set = "setName" in hello_doc
        repl_set_name = hello_doc.get("setName")

        if not is_repl_set:
            logger.warning(
                "MongoDB is running as a STANDALONE instance. Multi-document billing "
                "transactions require a replica set. To enable, start mongod with --replSet rs0 "
                "and execute: mongosh --eval 'rs.initiate()'."
            )
        else:
            logger.info(f"MongoDB replica set active: '{repl_set_name}'")

        build_info = await client.admin.command("buildInfo")
        version = build_info.get("version", "unknown")

        emit("database", "INFO", __name__, "mongo.connected",
             version=version, replica=is_repl_set, duration_ms=ping_ms)

        return {
            "status": "connected",
            "ping_ms": ping_ms,
            "version": version,
            "replica_set": repl_set_name,
            "is_replica_set": is_repl_set,
            "transaction_ready": bool(is_repl_set and hello_doc.get("isWritablePrimary")),
        }

    except Exception as exc:
        _print_connection_failure_banner(settings.MONGODB_URL, exc)
        raise DatabaseConnectionError("Failed to connect to MongoDB") from None


# =============================================================================
# MongoDB Index Initialization
# =============================================================================

async def init_db_indexes(db: AsyncDatabase | None = None) -> dict[str, list[str]]:
    """
    Creates and verifies all required MongoDB indexes across collections.
    Idempotent: safe to execute on every application startup.
    """
    from pymongo import ASCENDING, DESCENDING, IndexModel, TEXT

    database = db if db is not None else get_database()
    created_indexes: dict[str, list[str]] = {}

    # 1. users
    users_indexes = [
        IndexModel([("username_lower", ASCENDING)], unique=True, name="idx_users_username_lower_unique"),
    ]
    created_indexes["users"] = await database["users"].create_indexes(users_indexes)

    created_indexes["auth_sessions"] = await database["auth_sessions"].create_indexes([
        IndexModel([("expires_at", ASCENDING)], expireAfterSeconds=0, name="idx_auth_sessions_expiry"),
    ])

    # 2. password_reset_tokens
    tokens_indexes = [
        IndexModel([("token_hash", ASCENDING)], unique=True, name="idx_reset_tokens_hash_unique"),
        IndexModel([("expires_at", ASCENDING)], expireAfterSeconds=0, name="idx_reset_tokens_ttl"),
    ]
    created_indexes["password_reset_tokens"] = await database["password_reset_tokens"].create_indexes(tokens_indexes)

    # 3. customers
    customers_indexes = [
        IndexModel([("phone", ASCENDING)], name="idx_customers_phone"),
        IndexModel([("gstin", ASCENDING)], sparse=True, name="idx_customers_gstin"),
        IndexModel([("name", TEXT), ("phone", TEXT)], name="idx_customers_text_search"),
    ]
    created_indexes["customers"] = await database["customers"].create_indexes(customers_indexes)

    # 4. products
    products_indexes = [
        IndexModel(
            [("code", ASCENDING)], name="uq_products_code", unique=True,
            partialFilterExpression={"code": {"$type": "string"}},
        ),
        IndexModel([("name", ASCENDING)], name="idx_products_name"),
        IndexModel([("hsn", ASCENDING)], name="idx_products_hsn"),
        IndexModel([("stock", ASCENDING)], name="idx_products_stock"),
    ]
    created_indexes["products"] = await database["products"].create_indexes(products_indexes)

    # 5. invoices
    invoices_indexes = [
        IndexModel([("invoice_no", ASCENDING)], unique=True, name="idx_invoices_no_unique"),
        IndexModel([("checkout_attempt_id", ASCENDING)], unique=True,
                   partialFilterExpression={"checkout_attempt_id": {"$type": "string"}},
                   name="idx_invoice_checkout_attempt"),
        IndexModel([("invoice_date", DESCENDING)], name="idx_invoices_date_desc"),
        IndexModel([("customer_id", ASCENDING)], name="idx_invoices_customer_id"),
        IndexModel([("status", ASCENDING)], name="idx_invoices_status"),
        IndexModel([("items.product_id", ASCENDING)], name="idx_invoices_items_product_id"),
    ]
    created_indexes["invoices"] = await database["invoices"].create_indexes(invoices_indexes)

    checkout_indexes = [
        IndexModel([("status", ASCENDING), ("updated_at", ASCENDING)], name="idx_checkout_health"),
        IndexModel([("actor", ASCENDING), ("status", ASCENDING), ("updated_at", DESCENDING)], name="idx_checkout_recovery"),
    ]
    created_indexes["billing_checkout_attempts"] = await database["billing_checkout_attempts"].create_indexes(checkout_indexes)

    # 6. inventory_logs
    inv_logs_indexes = [
        IndexModel([("product_id", ASCENDING), ("created_at", DESCENDING)], name="idx_inv_logs_product_date"),
        IndexModel([("invoice_id", ASCENDING)], name="idx_inv_logs_invoice_id"),
    ]
    created_indexes["inventory_logs"] = await database["inventory_logs"].create_indexes(inv_logs_indexes)

    # 7. invoice_templates (Partial Unique: exactly 1 default per template_type)
    templates_indexes = [
        IndexModel(
            [("template_type", ASCENDING)],
            unique=True,
            partialFilterExpression={"is_default": True},
            name="idx_templates_default_unique",
        ),
    ]
    created_indexes["invoice_templates"] = await database["invoice_templates"].create_indexes(templates_indexes)

    # 8. system_diagnostics_logs
    diag_indexes = [
        IndexModel([("timestamp", DESCENDING)], expireAfterSeconds=2592000, name="idx_diagnostics_ttl"),
        IndexModel([("category", ASCENDING), ("severity", ASCENDING)], name="idx_diagnostics_cat_sev"),
    ]
    created_indexes["system_diagnostics_logs"] = await database["system_diagnostics_logs"].create_indexes(diag_indexes)

    logger.info("MongoDB domain collection indexes verified/initialized successfully.")
    return created_indexes


# =============================================================================
# FastAPI Dependency (MongoDB)
# =============================================================================

async def get_db() -> AsyncGenerator[AsyncDatabase, None]:
    """
    FastAPI dependency that injects the active MongoDB AsyncDatabase instance.
    """
    yield get_database()
