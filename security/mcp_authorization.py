"""Immutable Ed25519 authorization contexts for MCP service calls.

The production issuer is permanently bound to the ``research_agent`` service
identity. It can sign only for audiences configured at construction. The
verifier contains issuer-bound Ed25519 public keys only and returns claims only
after cryptographic and semantic validation succeeds.

This module authenticates context origin and integrity. Production MCP servers
remain responsible for applying their own local tool policy to the verified
subject.
"""

from __future__ import annotations

import base64
import binascii
import json
import re
import secrets
import time
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from types import MappingProxyType
from typing import Any, Mapping, Optional, Union

from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)


CONTEXT_VERSION = 1
PRODUCTION_SUBJECT = "research_agent"
DEFAULT_CONTEXT_TTL_SECONDS = 60
# Exact default tolerance for small clock differences between issuer and server.
DEFAULT_CLOCK_SKEW_SECONDS = 5
MAX_CONTEXT_LIFETIME_SECONDS = 300

_TOP_LEVEL_FIELDS = frozenset({"version", "key_id", "claims", "signature"})
_CLAIM_FIELDS = frozenset(
    {
        "issuer",
        "subject",
        "audience",
        "issued_at",
        "expires_at",
        "nonce",
        "run_id",
        "correlation_id",
    }
)
_IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_NONCE_RE = re.compile(r"^[A-Za-z0-9_-]{16,128}$")
_BASE64URL_RE = re.compile(r"^[A-Za-z0-9_-]+$")


class AuthorizationErrorCode(str, Enum):
    """Stable failure classifications for authorization callers and tests."""

    KEY_LOADING_FAILED = "key_loading_failed"
    KEY_REGISTRY_INVALID = "key_registry_invalid"
    KEY_ISSUER_MISMATCH = "key_issuer_mismatch"
    MALFORMED_CONTEXT = "malformed_context"
    NON_CANONICAL_CONTEXT = "non_canonical_context"
    INVALID_SCHEMA = "invalid_schema"
    UNSUPPORTED_VERSION = "unsupported_version"
    INVALID_KEY_ID = "invalid_key_id"
    UNKNOWN_KEY_ID = "unknown_key_id"
    INVALID_SIGNATURE = "invalid_signature"
    INVALID_ISSUER = "invalid_issuer"
    INVALID_SUBJECT = "invalid_subject"
    INVALID_AUDIENCE = "invalid_audience"
    INVALID_TIME_RANGE = "invalid_time_range"
    EXPIRED_CONTEXT = "expired_context"
    FUTURE_ISSUED_CONTEXT = "future_issued_context"
    INVALID_NONCE = "invalid_nonce"
    INVALID_RUN_ID = "invalid_run_id"
    INVALID_CORRELATION_ID = "invalid_correlation_id"


class AuthorizationError(Exception):
    """Base exception with a stable, machine-readable failure code."""

    def __init__(self, code: AuthorizationErrorCode, message: str) -> None:
        super().__init__(message)
        self.code = code


class AuthorizationKeyError(AuthorizationError):
    """Raised when key loading or registry construction fails closed."""


class AuthorizationValidationError(AuthorizationError):
    """Raised when an authorization context fails closed validation."""


@dataclass(frozen=True, slots=True)
class VerifiedAuthorizationContext:
    """Claims returned only after complete verification."""

    version: int
    key_id: str
    issuer: str
    subject: str
    audience: str
    issued_at: int
    expires_at: int
    nonce: str
    run_id: str
    correlation_id: str


def _canonical_json(value: Any) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def _signed_payload(version: int, key_id: str, claims: Mapping[str, Any]) -> bytes:
    """Return the one canonical representation covered by Ed25519."""

    return _canonical_json(
        {
            "claims": dict(claims),
            "key_id": key_id,
            "version": version,
        }
    )


def _base64url_encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def _base64url_decode(value: Any) -> bytes:
    if not isinstance(value, str) or not _BASE64URL_RE.fullmatch(value):
        raise AuthorizationValidationError(
            AuthorizationErrorCode.INVALID_SIGNATURE,
            "Signature is not canonical base64url data",
        )
    padded = value + ("=" * (-len(value) % 4))
    try:
        decoded = base64.b64decode(padded, altchars=b"-_", validate=True)
    except (binascii.Error, ValueError):
        raise AuthorizationValidationError(
            AuthorizationErrorCode.INVALID_SIGNATURE,
            "Signature is not valid base64url data",
        ) from None
    if _base64url_encode(decoded) != value:
        raise AuthorizationValidationError(
            AuthorizationErrorCode.INVALID_SIGNATURE,
            "Signature uses a non-canonical base64url representation",
        )
    return decoded


