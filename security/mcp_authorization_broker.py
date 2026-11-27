"""Per-run signing broker process for production MCP authorization."""

from __future__ import annotations

import multiprocessing
import os
import secrets
from multiprocessing.connection import Connection
from pathlib import Path
from typing import Any

from mcp_servers.registry import PRODUCTION_MCP_SERVERS
from security.mcp_authorization import AuthorizationIssuer, load_signing_key
from security.mcp_broker_protocol import (
    BrokerProtocolError,
    error_response,
    issued_response,
    validate_request,
)


ISSUER = "mcp-framework-pipeline"
SUBJECT = "research_agent"
KEY_ID = "mcp-framework-ed25519-v1"
KEY_PATH_ENV = "MCP_AUTHORIZATION_SIGNING_KEY_PATH"


def _broker_main(connection: Connection, key_path: str, run_id: str) -> None:
    """Broker child entry point; the private key exists only in this process."""

    try:
        issuer = AuthorizationIssuer(
            load_signing_key(key_path),
            key_id=KEY_ID,
            issuer=ISSUER,
            allowed_audiences=frozenset(
                descriptor.audience for descriptor in PRODUCTION_MCP_SERVERS.values()
            ),
        )
    except Exception:
        connection.send(error_response("authorization_key_unavailable"))
        connection.close()
        return

    used_correlations: set[str] = set()
    try:
        while True:
            message = connection.recv()
            if message is None:
                break
            try:
                request = validate_request(message)
                if request["run_id"] != run_id:
                    raise BrokerProtocolError("run_id_mismatch")
                if request["correlation_id"] in used_correlations:
                    raise BrokerProtocolError("duplicate_correlation_id")
                descriptor = PRODUCTION_MCP_SERVERS.get(request["server_id"])
                if descriptor is None:
                    raise BrokerProtocolError("unknown_server")
                used_correlations.add(request["correlation_id"])
                context = issuer.sign_context(
                    audience=descriptor.audience,
                    run_id=run_id,
                    correlation_id=request["correlation_id"],
                )
                connection.send(issued_response(request, context))
            except (BrokerProtocolError, KeyError, TypeError):
                connection.send(error_response("invalid_broker_request"))
            except Exception:
                connection.send(error_response("authorization_denied"))
    except (EOFError, OSError):
        pass
    finally:
        connection.close()


class SigningBroker:
    """Parent-owned client for one isolated signing-broker process."""

    def __init__(self, run_id: str, key_path: str | os.PathLike[str] | None = None):
        if not isinstance(run_id, str) or not run_id:
            raise ValueError("run_id is required")
        configured_path = key_path or os.getenv(KEY_PATH_ENV)
        if not configured_path:
            raise RuntimeError("authorization_key_unavailable")
        self._run_id = run_id
        self._key_path = str(Path(configured_path))
        self._parent, child = multiprocessing.get_context("spawn").Pipe()
        self._process = multiprocessing.get_context("spawn").Process(
            target=_broker_main,
            args=(child, self._key_path, run_id),
            name=f"mcp-signing-broker-{run_id}",
            daemon=True,
        )
        self._started = False
        self._closed = False

    @property
    def run_id(self) -> str:
        return self._run_id

    def start(self) -> None:
        if self._closed:
            raise RuntimeError("broker_unavailable")
        if not self._started:
            self._process.start()
            self._started = True

    def issue_context(self, server_id: str, correlation_id: str) -> str:
        if self._closed:
            raise RuntimeError("broker_unavailable")
        self.start()
        request = {
            "operation": "issue_mcp_context",
            "server_id": server_id,
            "run_id": self._run_id,
            "correlation_id": correlation_id,
        }
        try:
            self._parent.send(request)
            response: dict[str, Any] = self._parent.recv()
        except (EOFError, OSError):
            raise RuntimeError("broker_unavailable") from None
        if response.get("status") != "issued":
            raise RuntimeError(str(response.get("category", "broker_unavailable")))
        context = response.get("context")
        if not isinstance(context, str):
            raise RuntimeError("broker_unavailable")
        return context

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._started:
            try:
                self._parent.send(None)
            except (OSError, BrokenPipeError):
                pass
            self._process.join(timeout=2)
            if self._process.is_alive():
                self._process.terminate()
                self._process.join(timeout=1)
        try:
            self._parent.close()
        except OSError:
            pass

    def __enter__(self) -> "SigningBroker":
        self.start()
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


__all__ = ["KEY_ID", "KEY_PATH_ENV", "ISSUER", "SUBJECT", "SigningBroker"]
