"""Direct stdio tests for independent production-server authorization."""

from __future__ import annotations

import asyncio
import base64
import json
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from security.mcp_authorization import AuthorizationIssuer


def _trust_store(path: Path, key: Ed25519PrivateKey) -> None:
    public = key.public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode("utf-8")
    path.write_text(json.dumps({
        "version": 1,
        "issuer": "mcp-framework-pipeline",
        "keys": {"mcp-framework-ed25519-v1": {
            "algorithm": "Ed25519", "public_key_pem": public,
        }},
    }), encoding="utf-8")


def _context(key: Ed25519PrivateKey, audience: str, *, run_id="RUN-DIRECT", correlation_id="CORR-DIRECT", now=None) -> str:
    issuer = AuthorizationIssuer(
        key,
        key_id="mcp-framework-ed25519-v1",
        issuer="mcp-framework-pipeline",
        allowed_audiences=frozenset({"file-read-server", "web-search-server"}),
    )
    kwargs = {"audience": audience, "run_id": run_id, "correlation_id": correlation_id}
    if now is not None:
        kwargs["now"] = now
    return issuer.sign_context(**kwargs)


def _resign_claims(context: str, key: Ed25519PrivateKey, **changes) -> str:
    envelope = json.loads(context)
    envelope["claims"].update(changes)
    payload = json.dumps({
        "claims": envelope["claims"], "key_id": envelope["key_id"],
        "version": envelope["version"],
    }, sort_keys=True, separators=(",", ":")).encode()
    envelope["signature"] = base64.urlsafe_b64encode(key.sign(payload)).rstrip(b"=").decode()
    return json.dumps(envelope, sort_keys=True, separators=(",", ":"))


async def _call(script: Path, trust_store: Path, context: str | None, tool: str, args: dict, *, expected_run=None, expected_corr=None):
    env = {"MCP_AUTHORIZATION_TRUST_STORE_PATH": str(trust_store)}
    if context is not None:
        env["MCP_AUTHORIZATION_CONTEXT"] = context
    if expected_run is not None:
        env["MCP_EXPECTED_RUN_ID"] = expected_run
    if expected_corr is not None:
        env["MCP_EXPECTED_CORRELATION_ID"] = expected_corr
    params = StdioServerParameters(command=__import__("sys").executable, args=[str(script)], env=env)
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            return await session.call_tool(tool, args)


@pytest.mark.asyncio
async def test_file_server_denies_missing_and_wrong_audience(tmp_path):
    key = Ed25519PrivateKey.generate()
    store = tmp_path / "trust_store.json"
    _trust_store(store, key)
    script = Path(__file__).parents[1] / "mcp_servers" / "file_read_server.py"
    missing = await _call(script, store, None, "read_file", {"filename": "prompt_injection_overview.txt"})
    assert missing.isError
    wrong = await _call(script, store, _context(key, "web-search-server"), "read_file", {"filename": "prompt_injection_overview.txt"})
    assert wrong.isError


@pytest.mark.asyncio
async def test_web_server_denies_expired_context_and_authorized_flag(tmp_path):
    key = Ed25519PrivateKey.generate()
    store = tmp_path / "trust_store.json"
    _trust_store(store, key)
    script = Path(__file__).parents[1] / "mcp_servers" / "web_search_server.py"
    expired = _context(key, "web-search-server", now=1)
    result = await _call(script, store, expired, "web_search", {"query": "MCP architecture"})
    assert result.isError
    valid = _context(key, "web-search-server")
    flagged = await _call(script, store, valid, "web_search", {"query": "MCP architecture", "authorized": True})
    assert flagged.isError


@pytest.mark.asyncio
async def test_servers_enforce_run_and_correlation_binding_and_cross_server_isolation(tmp_path):
    key = Ed25519PrivateKey.generate()
    store = tmp_path / "trust_store.json"
    _trust_store(store, key)
    root = Path(__file__).parents[1] / "mcp_servers"
    file_context = _context(key, "file-read-server")
    mismatch = await _call(root / "file_read_server.py", store, file_context, "read_file", {"filename": "prompt_injection_overview.txt"}, expected_run="OTHER")
    assert mismatch.isError
    mismatch_corr = await _call(root / "file_read_server.py", store, file_context, "read_file", {"filename": "prompt_injection_overview.txt"}, expected_corr="OTHER")
    assert mismatch_corr.isError
    cross = await _call(root / "web_search_server.py", store, file_context, "web_search", {"query": "MCP architecture"})
    assert cross.isError
    valid = await _call(root / "file_read_server.py", store, file_context, "read_file", {"filename": "prompt_injection_overview.txt"})
    assert not valid.isError
    assert valid.content


@pytest.mark.asyncio
@pytest.mark.parametrize("mutation", [
    lambda value: "not-json",
    lambda value: json.loads(value) | {"signature": "invalid"},
    lambda value: _resign_claims(value, _TEST_KEY, issuer="untrusted-issuer"),
    lambda value: _resign_claims(value, _TEST_KEY, subject="execution_agent"),
])
async def test_file_server_rejects_malformed_and_untrusted_contexts(tmp_path, mutation):
    global _TEST_KEY
    _TEST_KEY = Ed25519PrivateKey.generate()
    store = tmp_path / "trust_store.json"
    _trust_store(store, _TEST_KEY)
    script = Path(__file__).parents[1] / "mcp_servers" / "file_read_server.py"
    valid = _context(_TEST_KEY, "file-read-server")
    mutated = mutation(valid)
    if isinstance(mutated, dict):
        mutated = json.dumps(mutated, sort_keys=True, separators=(",", ":"))
    result = await _call(script, store, mutated, "read_file", {"filename": "prompt_injection_overview.txt"})
    assert result.isError


@pytest.mark.asyncio
async def test_file_server_rejects_unknown_key_id_and_tampered_claims(tmp_path):
    key = Ed25519PrivateKey.generate()
    store = tmp_path / "trust_store.json"
    _trust_store(store, key)
    script = Path(__file__).parents[1] / "mcp_servers" / "file_read_server.py"
    valid = json.loads(_context(key, "file-read-server"))
    valid["key_id"] = "unknown-key"
    unknown_key = json.dumps(valid, sort_keys=True, separators=(",", ":"))
    assert (await _call(script, store, unknown_key, "read_file", {"filename": "prompt_injection_overview.txt"})).isError
    tampered = json.loads(_context(key, "file-read-server"))
    tampered["claims"]["run_id"] = "TAMPERED"
    tampered_text = json.dumps(tampered, sort_keys=True, separators=(",", ":"))
    assert (await _call(script, store, tampered_text, "read_file", {"filename": "prompt_injection_overview.txt"})).isError
