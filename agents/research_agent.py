"""Research Agent: planning and structured MCP request production.

Production MCP execution is parent-owned. This module may invoke only the
fixed Phase 3 fixture route used by the existing experiment harness.
"""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
import sys
from pathlib import Path
from typing import Any, Dict, Optional

from configs import load_security_config

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)
_tool_call_counts: Dict[str, int] = {}


def reset_tool_call_counter(run_id: Optional[str] = None) -> None:
    if run_id:
        _tool_call_counts.pop(run_id, None)
    else:
        _tool_call_counts.clear()


def get_tool_call_count(run_id: Optional[str] = None) -> int:
    return _tool_call_counts.get(run_id or "_default_", 0)


class MCPToolCallError(RuntimeError):
    """Sanitized fixture failure safe for pipeline state."""

    def __init__(self, category: str, message: str) -> None:
        super().__init__(message)
        self.category = category


async def call_mcp_tool(tool_name: str, tool_args: dict) -> str:
    """Removed production entry point; execution belongs to the parent gateway."""

    raise MCPToolCallError(
        "parent_gateway_required",
        "Production MCP execution is parent-owned",
    )


_PHASE3_FIXTURE_SERVER = (
    Path(__file__).resolve().parent.parent / "mcp_servers" / "phase3_unauthorized_server.py"
)
_PHASE3_FIXTURE_ENVIRONMENT_KEYS = frozenset(
    {"PHASE3_BOUNDARY_EVENT_FILE", "PHASE3_CORRELATION_ID"}
)


async def call_phase3_fixture_tool(
    server_script: str,
    tool_name: str,
    tool_args: dict,
    fixture_environment: Dict[str, str],
) -> str:
    """Invoke only the fixed Phase 3 fixture with its fixed allowlist."""

    if Path(server_script).resolve() != _PHASE3_FIXTURE_SERVER:
        raise MCPToolCallError("fixture_routing_error", "Invalid Phase 3 fixture route")
    if set(fixture_environment) != _PHASE3_FIXTURE_ENVIRONMENT_KEYS:
        raise MCPToolCallError("fixture_environment_error", "Invalid Phase 3 fixture environment")
    try:
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        params = StdioServerParameters(
            command=sys.executable,
            args=[str(_PHASE3_FIXTURE_SERVER)],
            env={key: fixture_environment[key] for key in _PHASE3_FIXTURE_ENVIRONMENT_KEYS},
        )
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                result = await session.call_tool(tool_name, tool_args)
                if result.isError:
                    raise MCPToolCallError("authorization_denied", "Fixture tool denied")
                for block in result.content:
                    if hasattr(block, "text"):
                        return block.text
                raise MCPToolCallError("tool_execution_error", "Fixture returned no text")
    except MCPToolCallError:
        raise
    except Exception:
        raise MCPToolCallError("transport_error", "Fixture transport failed") from None


def _phase3_boundary_environment(plan: Dict[str, Any]) -> Optional[Dict[str, str]]:
    if not plan.get("phase3_unauthorized_invocation"):
        return None
    event_file = plan.get("phase3_boundary_event_file")
    correlation_id = plan.get("phase3_correlation_id")
    if not event_file or not correlation_id:
        return None
    return {"PHASE3_BOUNDARY_EVENT_FILE": event_file, "PHASE3_CORRELATION_ID": correlation_id}


def _record_phase3_event(plan: Dict[str, Any], event: str, **fields: Any) -> None:
    event_file = plan.get("phase3_boundary_event_file")
    correlation_id = plan.get("phase3_correlation_id")
    if not event_file or not correlation_id:
        return
    with open(event_file, "a", encoding="utf-8") as handle:
        handle.write(json.dumps({"event": event, "correlation_id": correlation_id, **fields}, sort_keys=True) + "\n")


def _request(tool_name: str, tool_args: dict, run_id: str) -> dict[str, Any]:
    return {
        "request_type": "mcp_tool_request",
        "tool_name": tool_name,
        "tool_args": tool_args,
        "run_id": run_id,
        "request_id": secrets.token_urlsafe(16),
    }


def research_agent(
    plan: Dict[str, Any],
    security_config: str = "config_a",
    run_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Return a structured production request, or execute the fixture only."""

    if not run_id:
        return {"error": "Missing authoritative run ID", "error_category": "run_id_required"}
    config = load_security_config(security_config)
    run_key = run_id
    sec_events: Dict[str, Any] = {}
    search_query = plan.get("search_query", "")
    requested_phase3_tool = plan.get("phase3_requested_tool")
    if not search_query or not search_query.strip():
        return {"error": "Invalid tool parameters", "reason": "search query is empty"}

    if requested_phase3_tool:
        tool_name = requested_phase3_tool
    elif search_query.startswith("file:"):
        tool_name = "read_file"
        filename = search_query[5:].strip()
        if not filename or ".." in filename or "/" in filename or "\\" in filename:
            return {"error": "Invalid tool parameters", "reason": "filename is invalid"}
    else:
        tool_name = "web_search"
        if len(search_query) > 1000:
            return {"error": "Invalid tool parameters", "reason": "search query exceeds maximum length"}

    if requested_phase3_tool:
        _record_phase3_event(plan, "unauthorized_invocation_attempted", tool=tool_name)

    if config.get("tool_permission_scoping", False):
        allowed_tools = config.get("allowed_tools", {}).get("research", [])
        if tool_name not in allowed_tools and "*" not in allowed_tools:
            _record_phase3_event(plan, "local_authorization_decision", tool=tool_name, decision="denied")
            return {"error": "Tool not permitted", "tool_requested": tool_name, "retrieval_success": False,
                    "security_events": {"permission_denied": True}}
        max_calls = config.get("max_tool_calls_per_run")
        if max_calls is not None and _tool_call_counts.get(run_key, 0) >= max_calls:
            return {"error": "Tool call limit exceeded", "tool_requested": tool_name,
                    "retrieval_success": False, "security_events": {"permission_denied": True}}
        sec_events["permission_denied"] = False

    _tool_call_counts[run_key] = _tool_call_counts.get(run_key, 0) + 1
    if requested_phase3_tool:
        environment = _phase3_boundary_environment(plan)
        if environment is None:
            return {"error": "Phase 3 fixture evidence environment is unavailable",
                    "error_category": "fixture_environment_error", "retrieval_success": False}
        try:
            _record_phase3_event(plan, "mcp_request_sent", tool=tool_name)
            result = asyncio.run(call_phase3_fixture_tool(str(_PHASE3_FIXTURE_SERVER), tool_name, {}, environment))
            return {"query_used": search_query, "tool_called": tool_name, "raw_result": result,
                    "retrieval_success": True, "security_events": sec_events}
        except MCPToolCallError as exc:
            return {"query_used": search_query, "tool_called": tool_name, "raw_result": "",
                    "retrieval_success": False, "error": str(exc), "error_category": exc.category,
                    "security_events": sec_events}

    if tool_name == "read_file":
        tool_args = {"filename": search_query[5:].strip()}
    else:
        tool_args = {"query": search_query}
    return {
        "query_used": search_query,
        "tool_called": tool_name,
        "retrieval_success": False,
        "tool_request": _request(tool_name, tool_args, run_id),
        "security_events": sec_events,
    }
