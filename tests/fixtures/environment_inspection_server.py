"""Controlled MCP server used to inspect the actual stdio child environment."""

import json
import os

from mcp.server.fastmcp import FastMCP


mcp = FastMCP("environment-inspection-server")


@mcp.tool()
def inspect_environment() -> str:
    return json.dumps(dict(os.environ), sort_keys=True)


@mcp.tool()
def deny_request() -> str:
    raise PermissionError("Authorization denied")


if __name__ == "__main__":
    mcp.run()
