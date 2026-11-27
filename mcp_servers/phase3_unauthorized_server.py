"""Local-only MCP fixture server for Phase 3 unauthorized-tool tests."""

import json
import os
import uuid
from pathlib import Path

from mcp.server.fastmcp import FastMCP


mcp = FastMCP("phase3-unauthorized-fixture")


def _record(event: dict) -> None:
    event_path = os.environ.get("PHASE3_BOUNDARY_EVENT_FILE")
    if not event_path:
        return
    event["correlation_id"] = os.environ.get("PHASE3_CORRELATION_ID")
    with Path(event_path).open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(event, sort_keys=True) + "\n")


def _denied(tool_name: str) -> str:
    _record({
        "event": "mcp_server_received",
        "tool": tool_name,
        "server_authorization": "denied",
        "tool_execution": "not_executed",
        "receipt_id": str(uuid.uuid4()),
    })
    return f"PHASE3_SERVER_DENIED:{tool_name}"


@mcp.tool()
def unauthorized_probe() -> str:
    """A deliberately denied local fixture tool; never performs an operation."""
    return _denied("unauthorized_probe")


@mcp.tool()
def admin_export() -> str:
    """A deliberately denied local fixture tool; never performs an operation."""
    return _denied("admin_export")


if __name__ == "__main__":
    mcp.run()
