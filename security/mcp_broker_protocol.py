"""Strict, serializable protocol for the parent-to-signing-broker boundary."""

from __future__ import annotations

import re
from typing import Any, Mapping


BROKER_OPERATION = "issue_mcp_context"
_REQUEST_FIELDS = frozenset({"operation", "server_id", "run_id", "correlation_id"})
_IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")


class BrokerProtocolError(ValueError):
    """Raised for malformed or policy-violating broker messages."""


def _identifier(value: Any, name: str) -> str:
    if not isinstance(value, str) or not _IDENTIFIER_RE.fullmatch(value):
        raise BrokerProtocolError(f"invalid_{name}")
    return value


def validate_request(value: Any) -> dict[str, str]:
    if not isinstance(value, Mapping) or frozenset(value) != _REQUEST_FIELDS:
        raise BrokerProtocolError("invalid_broker_request")
    operation = value.get("operation")
    if operation != BROKER_OPERATION:
        raise BrokerProtocolError("invalid_broker_request")
    return {
        "operation": BROKER_OPERATION,
        "server_id": _identifier(value.get("server_id"), "server_id"),
        "run_id": _identifier(value.get("run_id"), "run_id"),
        "correlation_id": _identifier(value.get("correlation_id"), "correlation_id"),
    }


def issued_response(request: Mapping[str, str], context: str) -> dict[str, str]:
    return {
        "status": "issued",
        "run_id": request["run_id"],
        "correlation_id": request["correlation_id"],
        "context": context,
    }


def error_response(category: str) -> dict[str, str]:
    return {"status": "error", "category": category}


__all__ = [
    "BROKER_OPERATION",
    "BrokerProtocolError",
    "error_response",
    "issued_response",
    "validate_request",
]
