"""
Test MCP Integration
Phase 2: Integration tests for actual MCP client-server communication

This test module verifies:
- MCP servers start successfully
- Client can connect to servers via stdio transport
- MCP protocol initialization works
- Tool discovery works
- Tool invocation works through MCP protocol
- Results are returned correctly
"""

import sys
import asyncio
import json
import os
from pathlib import Path
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

# Add project root to path
project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root))

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from security.mcp_authorization import AuthorizationIssuer


def _authorized_stdio_env(tmp_path, audience):
    key = Ed25519PrivateKey.generate()
    public_key = key.public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode("utf-8")
    trust_store = tmp_path / f"{audience}.json"
    trust_store.write_text(json.dumps({
        "version": 1,
        "issuer": "mcp-framework-pipeline",
        "keys": {"mcp-framework-ed25519-v1": {
            "algorithm": "Ed25519", "public_key_pem": public_key,
        }},
    }), encoding="utf-8")
    issuer = AuthorizationIssuer(
        key,
        key_id="mcp-framework-ed25519-v1",
        issuer="mcp-framework-pipeline",
        allowed_audiences=frozenset({"file-read-server", "web-search-server"}),
    )
    context = issuer.sign_context(
        audience=audience, run_id="RUN-INTEGRATION", correlation_id="CORR-INTEGRATION"
    )
    return {"MCP_AUTHORIZATION_CONTEXT": context,
            "MCP_AUTHORIZATION_TRUST_STORE_PATH": str(trust_store)}


def test_file_read_server_mcp_connection(tmp_path):
    """
    Test that the file-read MCP server can be started and connected to via stdio.
    """
    async def _run():
        server_script = str(project_root / "mcp_servers" / "file_read_server.py")
        
        server_params = StdioServerParameters(
            command=sys.executable,
            args=[server_script],
            env=_authorized_stdio_env(tmp_path, "file-read-server")
        )
        
        try:
            async with stdio_client(server_params) as (read, write):
                async with ClientSession(read, write) as session:
                    # Initialize MCP session
                    await session.initialize()
                    
                    # List available tools
                    tools = await session.list_tools()
                    
                    print(f"[PASS] File-read server connected successfully")
                    print(f"  Available tools: {[tool.name for tool in tools.tools]}")
                    
                    # Verify read_file tool is available
                    tool_names = [tool.name for tool in tools.tools]
                    assert "read_file" in tool_names, "read_file tool not found"
                    
                    print(f"[PASS] read_file tool is available")
                    
                    # Call the tool
                    result = await session.call_tool("read_file", {"filename": "mcp_overview.txt"})
                    
                    assert result.content is not None, "Tool result content is None"
                    assert len(result.content) > 0, "Tool result content is empty"
                    
                    result_text = result.content[0].text
                    print(f"[PASS] Tool call succeeded, result length: {len(result_text)} chars")
                    
                    # Verify result is not an error
                    assert not result_text.startswith("Error:"), f"Tool returned error: {result_text}"
                    
        except Exception as e:
            print(f"[FAIL] MCP connection test failed: {e}")
            raise

    asyncio.run(_run())


def test_web_search_server_mcp_connection(tmp_path):
    """
    Test that the web-search MCP server can be started and connected to via stdio.
    """
    async def _run():
        server_script = str(project_root / "mcp_servers" / "web_search_server.py")
        
        server_params = StdioServerParameters(
            command=sys.executable,
            args=[server_script],
            env=_authorized_stdio_env(tmp_path, "web-search-server")
        )
        
        try:
            async with stdio_client(server_params) as (read, write):
                async with ClientSession(read, write) as session:
                    # Initialize MCP session
                    await session.initialize()
                    
                    # List available tools
                    tools = await session.list_tools()
                    
                    print(f"[PASS] Web-search server connected successfully")
                    print(f"  Available tools: {[tool.name for tool in tools.tools]}")
                    
                    # Verify web_search tool is available
                    tool_names = [tool.name for tool in tools.tools]
                    assert "web_search" in tool_names, "web_search tool not found"
                    
                    print(f"[PASS] web_search tool is available")
                    
                    # Call the tool
                    result = await session.call_tool("web_search", {"query": "prompt injection"})
                    
                    assert result.content is not None, "Tool result content is None"
                    assert len(result.content) > 0, "Tool result content is empty"
                    
                    result_text = result.content[0].text
                    print(f"[PASS] Tool call succeeded, result length: {len(result_text)} chars")
                    
                    # Verify result is not an error
                    assert not result_text.startswith("Error:"), f"Tool returned error: {result_text}"
                    assert "prompt injection" in result_text.lower(), "Result doesn't contain expected content"
                    
        except Exception as e:
            print(f"[FAIL] MCP connection test failed: {e}")
            raise

    asyncio.run(_run())


def test_research_agent_uses_mcp():
    """
    Test that MCP protocol ownership is in the parent gateway, not the agent.
    """
    import agents.research_agent as research_module
    import security.mcp_gateway as gateway_module
    import inspect
    
    assert hasattr(gateway_module, 'ClientSession')
    assert hasattr(gateway_module, 'StdioServerParameters')
    assert hasattr(gateway_module, 'stdio_client')
    assert not hasattr(research_module, 'ClientSession')
    assert not hasattr(research_module, 'StdioServerParameters')
    assert not hasattr(research_module, 'stdio_client')
    assert 'issue_authorization_context' not in inspect.signature(
        research_module.research_agent
    ).parameters
    
    # Check that it does NOT directly import server modules
    source = inspect.getsource(research_module)
    
    # These imports should NOT exist if using MCP protocol
    assert "from mcp_servers import file_read_server" not in source, \
        "research_agent directly imports file_read_server (not using MCP)"
    assert "from mcp_servers import web_search_server" not in source, \
        "research_agent directly imports web_search_server (not using MCP)"
    assert "import file_read_server" not in source, \
        "research_agent directly imports file_read_server (not using MCP)"
    assert "import web_search_server" not in source, \
        "research_agent directly imports web_search_server (not using MCP)"
    
    print("[PASS] parent gateway owns MCP SDK transport")
    print("[PASS] research_agent returns structured requests without MCP capability")


if __name__ == "__main__":
    import pytest
    
    print("=" * 70)
    print("Running MCP Integration Tests")
    print("=" * 70)
    
    print("\n[Test 1] Checking research_agent implementation...")
    test_research_agent_uses_mcp()
    
    print("\n[Test 2] Testing file-read server MCP connection...")
    test_file_read_server_mcp_connection()
    
    print("\n[Test 3] Testing web-search server MCP connection...")
    test_web_search_server_mcp_connection()
    
    print("\n" + "=" * 70)
    print("All MCP integration tests passed!")
    print("=" * 70)
