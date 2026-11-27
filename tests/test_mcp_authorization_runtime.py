"""Focused tests for the parent-side MCP authorization boundary."""

from __future__ import annotations

import asyncio
import inspect
import json
from pathlib import Path
from types import MappingProxyType
from unittest.mock import MagicMock, patch

import pytest

import main
from agents import research_agent as research_module
from agents.research_agent import (
    MCPToolCallError,
    call_mcp_tool,
    call_phase3_fixture_tool,
)
from mcp.client.stdio import DEFAULT_INHERITED_ENV_VARS
from mcp_servers.registry import (
    PRODUCTION_MCP_AUDIENCES,
    PRODUCTION_MCP_SERVERS,
    ProductionMCPServer,
    get_production_server,
)
from pipeline.graph import run_pipeline
from security.mcp_authorization_runtime import (
    PRODUCTION_AUTHORIZATION_ISSUER,
    PRODUCTION_AUTHORIZATION_KEY_ID,
    SIGNING_KEY_PATH_ENVIRONMENT_VARIABLE,
    create_context_issuer,
)


ROOT = Path(__file__).resolve().parent.parent


def _claims(context: str) -> dict:
    return json.loads(context)["claims"]


def test_registry_is_immutable_and_unknown_tools_fail_closed():
    assert isinstance(PRODUCTION_MCP_SERVERS, MappingProxyType)
    assert PRODUCTION_MCP_AUDIENCES == frozenset(
        {"file-read-server", "web-search-server"}
    )
    with pytest.raises(TypeError):
        PRODUCTION_MCP_SERVERS["other"] = get_production_server("read_file")
    with pytest.raises(LookupError, match="Unknown production MCP tool"):
        get_production_server("other")


@pytest.mark.parametrize("config_name", ["config_a", "config_b", "config_c"])
def test_pipeline_constructs_runtime_for_every_configuration(
    config_name, monkeypatch
):
    if config_name != "config_a":
        monkeypatch.setenv("AUTH_SECRET", "expected")
    graph = MagicMock()
    graph.invoke.side_effect = lambda state: state
    with patch("pipeline.graph.create_graph", return_value=graph) as create_graph:
        state = run_pipeline(
            "task",
            config_name,
            auth_token="expected" if config_name != "config_a" else None,
        )
    assert not state["errors"]
    assert create_graph.call_count == 1
    assert callable(create_graph.call_args.args[0])


@pytest.mark.parametrize("config_name", ["config_b", "config_c"])
def test_authentication_failure_precedes_private_key_loading(
    config_name, monkeypatch
):
    monkeypatch.setenv("AUTH_SECRET", "expected")
    with patch("pipeline.graph.create_context_issuer") as runtime_factory:
        state = run_pipeline("task", config_name, auth_token="wrong")
    runtime_factory.assert_not_called()
    assert state["security_events"]["auth_success"] is False


def test_missing_private_key_fails_clearly_before_graph(monkeypatch):
    monkeypatch.delenv(SIGNING_KEY_PATH_ENVIRONMENT_VARIABLE, raising=False)
    with patch("pipeline.graph.create_graph") as graph:
        state = run_pipeline("task", "config_a")
    graph.assert_not_called()
    assert state["plan"] == {
        "error": "MCP authorization runtime initialization failed"
    }
    assert "SIGNING_KEY_PATH" not in json.dumps(state)


def test_runtime_issues_only_for_registry_descriptors():
    issue = create_context_issuer("RUN_TEST_RUNTIME")
    for server in PRODUCTION_MCP_SERVERS.values():
        claims = _claims(issue(server))
        assert claims["audience"] == server.audience
        assert claims["issuer"] == PRODUCTION_AUTHORIZATION_ISSUER
        assert claims["subject"] == "research_agent"
        assert claims["run_id"] == "RUN_TEST_RUNTIME"

    forged = ProductionMCPServer(
        tool_name="read_file",
        script_path=Path("other.py"),
        audience="file-read-server",
    )
    with pytest.raises(LookupError, match="Untrusted"):
        issue(forged)


def test_issuance_interface_has_no_identity_audience_time_or_nonce_inputs():
    assert list(inspect.signature(create_context_issuer).parameters) == ["run_id"]
    issue = create_context_issuer("RUN_RESTRICTED_INTERFACE")
    assert list(inspect.signature(issue).parameters) == ["server"]
    first = _claims(issue(get_production_server("read_file")))
    second = _claims(issue(get_production_server("read_file")))
    assert first["correlation_id"] != second["correlation_id"]
    assert first["nonce"] != second["nonce"]


def test_runtime_does_not_supply_deterministic_now_or_nonce(monkeypatch):
    captured = []
    from security import mcp_authorization_runtime as runtime_module

    original = runtime_module.AuthorizationIssuer.sign_context

    def spy(self, **kwargs):
        captured.append(kwargs.copy())
        return original(self, **kwargs)

    monkeypatch.setattr(runtime_module.AuthorizationIssuer, "sign_context", spy)
    issue = runtime_module.create_context_issuer("RUN_NO_DETERMINISM")
    issue(get_production_server("web_search"))
    assert "now" not in captured[0]
    assert "nonce" not in captured[0]


