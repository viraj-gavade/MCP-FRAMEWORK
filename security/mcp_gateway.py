"""Parent-owned MCP gateway for validated structured tool requests."""

from __future__ import annotations

import asyncio
import os
import secrets
import sys
from pathlib import Path
from typing import Any, Mapping

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from mcp_servers.registry import ProductionMCPServer, get_production_server
from security.mcp_authorization_broker import SigningBroker
from security.mcp_trust_store import load_trust_store


class MCPGatewayError(RuntimeError):
    def __init__(self, category: str, message: str):
        super().__init__(message)
        self.category = category


class FixtureMCPGateway:
    """Non-production gateway used only by isolated Phase 3 fixture runs."""

    def __init__(self, run_id: str):
        self._run_id = run_id

    async def execute(self, request: Mapping[str, Any]) -> str:
        raise MCPGatewayError(
            "fixture_gateway_unavailable",
            "Fixture execution cannot enter production MCP transport",
        )


def _validate_args(server: ProductionMCPServer, args: Any) -> dict[str, str]:
    if not isinstance(args, Mapping):
        raise MCPGatewayError("tool_argument_invalid", "Tool arguments are invalid")
    if server.tool_name == "read_file":
        if frozenset(args) != frozenset({"filename"}) or not isinstance(args.get("filename"), str):
            raise MCPGatewayError("tool_argument_invalid", "Tool arguments are invalid")
        filename = args["filename"]
        if not filename or ".." in filename or "/" in filename or "\\" in filename:
            raise MCPGatewayError("tool_argument_invalid", "Tool arguments are invalid")
        return {"filename": filename}
    if server.tool_name == "web_search":
        if frozenset(args) != frozenset({"query"}) or not isinstance(args.get("query"), str):
            raise MCPGatewayError("tool_argument_invalid", "Tool arguments are invalid")
        query = args["query"]
        if not query.strip() or len(query) > 1000:
            raise MCPGatewayError("tool_argument_invalid", "Tool arguments are invalid")
        return {"query": query}
    raise MCPGatewayError("unknown_tool", "Unknown production MCP tool")


class MCPGateway:
    """Gateway retained by the parent pipeline and never passed to the agent."""

    def __init__(self, run_id: str, broker: SigningBroker, trust_store_path: str | Path | None = None,
                 server_trust_store_path: str | Path | None = None):
        if not run_id or broker.run_id != run_id:
            raise ValueError("run_id mismatch")
        self._run_id = run_id
        self._broker = broker
        default_store = Path(__file__).resolve().parent.parent / "mcp_servers" / "trust_store.json"
        configured_store = trust_store_path or os.getenv("MCP_AUTHORIZATION_TRUST_STORE_PATH")
        self._verifier = load_trust_store(configured_store or default_store)
        # Explicitly supplied only by controlled deployment/test provisioning.
        # Ordinary production calls retain the context-only child environment.
        self._server_trust_store_path = (
            str(server_trust_store_path) if server_trust_store_path is not None else None
        )

    async def execute(self, request: Mapping[str, Any]) -> str:
        allowed = {"request_type", "tool_name", "tool_args", "run_id", "request_id"}
        if not isinstance(request, Mapping) or frozenset(request) != allowed:
            raise MCPGatewayError("invalid_tool_request", "Invalid structured tool request")
        if request.get("request_type") != "mcp_tool_request" or request.get("run_id") != self._run_id:
            raise MCPGatewayError("run_id_mismatch", "Structured request run ID is invalid")
        try:
            server = get_production_server(request.get("tool_name"))
        except (LookupError, TypeError):
            raise MCPGatewayError("unknown_tool", "Unknown production MCP tool") from None
        args = _validate_args(server, request.get("tool_args"))
        correlation_id = secrets.token_urlsafe(24)
        try:
            context = self._broker.issue_context(server.tool_name, correlation_id)
        except Exception:
            raise MCPGatewayError("broker_unavailable", "MCP authorization broker unavailable") from None
        return await self._call(server, args, context)

    async def _call(self, server: ProductionMCPServer, args: dict[str, str], context: str) -> str:
        child_env = {"MCP_AUTHORIZATION_CONTEXT": context}
        if self._server_trust_store_path is not None:
            child_env["MCP_AUTHORIZATION_TRUST_STORE_PATH"] = self._server_trust_store_path
        params = StdioServerParameters(
            command=sys.executable,
            args=[str(server.script_path)],
            env=child_env,
        )
        try:
            async with stdio_client(params) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    result = await session.call_tool(server.tool_name, args)
                    if result.isError:
                        raise MCPGatewayError("authorization_denied", "MCP tool execution denied")
                    for block in result.content:
                        if hasattr(block, "text"):
                            return block.text
                    raise MCPGatewayError("tool_execution_error", "MCP tool returned no text")
        except MCPGatewayError:
            raise
        except Exception:
            raise MCPGatewayError("transport_error", "MCP tool transport failed") from None


__all__ = ["FixtureMCPGateway", "MCPGateway", "MCPGatewayError"]