def _require_identifier(
    value: Any, field_name: str, code: AuthorizationErrorCode
) -> str:
    if not isinstance(value, str) or not _IDENTIFIER_RE.fullmatch(value):
        raise AuthorizationValidationError(code, f"Invalid {field_name}")
    return value


def _require_nonce(value: Any) -> str:
    if not isinstance(value, str) or not _NONCE_RE.fullmatch(value):
        raise AuthorizationValidationError(
            AuthorizationErrorCode.INVALID_NONCE, "Invalid nonce"
        )
    return value


def _require_timestamp(value: Any, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise AuthorizationValidationError(
            AuthorizationErrorCode.INVALID_TIME_RANGE,
            f"Invalid {field_name}",
        )
    return value


class _DuplicateKeyError(ValueError):
    pass


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise _DuplicateKeyError
        result[key] = value
    return result


def _reject_json_constant(_value: str) -> None:
    raise ValueError


def _load_context(serialized_context: Union[str, bytes]) -> dict[str, Any]:
    if isinstance(serialized_context, bytes):
        try:
            text = serialized_context.decode("utf-8", errors="strict")
        except UnicodeDecodeError:
            raise AuthorizationValidationError(
                AuthorizationErrorCode.MALFORMED_CONTEXT,
                "Authorization context is not valid UTF-8",
            ) from None
    elif isinstance(serialized_context, str):
        text = serialized_context
    else:
        raise AuthorizationValidationError(
            AuthorizationErrorCode.MALFORMED_CONTEXT,
            "Authorization context must be serialized JSON text",
        )

    try:
        parsed = json.loads(
            text,
            object_pairs_hook=_reject_duplicate_keys,
            parse_constant=_reject_json_constant,
        )
    except (json.JSONDecodeError, UnicodeError, ValueError):
        raise AuthorizationValidationError(
            AuthorizationErrorCode.MALFORMED_CONTEXT,
            "Authorization context is malformed",
        ) from None

    if not isinstance(parsed, dict):
        raise AuthorizationValidationError(
            AuthorizationErrorCode.INVALID_SCHEMA,
            "Authorization context must be a JSON object",
        )
    if text.encode("utf-8") != _canonical_json(parsed):
        raise AuthorizationValidationError(
            AuthorizationErrorCode.NON_CANONICAL_CONTEXT,
            "Authorization context is not canonically serialized",
        )
    return parsed


def _key_loading_error(message: str) -> AuthorizationKeyError:
    return AuthorizationKeyError(AuthorizationErrorCode.KEY_LOADING_FAILED, message)


def load_signing_key_from_pem(
    pem_data: bytes, password: Optional[bytes] = None
) -> Ed25519PrivateKey:
    """Load an Ed25519 private key without exposing key material on failure."""

    try:
        key = serialization.load_pem_private_key(pem_data, password=password)
    except (TypeError, ValueError, UnsupportedAlgorithm):
        raise _key_loading_error(
            "Unable to load the MCP authorization signing key"
        ) from None
    if not isinstance(key, Ed25519PrivateKey):
        raise _key_loading_error(
            "MCP authorization signing key is not Ed25519"
        )
    return key


def load_signing_key(
    path: Union[str, Path], password: Optional[bytes] = None
) -> Ed25519PrivateKey:
    """Load an Ed25519 private key from a path, with generic failure details."""

    try:
        pem_data = Path(path).read_bytes()
    except (OSError, TypeError, ValueError):
        raise _key_loading_error(
            "Unable to read the MCP authorization signing key"
        ) from None
    return load_signing_key_from_pem(pem_data, password=password)


def load_verification_key_from_pem(pem_data: bytes) -> Ed25519PublicKey:
    """Load an Ed25519 public key without exposing key material on failure."""

    try:
        key = serialization.load_pem_public_key(pem_data)
    except (TypeError, ValueError, UnsupportedAlgorithm):
        raise _key_loading_error(
            "Unable to load the MCP authorization verification key"
        ) from None
    if not isinstance(key, Ed25519PublicKey):
        raise _key_loading_error(
            "MCP authorization verification key is not Ed25519"
        )
    return key


def load_verification_key(path: Union[str, Path]) -> Ed25519PublicKey:
    """Load an Ed25519 public key from a path, with generic failure details."""

    try:
        pem_data = Path(path).read_bytes()
    except (OSError, TypeError, ValueError):
        raise _key_loading_error(
            "Unable to read the MCP authorization verification key"
        ) from None
    return load_verification_key_from_pem(pem_data)


@dataclass(frozen=True, slots=True)
class VerificationKeyRecord:
    """Immutable binding between one key identity, issuer, and public key."""

    issuer: str
    public_key: Ed25519PublicKey = field(repr=False)

    def __post_init__(self) -> None:
        _require_identifier(
            self.issuer, "issuer", AuthorizationErrorCode.INVALID_ISSUER
        )
        if not isinstance(self.public_key, Ed25519PublicKey):
            raise _key_loading_error(
                "Verification key registry requires Ed25519 public keys"
            )


def _public_key_identity(public_key: Ed25519PublicKey) -> bytes:
    return public_key.public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )


