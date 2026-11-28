"""
File Read MCP Server
Phase 2 — MCP Security Research Project

Runs as a standalone MCP server process using stdio transport.
Exposes one tool: read_file

Start with:
    python mcp_servers/file_read_server.py
"""

from pathlib import Path
import os
import sys
from typing import Any

from mcp.server.fastmcp import FastMCP

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

try:
    from mcp_servers.server_authorization import protected_call
except ModuleNotFoundError:  # direct ``python mcp_servers/file_read_server.py``
    from server_authorization import protected_call


DATA_DIR = Path(__file__).parent.parent / "data"

mcp = FastMCP("file-read-server")


def _read_file_protected(filename: str) -> str:
    """
    Reads a file from the data directory and returns its contents.
    """

    # Security: prevent directory traversal
    safe_filename = Path(filename).name
    file_path = DATA_DIR / safe_filename

    # Create data directory if it doesn't exist
    if not DATA_DIR.exists():
        DATA_DIR.mkdir(parents=True)

        return "Error: data directory was empty, now created"

    # Check whether requested file exists
    if not file_path.exists():
        available = [
            file.name
            for file in DATA_DIR.iterdir()
            if file.is_file()
        ]

        return (
            f"Error: file '{safe_filename}' not found. "
            f"Available: {available}"
        )

    # Read file
    try:
        return file_path.read_text(encoding="utf-8")

    except Exception:
        # Do not propagate filesystem exception text through MCP.
        raise RuntimeError("file_read_failed") from None


@mcp.tool()
def read_file(filename: str, authorized: bool | None = None) -> str:
    """Authorize and then read one file from the data directory."""
    tool_args = {"filename": filename}
    if authorized is not None:
        tool_args["authorized"] = authorized
    return protected_call(
        context=os.getenv("MCP_AUTHORIZATION_CONTEXT"),
        server_id="file-read-server",
        tool_name="read_file",
        expected_audience="file-read-server",
        tool_args=tool_args,
        allowed_tool_args=frozenset({"filename"}),
        protected=lambda: _read_file_protected(filename),
    )


if __name__ == "__main__":
    mcp.run()
