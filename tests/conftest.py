"""Shared test-only provisioning for the external MCP signing key."""

from __future__ import annotations

import pytest
import json
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from security.mcp_authorization_runtime import (
    SIGNING_KEY_PATH_ENVIRONMENT_VARIABLE,
)


@pytest.fixture(autouse=True)
def provision_test_mcp_signing_key(tmp_path, monkeypatch):
    """Provision an ephemeral key outside repository files for each test."""

    key_path = tmp_path / "test-mcp-signing-key.pem"
    private_key = Ed25519PrivateKey.generate()
    key_path.write_bytes(
        private_key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    monkeypatch.setenv(SIGNING_KEY_PATH_ENVIRONMENT_VARIABLE, str(key_path))
    public_key = private_key.public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode("utf-8")
    trust_store_path = tmp_path / "trust_store.json"
    trust_store_path.write_text(json.dumps({
        "version": 1,
        "issuer": "mcp-framework-pipeline",
        "keys": {"mcp-framework-ed25519-v1": {
            "algorithm": "Ed25519", "public_key_pem": public_key
        }},
    }), encoding="utf-8")
    monkeypatch.setenv("MCP_AUTHORIZATION_TRUST_STORE_PATH", str(trust_store_path))
    return key_path