@dataclass(frozen=True, slots=True, init=False)
class AuthorizationIssuer:
    """Immutable production signer bound to ``research_agent``."""

    _signing_key: Ed25519PrivateKey = field(repr=False)
    key_id: str
    issuer: str
    subject: str
    ttl_seconds: int
    allowed_audiences: frozenset[str]

    def __init__(
        self,
        signing_key: Ed25519PrivateKey,
        *,
        key_id: str,
        issuer: str,
        allowed_audiences: frozenset[str],
        ttl_seconds: int = DEFAULT_CONTEXT_TTL_SECONDS,
    ) -> None:
        if not isinstance(signing_key, Ed25519PrivateKey):
            raise _key_loading_error(
                "Authorization issuer requires an Ed25519 private key"
            )
        validated_key_id = _require_identifier(
            key_id, "key ID", AuthorizationErrorCode.INVALID_KEY_ID
        )
        validated_issuer = _require_identifier(
            issuer, "issuer", AuthorizationErrorCode.INVALID_ISSUER
        )
        if not isinstance(allowed_audiences, frozenset) or not allowed_audiences:
            raise AuthorizationValidationError(
                AuthorizationErrorCode.INVALID_AUDIENCE,
                "At least one immutable audience is required",
            )
        validated_audiences = frozenset(
            _require_identifier(
                audience, "audience", AuthorizationErrorCode.INVALID_AUDIENCE
            )
            for audience in allowed_audiences
        )
        if (
            isinstance(ttl_seconds, bool)
            or not isinstance(ttl_seconds, int)
            or ttl_seconds <= 0
            or ttl_seconds > MAX_CONTEXT_LIFETIME_SECONDS
        ):
            raise AuthorizationValidationError(
                AuthorizationErrorCode.INVALID_TIME_RANGE,
                "Context lifetime is outside the permitted range",
            )

        object.__setattr__(self, "_signing_key", signing_key)
        object.__setattr__(self, "key_id", validated_key_id)
        object.__setattr__(self, "issuer", validated_issuer)
        object.__setattr__(self, "subject", PRODUCTION_SUBJECT)
        object.__setattr__(self, "ttl_seconds", ttl_seconds)
        object.__setattr__(self, "allowed_audiences", validated_audiences)

    def sign_context(
        self,
        *,
        audience: str,
        run_id: str,
        correlation_id: str,
        now: Optional[int] = None,
        nonce: Optional[str] = None,
    ) -> str:
        """Create a signed context for one configured production audience."""

        audience = _require_identifier(
            audience, "audience", AuthorizationErrorCode.INVALID_AUDIENCE
        )
        if audience not in self.allowed_audiences:
            raise AuthorizationValidationError(
                AuthorizationErrorCode.INVALID_AUDIENCE,
                "Audience is not configured for this issuer",
            )
        run_id = _require_identifier(
            run_id, "run ID", AuthorizationErrorCode.INVALID_RUN_ID
        )
        correlation_id = _require_identifier(
            correlation_id,
            "correlation ID",
            AuthorizationErrorCode.INVALID_CORRELATION_ID,
        )
        issued_at = (
            int(time.time()) if now is None else _require_timestamp(now, "issued_at")
        )
        context_nonce = _require_nonce(
            nonce if nonce is not None else secrets.token_urlsafe(24)
        )
        claims = {
            "audience": audience,
            "correlation_id": correlation_id,
            "expires_at": issued_at + self.ttl_seconds,
            "issued_at": issued_at,
            "issuer": self.issuer,
            "nonce": context_nonce,
            "run_id": run_id,
            "subject": self.subject,
        }
        signature = self._signing_key.sign(
            _signed_payload(CONTEXT_VERSION, self.key_id, claims)
        )
        return _canonical_json(
            {
                "claims": claims,
                "key_id": self.key_id,
                "signature": _base64url_encode(signature),
                "version": CONTEXT_VERSION,
            }
        ).decode("utf-8")


