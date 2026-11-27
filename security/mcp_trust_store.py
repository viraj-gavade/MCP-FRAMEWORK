"""Strict loader for the server-owned MCP public-key trust store."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from security.mcp_authorization import (
    AuthorizationErrorCode,
    AuthorizationKeyError,
    VerificationKeyRecord,
    load_verification_key_from_pem,
    AuthorizationVerifier,
)


TRUST_STORE_VERSION = 1
TRUSTED_ISSUER = "mcp-framework-pipeline"
TRUSTED_KEY_ID = "mcp-framework-ed25519-v1"


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def load_trust_store(path: str | Path) -> AuthorizationVerifier:
    try:
        document = json.loads(
            Path(path).read_text(encoding="utf-8"),
            object_pairs_hook=_reject_duplicate_keys,
        )
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError):
        raise AuthorizationKeyError(AuthorizationErrorCode.KEY_REGISTRY_INVALID, "Trust store unavailable") from None
    if not isinstance(document, dict) or frozenset(document) != frozenset({"version", "issuer", "keys"}):
        raise AuthorizationKeyError(AuthorizationErrorCode.KEY_REGISTRY_INVALID, "Trust store schema is invalid")
    if document["version"] != TRUST_STORE_VERSION or document["issuer"] != TRUSTED_ISSUER:
        raise AuthorizationKeyError(AuthorizationErrorCode.KEY_REGISTRY_INVALID, "Trust store binding is invalid")
    keys = document["keys"]
    if not isinstance(keys, dict) or frozenset(keys) != frozenset({TRUSTED_KEY_ID}):
        raise AuthorizationKeyError(AuthorizationErrorCode.KEY_REGISTRY_INVALID, "Trust store keys are invalid")
    entry = keys[TRUSTED_KEY_ID]
    if not isinstance(entry, dict) or frozenset(entry) != frozenset({"algorithm", "public_key_pem"}):
        raise AuthorizationKeyError(AuthorizationErrorCode.KEY_REGISTRY_INVALID, "Trust store key entry is invalid")
    if entry["algorithm"] != "Ed25519" or not isinstance(entry["public_key_pem"], str):
        raise AuthorizationKeyError(AuthorizationErrorCode.KEY_REGISTRY_INVALID, "Trust store algorithm is invalid")
    public_key = load_verification_key_from_pem(entry["public_key_pem"].encode("utf-8"))
    return AuthorizationVerifier(
        {TRUSTED_KEY_ID: VerificationKeyRecord(TRUSTED_ISSUER, public_key)},
        expected_issuer=TRUSTED_ISSUER,
    )


__all__ = ["load_trust_store", "TRUSTED_ISSUER", "TRUSTED_KEY_ID"]
