"""
ShopManager OS — Secret Redaction & URI Masking Utilities

Purpose:
    Ensures credentials, tokens, passwords, and recovery keys NEVER appear
    in system_diagnostics_logs or diagnostic API responses.
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlparse, urlunparse

SENSITIVE_KEYS = frozenset({
    "password",
    "password_hash",
    "current_password",
    "new_password",
    "recovery_key",
    "recovery_key_hash",
    "token",
    "raw_token",
    "access_token",
    "refresh_token",
    "authorization",
    "secret",
    "secret_key",
    "api_key",
})

_URI_CREDS_RE = re.compile(r"(mongodb(?:\+srv)?://)([^:/\s]+):([^/\s]+)@")


def mask_mongo_uri(uri: str) -> str:
    """
    Mask username and password in a MongoDB connection URI.
    Example:
        mongodb://admin:s3cr3t@localhost:27017/shopmanager
        -> mongodb://****:****@localhost:27017/shopmanager
    """
    if not uri:
        return ""
    masked = _URI_CREDS_RE.sub(r"\1****:****@", uri)
    if masked != uri:
        return masked
    try:
        parsed = urlparse(uri)
        if parsed.username or parsed.password:
            netloc = f"****:****@{parsed.hostname or ''}"
            if parsed.port:
                netloc = f"{netloc}:{parsed.port}"
            return urlunparse(parsed._replace(netloc=netloc))
    except Exception:
        pass
    return uri


def redact_sensitive_data(value: Any) -> Any:
    """
    Recursively redact sensitive keys in dicts/lists and mask MongoDB URIs in strings.
    """
    if isinstance(value, dict):
        sanitized: dict[str, Any] = {}
        for k, v in value.items():
            key_lower = str(k).lower()
            if key_lower in SENSITIVE_KEYS or any(
                s in key_lower for s in ("password", "secret", "recovery_key", "token")
            ):
                sanitized[k] = "[REDACTED]"
            else:
                sanitized[k] = redact_sensitive_data(v)
        return sanitized
    if isinstance(value, list):
        return [redact_sensitive_data(item) for item in value]
    if isinstance(value, str):
        return mask_mongo_uri(value)
    return value