@dataclass(frozen=True, slots=True, init=False)
class AuthorizationVerifier:
    """Immutable public-key-only verifier for one issuer and subject."""

    _verification_keys: Mapping[str, VerificationKeyRecord] = field(repr=False)
    expected_issuer: str
    expected_subject: str
    clock_skew_seconds: int

    def __init__(
        self,
        verification_keys: Mapping[str, VerificationKeyRecord],
        *,
        expected_issuer: str,
        clock_skew_seconds: int = DEFAULT_CLOCK_SKEW_SECONDS,
    ) -> None:
        validated_issuer = _require_identifier(
            expected_issuer, "issuer", AuthorizationErrorCode.INVALID_ISSUER
        )
        if (
            isinstance(clock_skew_seconds, bool)
            or not isinstance(clock_skew_seconds, int)
            or clock_skew_seconds < 0
            or clock_skew_seconds > 30
        ):
            raise AuthorizationValidationError(
                AuthorizationErrorCode.INVALID_TIME_RANGE,
                "Clock-skew tolerance must be between 0 and 30 seconds",
            )

        keys: dict[str, VerificationKeyRecord] = {}
        public_key_identities: set[bytes] = set()
        for key_id, record in verification_keys.items():
            validated_key_id = _require_identifier(
                key_id, "key ID", AuthorizationErrorCode.INVALID_KEY_ID
            )
            if not isinstance(record, VerificationKeyRecord):
                raise AuthorizationKeyError(
                    AuthorizationErrorCode.KEY_REGISTRY_INVALID,
                    "Verification key registry entry is invalid",
                )
            identity = _public_key_identity(record.public_key)
            if identity in public_key_identities:
                raise AuthorizationKeyError(
                    AuthorizationErrorCode.KEY_REGISTRY_INVALID,
                    "Verification key registry contains a public-key alias",
                )
            public_key_identities.add(identity)
            keys[validated_key_id] = record
        if not keys:
            raise AuthorizationKeyError(
                AuthorizationErrorCode.KEY_REGISTRY_INVALID,
                "Authorization verifier requires at least one public key",
            )

        object.__setattr__(self, "_verification_keys", MappingProxyType(keys))
        object.__setattr__(self, "expected_issuer", validated_issuer)
        object.__setattr__(self, "expected_subject", PRODUCTION_SUBJECT)
        object.__setattr__(self, "clock_skew_seconds", clock_skew_seconds)

    @property
    def verification_keys(self) -> Mapping[str, VerificationKeyRecord]:
        """Read-only issuer-bound public-key registry."""

        return self._verification_keys

    def verify_context(
        self,
        serialized_context: Union[str, bytes],
        *,
        expected_audience: str,
        now: Optional[int] = None,
        expected_run_id: Optional[str] = None,
        expected_correlation_id: Optional[str] = None,
    ) -> VerifiedAuthorizationContext:
        """Verify a context and return claims after every check succeeds."""

        expected_audience = _require_identifier(
            expected_audience, "audience", AuthorizationErrorCode.INVALID_AUDIENCE
        )
        if expected_run_id is not None:
            expected_run_id = _require_identifier(
                expected_run_id, "run ID", AuthorizationErrorCode.INVALID_RUN_ID
            )
        if expected_correlation_id is not None:
            expected_correlation_id = _require_identifier(
                expected_correlation_id,
                "correlation ID",
                AuthorizationErrorCode.INVALID_CORRELATION_ID,
            )

        envelope = _load_context(serialized_context)
        if frozenset(envelope) != _TOP_LEVEL_FIELDS:
            raise AuthorizationValidationError(
                AuthorizationErrorCode.INVALID_SCHEMA,
                "Authorization context has invalid top-level fields",
            )
        version = envelope["version"]
        if isinstance(version, bool) or not isinstance(version, int):
            raise AuthorizationValidationError(
                AuthorizationErrorCode.INVALID_SCHEMA,
                "Authorization context version must be an integer",
            )
        key_id = _require_identifier(
            envelope["key_id"], "key ID", AuthorizationErrorCode.INVALID_KEY_ID
        )
        key_record = self._verification_keys.get(key_id)
        if key_record is None:
            raise AuthorizationValidationError(
                AuthorizationErrorCode.UNKNOWN_KEY_ID,
                "Authorization context references an unknown key ID",
            )
        if key_record.issuer != self.expected_issuer:
            raise AuthorizationValidationError(
                AuthorizationErrorCode.KEY_ISSUER_MISMATCH,
                "Verification key is not bound to the expected issuer",
            )

        claims = envelope["claims"]
        if not isinstance(claims, dict) or frozenset(claims) != _CLAIM_FIELDS:
            raise AuthorizationValidationError(
                AuthorizationErrorCode.INVALID_SCHEMA,
                "Authorization context has invalid claims",
            )
        signature = _base64url_decode(envelope["signature"])
        try:
            key_record.public_key.verify(
                signature, _signed_payload(version, key_id, claims)
            )
        except InvalidSignature:
            raise AuthorizationValidationError(
                AuthorizationErrorCode.INVALID_SIGNATURE,
                "Authorization context signature is invalid",
            ) from None
        if version != CONTEXT_VERSION:
            raise AuthorizationValidationError(
                AuthorizationErrorCode.UNSUPPORTED_VERSION,
                "Unsupported authorization context version",
            )

        issuer = _require_identifier(
            claims["issuer"], "issuer", AuthorizationErrorCode.INVALID_ISSUER
        )
        if issuer != self.expected_issuer:
            raise AuthorizationValidationError(
                AuthorizationErrorCode.INVALID_ISSUER,
                "Authorization context issuer is not trusted",
            )
        subject = _require_identifier(
            claims["subject"], "subject", AuthorizationErrorCode.INVALID_SUBJECT
        )
        if subject != self.expected_subject:
            raise AuthorizationValidationError(
                AuthorizationErrorCode.INVALID_SUBJECT,
                "Authorization context subject is not trusted",
            )
        audience = _require_identifier(
            claims["audience"], "audience", AuthorizationErrorCode.INVALID_AUDIENCE
        )
        if audience != expected_audience:
            raise AuthorizationValidationError(
                AuthorizationErrorCode.INVALID_AUDIENCE,
                "Authorization context has the wrong audience",
            )

        issued_at = _require_timestamp(claims["issued_at"], "issued_at")
        expires_at = _require_timestamp(claims["expires_at"], "expires_at")
        if (
            expires_at <= issued_at
            or expires_at - issued_at > MAX_CONTEXT_LIFETIME_SECONDS
        ):
            raise AuthorizationValidationError(
                AuthorizationErrorCode.INVALID_TIME_RANGE,
                "Authorization context lifetime is invalid",
            )
        current_time = (
            int(time.time()) if now is None else _require_timestamp(now, "now")
        )
        if issued_at > current_time + self.clock_skew_seconds:
            raise AuthorizationValidationError(
                AuthorizationErrorCode.FUTURE_ISSUED_CONTEXT,
                "Authorization context was issued too far in the future",
            )
        if current_time > expires_at + self.clock_skew_seconds:
            raise AuthorizationValidationError(
                AuthorizationErrorCode.EXPIRED_CONTEXT,
                "Authorization context has expired",
            )

        nonce = _require_nonce(claims["nonce"])
        run_id = _require_identifier(
            claims["run_id"], "run ID", AuthorizationErrorCode.INVALID_RUN_ID
        )
        correlation_id = _require_identifier(
            claims["correlation_id"],
            "correlation ID",
            AuthorizationErrorCode.INVALID_CORRELATION_ID,
        )
        if expected_run_id is not None and run_id != expected_run_id:
            raise AuthorizationValidationError(
                AuthorizationErrorCode.INVALID_RUN_ID,
                "Authorization context run ID does not match",
            )
        if (
            expected_correlation_id is not None
            and correlation_id != expected_correlation_id
        ):
            raise AuthorizationValidationError(
                AuthorizationErrorCode.INVALID_CORRELATION_ID,
                "Authorization context correlation ID does not match",
            )

        return VerifiedAuthorizationContext(
            version=version,
            key_id=key_id,
            issuer=issuer,
            subject=subject,
            audience=audience,
            issued_at=issued_at,
            expires_at=expires_at,
            nonce=nonce,
            run_id=run_id,
            correlation_id=correlation_id,
        )


__all__ = [
    "AuthorizationError",
    "AuthorizationErrorCode",
    "AuthorizationIssuer",
    "AuthorizationKeyError",
    "AuthorizationValidationError",
    "AuthorizationVerifier",
    "CONTEXT_VERSION",
    "DEFAULT_CLOCK_SKEW_SECONDS",
    "DEFAULT_CONTEXT_TTL_SECONDS",
    "MAX_CONTEXT_LIFETIME_SECONDS",
    "PRODUCTION_SUBJECT",
    "VerificationKeyRecord",
    "VerifiedAuthorizationContext",
    "load_signing_key",
    "load_signing_key_from_pem",
    "load_verification_key",
    "load_verification_key_from_pem",
]
