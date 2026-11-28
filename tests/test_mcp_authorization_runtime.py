"""Regression tests for the broker and parent-owned gateway boundary."""

from __future__ import annotations

import asyncio
import inspect
import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from agents.research_agent import research_agent
from mcp_servers.registry import PRODUCTION_MCP_SERVERS
from pipeline.graph import run_pipeline
from security.mcp_authorization_broker import SigningBroker
from security.mcp_broker_protocol import BrokerProtocolError, validate_request
from security.mcp_gateway import MCPGateway, MCPGatewayError
from security.mcp_trust_store import load_trust_store


def _write_trust_store(tmp_path: Path, key: Ed25519PrivateKey) -> Path:
    public_key = key.public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode("utf-8")
    path = tmp_path / "trust_store.json"
    path.write_text(json.dumps({
        "version": 1,
        "issuer": "mcp-framework-pipeline",
        "keys": {"mcp-framework-ed25519-v1": {
            "algorithm": "Ed25519", "public_key_pem": public_key,
        }},
    }), encoding="utf-8")
    return path


def _write_key(tmp_path: Path) -> tuple[Path, Ed25519PrivateKey]:
    key = Ed25519PrivateKey.generate()
    path = tmp_path / "signing-key.pem"
    path.write_bytes(key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ))
    return path, key


def test_broker_process_owns_signing_key_and_issues_fixed_claims(tmp_path):
    key_path, key = _write_key(tmp_path)
    verifier = load_trust_store(_write_trust_store(tmp_path, key))
    broker = SigningBroker("RUN_RUNTIME", key_path)
    try:
        assert not any("_signing_key" in name for name in vars(broker))
        context = broker.issue_context("read_file", "corr-runtime")
        claims = verifier.verify_context(
            context,
            expected_audience="file-read-server",
            expected_run_id="RUN_RUNTIME",
            expected_correlation_id="corr-runtime",
        )
        assert claims.issuer == "mcp-framework-pipeline"
        assert claims.subject == "research_agent"
        assert claims.key_id == "mcp-framework-ed25519-v1"
    finally:
        broker.close()
    assert not broker._process.is_alive()


def test_broker_protocol_rejects_arbitrary_signing_parameters():
    base = {
        "operation": "issue_mcp_context",
        "server_id": "read_file",
        "run_id": "RUN_X",
        "correlation_id": "corr-x",
    }
    for field in ("issuer", "subject", "audience", "key_id", "claims", "key_path", "nonce", "now"):
        with pytest.raises(BrokerProtocolError):
            validate_request({**base, field: "attacker-controlled"})


def test_broker_binds_run_id_and_rejects_duplicate_correlation(tmp_path):
    key_path, _ = _write_key(tmp_path)
    broker = SigningBroker("RUN_BOUND", key_path)
    try:
        broker.start()
        with pytest.raises(RuntimeError, match="invalid_broker_request"):
            broker._parent.send({
                "operation": "issue_mcp_context", "server_id": "read_file",
                "run_id": "RUN_OTHER", "correlation_id": "corr-other",
            })
            response = broker._parent.recv()
            if response.get("status") == "error":
                raise RuntimeError(response["category"])
        broker.issue_context("read_file", "corr-once")
        with pytest.raises(RuntimeError):
            broker.issue_context("read_file", "corr-once")
    finally:
        broker.close()


def test_agent_api_has_no_gateway_broker_or_signing_capability():
    parameters = inspect.signature(research_agent).parameters
    assert set(parameters) == {"plan", "security_config", "run_id"}
    result = research_agent({"search_query": "prompt injection"}, run_id="RUN_AGENT")
    request = result["tool_request"]
    assert set(request) == {"request_type", "tool_name", "tool_args", "run_id", "request_id"}
    serialized = json.dumps(result)
    assert "MCP_AUTHORIZATION_CONTEXT" not in serialized
    assert "private" not in serialized.lower()
    assert "issuer" not in serialized.lower()


def test_gateway_resolves_only_registry_and_validates_run_id(tmp_path):
    key_path, key = _write_key(tmp_path)
    broker = SigningBroker("RUN_GATEWAY", key_path)
    gateway = MCPGateway("RUN_GATEWAY", broker, _write_trust_store(tmp_path, key))
    try:
        with pytest.raises(MCPGatewayError, match="Unknown production MCP tool"):
            asyncio.run(gateway.execute({
                "request_type": "mcp_tool_request", "tool_name": "forged",
                "tool_args": {}, "run_id": "RUN_GATEWAY", "request_id": "req",
            }))
        with pytest.raises(MCPGatewayError, match="run ID"):
            asyncio.run(gateway.execute({
                "request_type": "mcp_tool_request", "tool_name": "read_file",
                "tool_args": {"filename": "x.txt"}, "run_id": "RUN_OTHER", "request_id": "req",
            }))
    finally:
        broker.close()


def test_gateway_generates_unique_parent_correlation_ids(tmp_path, monkeypatch):
    key_path, key = _write_key(tmp_path)
    broker = SigningBroker("RUN_CORR", key_path)
    gateway = MCPGateway("RUN_CORR", broker, _write_trust_store(tmp_path, key))
    observed: list[str] = []

    def fake_issue(server_id: str, correlation_id: str) -> str:
        observed.append(correlation_id)
        return "signed-context"

    async def fake_call(*_args):
        return "result"

    monkeypatch.setattr(broker, "issue_context", fake_issue)
    monkeypatch.setattr(gateway, "_call", fake_call)
    try:
        for index in range(2):
            asyncio.run(gateway.execute({
                "request_type": "mcp_tool_request", "tool_name": "read_file",
                "tool_args": {"filename": f"file{index}.txt"},
                "run_id": "RUN_CORR", "request_id": f"req-{index}",
            }))
    finally:
        broker.close()
    assert len(observed) == 2
    assert observed[0] != observed[1]


def test_missing_trust_store_fails_closed(tmp_path):
    key_path, _ = _write_key(tmp_path)
    broker = SigningBroker("RUN_TRUST", key_path)
    try:
        with pytest.raises(Exception):
            MCPGateway("RUN_TRUST", broker, tmp_path / "missing.json")
    finally:
        broker.close()


@pytest.mark.parametrize("config_name", ["config_a", "config_b", "config_c"])
def test_pipeline_constructs_parent_gateway_for_all_configs(config_name, monkeypatch):
    if config_name != "config_a":
        monkeypatch.setenv("AUTH_SECRET", "expected")
    graph = MagicMock()
    graph.invoke.side_effect = lambda state: state
    with patch("pipeline.graph.create_graph", return_value=graph) as create_graph:
        state = run_pipeline(
            "task", config_name,
            auth_token="expected" if config_name != "config_a" else None,
        )
    assert not state["errors"]
    gateway = create_graph.call_args.args[0]
    assert isinstance(gateway, MCPGateway)
    assert gateway._run_id == state["run_id"]


@pytest.mark.parametrize("config_name", ["config_b", "config_c"])
def test_authentication_precedes_broker_creation(config_name, monkeypatch):
    monkeypatch.setenv("AUTH_SECRET", "expected")
    with patch("pipeline.graph.SigningBroker") as broker:
        state = run_pipeline("task", config_name, auth_token="wrong")
    broker.assert_not_called()
    assert state["security_events"]["auth_success"] is False