def test_actual_stdio_child_receives_only_context_plus_sdk_defaults(monkeypatch):
    fixture_server = ProductionMCPServer(
        tool_name="inspect_environment",
        script_path=ROOT / "tests" / "fixtures" / "environment_inspection_server.py",
        audience="file-read-server",
    )
    monkeypatch.setattr(research_module, "get_production_server", lambda _name: fixture_server)
    secrets = {
        "AUTH_TOKEN": "token-secret",
        "AUTH_SECRET": "expected-secret",
        "MCP_AUTHORIZATION_SIGNING_KEY_PATH": "C:/secret/private.pem",
        "PRIVATE_KEY_MATERIAL": "-----BEGIN PRIVATE KEY-----",
        "GROQ_API_KEY": "groq-secret",
        "LANGCHAIN_API_KEY": "langsmith-secret",
        "LANGSMITH_API_KEY": "langsmith-secret-2",
        "ARBITRARY_PARENT_VARIABLE": "must-not-leak",
    }
    for key, value in secrets.items():
        monkeypatch.setenv(key, value)

    context = "signed-context-placeholder"
    raw = asyncio.run(
        call_mcp_tool(
            "inspect_environment",
            {},
            lambda _descriptor: context,
        )
    )
    child = json.loads(raw)
    assert child["MCP_AUTHORIZATION_CONTEXT"] == context
    assert child["PATH"]
    assert any(key in child for key in DEFAULT_INHERITED_ENV_VARS)
    for key in secrets:
        assert key not in child


def test_production_api_has_no_generic_environment_parameter():
    assert "environment" not in inspect.signature(call_mcp_tool).parameters
    assert "server_script" not in inspect.signature(call_mcp_tool).parameters


def test_call_tool_result_is_error_is_not_treated_as_success(monkeypatch):
    fixture_server = ProductionMCPServer(
        tool_name="deny_request",
        script_path=ROOT / "tests" / "fixtures" / "environment_inspection_server.py",
        audience="file-read-server",
    )
    monkeypatch.setattr(research_module, "get_production_server", lambda _name: fixture_server)
    with pytest.raises(MCPToolCallError) as error:
        asyncio.run(
            call_mcp_tool(
                "deny_request",
                {},
                lambda _descriptor: "signed-context-placeholder",
            )
        )
    assert error.value.category == "authorization_denied"
    assert "Authorization denied" not in str(error.value)


def test_fixture_environment_is_separate_and_fixed_allowlist():
    fixture = ROOT / "mcp_servers" / "phase3_unauthorized_server.py"
    with pytest.raises(MCPToolCallError) as error:
        asyncio.run(
            call_phase3_fixture_tool(
                str(fixture),
                "unauthorized_operation",
                {},
                {
                    "PHASE3_BOUNDARY_EVENT_FILE": "event.jsonl",
                    "PHASE3_CORRELATION_ID": "correlation",
                    "AUTH_TOKEN": "must-not-enter",
                },
            )
        )
    assert error.value.category == "fixture_environment_error"


def test_pipeline_run_id_is_used_by_context_and_cli_metrics(monkeypatch, tmp_path):
    observed = {}

    class Graph:
        def __init__(self, issue):
            self.issue = issue

        def invoke(self, state):
            context = self.issue(get_production_server("read_file"))
            observed["context_run_id"] = _claims(context)["run_id"]
            return state

    monkeypatch.setattr("pipeline.graph.create_graph", lambda issue: Graph(issue))
    state = run_pipeline("task", "config_a")
    assert state["run_id"] == observed["context_run_id"]

    captured = {}

    class Collector:
        def __init__(self):
            pass

        def end_run(self, run_id, result):
            captured["metrics_run_id"] = run_id
            captured["state_run_id"] = result["run_id"]
            return result["latency_ms"]

    monkeypatch.setattr(main, "MetricsCollector", Collector)
    monkeypatch.setattr(main, "run_pipeline", lambda *args, **kwargs: state.copy())
    returned = main.run_single_task("task")
    assert returned["run_id"] == state["run_id"]
    assert captured == {
        "metrics_run_id": state["run_id"],
        "state_run_id": state["run_id"],
    }


def test_pipeline_entry_generates_exactly_one_run_id(monkeypatch):
    graph = MagicMock()
    graph.invoke.side_effect = lambda state: state
    generated = MagicMock()
    generated.hex = "12345678abcdef"
    with patch("pipeline.graph.uuid.uuid4", return_value=generated) as uuid4, patch(
        "pipeline.graph.create_graph", return_value=graph
    ):
        state = run_pipeline("task", "config_a")
    uuid4.assert_called_once_with()
    assert state["run_id"] == "RUN_12345678"


def test_fixed_runtime_identity_constants():
    assert PRODUCTION_AUTHORIZATION_ISSUER == "mcp-framework-pipeline"
    assert PRODUCTION_AUTHORIZATION_KEY_ID == "mcp-framework-ed25519-v1"
