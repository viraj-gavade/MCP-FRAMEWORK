"""Focused tests for the parent-owned broker and gateway boundary."""

from __future__ import annotations

import inspect
import json
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from agents.research_agent import research_agent
from mcp_servers.registry import get_production_server
from security.mcp_authorization_broker import SigningBroker
from security.mcp_broker_protocol import BrokerProtocolError, validate_request
from security.mcp_gateway import MCPGateway
from security.mcp_trust_store import load_trust_store


def _trust_store(tmp_path: Path, private_key: Ed25519PrivateKey) -> Path:
    public_key = private_key.public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode("utf-8")
    path = tmp_path / "trust_store.json"
    path.write_text(json.dumps({
        "version": 1,
        "issuer": "mcp-framework-pipeline",
        "keys": {"mcp-framework-ed25519-v1": {
            "algorithm": "Ed25519", "public_key_pem": public_key
        }},
    }), encoding="utf-8")
    return path


def test_broker_protocol_rejects_unknown_fields_and_signing_inputs():
    with pytest.raises(BrokerProtocolError):
        validate_request({
            "operation": "issue_mcp_context",
            "server_id": "read_file",
            "run_id": "RUN_X",
            "correlation_id": "corr",
            "audience": "evil",
        })


def test_research_agent_has_no_signing_or_gateway_capability():
    parameters = inspect.signature(research_agent).parameters
    assert "issue_authorization_context" not in parameters
    assert "gateway" not in parameters
    result = research_agent({"search_query": "hello"}, run_id="RUN_X")
    assert set(result["tool_request"]) == {
        "request_type", "tool_name", "tool_args", "run_id", "request_id"
    }
    assert result["tool_request"]["run_id"] == "RUN_X"


def test_trust_store_loader_rejects_missing_material(tmp_path):
    with pytest.raises(Exception):
        load_trust_store(tmp_path / "missing.json")


def test_gateway_rejects_fabricated_descriptor(tmp_path):
    key = Ed25519PrivateKey.generate()
    key_path = tmp_path / "test-key.pem"
    key_path.write_bytes(key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ))
    broker = SigningBroker("RUN_X", key_path)
    gateway = MCPGateway("RUN_X", broker, _trust_store(tmp_path, key))
    forged = {
        "request_type": "mcp_tool_request",
        "tool_name": "unknown",
        "tool_args": {},
        "run_id": "RUN_X",
        "request_id": "req",
    }
    import asyncio
    with pytest.raises(Exception):
        asyncio.run(gateway.execute(forged))
    broker.close()


def test_broker_issues_registry_bound_context_and_cleans_up(tmp_path):
    key = Ed25519PrivateKey.generate()
    key_path = tmp_path / "test-key.pem"
    key_path.write_bytes(key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ))
    verifier = load_trust_store(_trust_store(tmp_path, key))
    broker = SigningBroker("RUN_X", key_path)
    try:
        context = broker.issue_context("read_file", "corr-1")
        claims = verifier.verify_context(
            context,
            expected_audience="file-read-server",
            expected_run_id="RUN_X",
            expected_correlation_id="corr-1",
        )
        assert claims.issuer == "mcp-framework-pipeline"
        assert claims.subject == "research_agent"
        assert claims.key_id == "mcp-framework-ed25519-v1"
    finally:
        broker.close()
    assert not broker._process.is_alive()
