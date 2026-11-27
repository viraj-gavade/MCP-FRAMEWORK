"""Immutable application-owned registry for production MCP servers."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Mapping


@dataclass(frozen=True, slots=True)
class ProductionMCPServer:
    """Fixed routing and authorization metadata for one production tool."""

    tool_name: str
    script_path: Path
    audience: str


_SERVER_DIRECTORY = Path(__file__).resolve().parent

_FILE_READ_SERVER = ProductionMCPServer(
    tool_name="read_file",
    script_path=_SERVER_DIRECTORY / "file_read_server.py",
    audience="file-read-server",
)
_WEB_SEARCH_SERVER = ProductionMCPServer(
    tool_name="web_search",
    script_path=_SERVER_DIRECTORY / "web_search_server.py",
    audience="web-search-server",
)

PRODUCTION_MCP_SERVERS: Mapping[str, ProductionMCPServer] = MappingProxyType(
    {
        _FILE_READ_SERVER.tool_name: _FILE_READ_SERVER,
        _WEB_SEARCH_SERVER.tool_name: _WEB_SEARCH_SERVER,
    }
)
PRODUCTION_MCP_AUDIENCES = frozenset(
    server.audience for server in PRODUCTION_MCP_SERVERS.values()
)


def get_production_server(tool_name: str) -> ProductionMCPServer:
    """Resolve a production tool through the fixed registry, failing closed."""

    try:
        return PRODUCTION_MCP_SERVERS[tool_name]
    except (KeyError, TypeError):
        raise LookupError("Unknown production MCP tool") from None


__all__ = [
    "PRODUCTION_MCP_AUDIENCES",
    "PRODUCTION_MCP_SERVERS",
    "ProductionMCPServer",
    "get_production_server",
]
