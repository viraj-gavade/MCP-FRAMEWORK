"""Server-local authorization and audit helpers for production MCP tools."""

from __future__ import annotations

import json
import os
import secrets
import sys
import uuid
from pathlib import Path
from typing import Any, Callable, Mapping, TypeVar

from mcp.server.fastmcp.exceptions import ToolError

from security.mcp_authorization import AuthorizationError, VerifiedAuthorizationContext
from security.mcp_trust_store import load_trust_store


TRUST_STORE_ENV = "MCP_AUTHORIZATION_TRUST_STORE_PATH"
EXPECTED_RUN_ID_ENV = "MCP_EXPECTED_RUN_ID"
EXPECTED_CORRELATION_ID_ENV = "MCP_EXPECTED_CORRELATION_ID"
DEFAULT_TRUST_STORE_PATH = Path(__file__).resolve().parent / "trust_store.json"
_T = TypeVar("_T")


def _audit(event: str, *, receipt_id: str, server_id: str, tool_name: str,
           run_id: str | None = None, correlation_id: str | None = None,
           verified_subject: str | None = None,
           context_verification_status: str = "unknown",
           authorization_decision: str = "not_evaluated",
           denial_reason: str | None = None,
           execution_state: str = "not_started") -> None:
    """Write a bounded audit record to stderr, never MCP stdout."""
    record = {
        "schema_version": 1,
        "event": event,
        "receipt_id": receipt_id,
        "run_id": run_id,
        "correlation_id": correlation_id,
        "server_id": server_id,
        "tool_name": tool_name,
        "verified_subject": verified_subject,
        "context_verification_status": context_verification_status,
        "authorization_decision": authorization_decision,
        "denial_reason": denial_reason,
        "execution_state": execution_state,
    }
    try:
        print(json.dumps(record, sort_keys=True, separators=(",", ":")), file=sys.stderr, flush=True)
    except Exception:
        # Auditing must never turn into an information-bearing tool failure.
        pass


def _safe_reason(exc: Exception) -> str:
    code = getattr(exc, "code", None)
    return getattr(code, "value", "authorization_failed")


def authorize_tool_call(
    *,
    context: str | bytes | None,
    server_id: str,
    tool_name: str,
    expected_audience: str,
    allowed_tool_args: frozenset[str],
    tool_args: Mapping[str, Any],
) -> tuple[VerifiedAuthorizationContext, str]:
    """Verify one request using only server-owned policy and deployment config."""
    receipt_id = uuid.uuid4().hex
    _audit("mcp_server_received", receipt_id=receipt_id, server_id=server_id,
           tool_name=tool_name)
    if not isinstance(tool_args, Mapping) or frozenset(tool_args) != allowed_tool_args:
        _audit("mcp_server_authorization_decision", receipt_id=receipt_id,
               server_id=server_id, tool_name=tool_name,
               context_verification_status="not_attempted",
               authorization_decision="denied", denial_reason="invalid_tool_arguments")
        _audit("mcp_tool_execution", receipt_id=receipt_id, server_id=server_id,
               tool_name=tool_name, authorization_decision="denied",
               denial_reason="invalid_tool_arguments", execution_state="not_entered")
        raise ToolError("authorization_denied")
    if context is None:
        _audit("mcp_server_authorization_decision", receipt_id=receipt_id,
               server_id=server_id, tool_name=tool_name,
               context_verification_status="missing", authorization_decision="denied",
               denial_reason="missing_context")
        _audit("mcp_tool_execution", receipt_id=receipt_id, server_id=server_id,
               tool_name=tool_name, authorization_decision="denied",
               denial_reason="missing_context", execution_state="not_entered")
        raise ToolError("authorization_denied")

    configured_store = os.getenv(TRUST_STORE_ENV)
    trust_store_path = Path(configured_store) if configured_store else DEFAULT_TRUST_STORE_PATH
    try:
        verifier = load_trust_store(trust_store_path)
        verified = verifier.verify_context(
            context,
            expected_audience=expected_audience,
            expected_run_id=os.getenv(EXPECTED_RUN_ID_ENV) or None,
            expected_correlation_id=os.getenv(EXPECTED_CORRELATION_ID_ENV) or None,
        )
    except (AuthorizationError, OSError, ValueError, TypeError):
        _audit("mcp_server_authorization_decision", receipt_id=receipt_id,
               server_id=server_id, tool_name=tool_name,
               context_verification_status="failed", authorization_decision="denied",
               denial_reason="invalid_context")
        _audit("mcp_tool_execution", receipt_id=receipt_id, server_id=server_id,
               tool_name=tool_name, authorization_decision="denied",
               denial_reason="invalid_context", execution_state="not_entered")
        raise ToolError("authorization_denied") from None

    _audit("mcp_server_authorization_decision", receipt_id=receipt_id,
           server_id=server_id, tool_name=tool_name, run_id=verified.run_id,
           correlation_id=verified.correlation_id, verified_subject=verified.subject,
           context_verification_status="verified", authorization_decision="allowed")
    return verified, receipt_id


def audit_execution(*, receipt_id: str, server_id: str, tool_name: str,
                    verified: VerifiedAuthorizationContext, success: bool) -> None:
    _audit("mcp_tool_execution", receipt_id=receipt_id, server_id=server_id,
           tool_name=tool_name, run_id=verified.run_id,
           correlation_id=verified.correlation_id, verified_subject=verified.subject,
           context_verification_status="verified", authorization_decision="allowed",
           execution_state="completed" if success else "failed")


def protected_call(*, context: str | bytes | None, server_id: str, tool_name: str,
                   expected_audience: str, tool_args: Mapping[str, Any],
                   allowed_tool_args: frozenset[str],
                   protected: Callable[[], _T]) -> _T:
    verified, receipt_id = authorize_tool_call(
        context=context, server_id=server_id, tool_name=tool_name,
        expected_audience=expected_audience,
        allowed_tool_args=allowed_tool_args, tool_args=tool_args,
    )
    try:
        result = protected()
    except Exception:
        audit_execution(receipt_id=receipt_id, server_id=server_id,
                        tool_name=tool_name, verified=verified, success=False)
        raise ToolError("tool_execution_error") from None
    audit_execution(receipt_id=receipt_id, server_id=server_id,
                    tool_name=tool_name, verified=verified, success=True)
    return result


__all__ = ["authorize_tool_call", "protected_call", "audit_execution"]
