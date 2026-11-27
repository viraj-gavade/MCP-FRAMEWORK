"""Compatibility constants for the parent-owned signing broker.

Production signing no longer occurs in this module. Private-key loading and
all signing operations are implemented by ``mcp_authorization_broker``.
"""

from __future__ import annotations

from typing import NoReturn


PRODUCTION_AUTHORIZATION_ISSUER = "mcp-framework-pipeline"
PRODUCTION_AUTHORIZATION_KEY_ID = "mcp-framework-ed25519-v1"
SIGNING_KEY_PATH_ENVIRONMENT_VARIABLE = "MCP_AUTHORIZATION_SIGNING_KEY_PATH"


def create_context_issuer(_run_id: str) -> NoReturn:
    """Fail closed for obsolete parent-side signing callers."""

    raise RuntimeError("parent-owned signing broker is required")


__all__ = [
    "PRODUCTION_AUTHORIZATION_ISSUER",
    "PRODUCTION_AUTHORIZATION_KEY_ID",
    "SIGNING_KEY_PATH_ENVIRONMENT_VARIABLE",
    "create_context_issuer",
]
