"""Adversarial unit tests for the Ed25519 MCP authorization foundation."""

import base64
import inspect
import json
from dataclasses import FrozenInstanceError
from pathlib import Path
from unittest.mock import patch

import pytest
from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

from security.mcp_authorization import (
    AuthorizationErrorCode,
    AuthorizationIssuer,
    AuthorizationKeyError,
    AuthorizationValidationError,
    AuthorizationVerifier,
    CONTEXT_VERSION,
    MAX_CONTEXT_LIFETIME_SECONDS,
    PRODUCTION_SUBJECT,
    VerificationKeyRecord,
    load_signing_key,
    load_signing_key_from_pem,
    load_verification_key,
    load_verification_key_from_pem,
)


NOW = 1_800_000_000
KEY_ID = "issuer-key-1"
SECOND_KEY_ID = "issuer-key-2"
ISSUER = "mcp-framework-pipeline"
FILE_SERVER = "file-read-server"
SEARCH_SERVER = "web-search-server"
AUDIENCES = frozenset({FILE_SERVER, SEARCH_SERVER})
RUN_ID = "run-001"
CORRELATION_ID = "correlation-001"
NONCE = "0123456789abcdef0123456789abcdef"


def canonical_json(value):
    return json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def encode_signature(value):
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def signed_payload(envelope):
    return canonical_json(
        {
            "claims": envelope["claims"],
            "key_id": envelope["key_id"],
            "version": envelope["version"],
        }
    ).encode("utf-8")


def resign_envelope(envelope, signing_key):
    envelope["signature"] = encode_signature(signing_key.sign(signed_payload(envelope)))
    return canonical_json(envelope)


def make_raw_context(
    signing_key,
    *,
    key_id=KEY_ID,
    version=CONTEXT_VERSION,
    issuer=ISSUER,
    subject=PRODUCTION_SUBJECT,
    audience=FILE_SERVER,
    issued_at=NOW,
    expires_at=NOW + 60,
    nonce=NONCE,
    run_id=RUN_ID,
    correlation_id=CORRELATION_ID,
):
    """Test-only raw signer for claims the production API cannot issue."""

    envelope = {
        "claims": {
            "audience": audience,
            "correlation_id": correlation_id,
            "expires_at": expires_at,
            "issued_at": issued_at,
            "issuer": issuer,
            "nonce": nonce,
            "run_id": run_id,
            "subject": subject,
        },
        "key_id": key_id,
        "signature": "temporary",
        "version": version,
    }
    return resign_envelope(envelope, signing_key)


def assert_validation_error(expected_code, callable_):
    with pytest.raises(AuthorizationValidationError) as exc_info:
        callable_()
    assert exc_info.value.code is expected_code
    return exc_info.value


def assert_key_error(expected_code, callable_):
    with pytest.raises(AuthorizationKeyError) as exc_info:
        callable_()
    assert exc_info.value.code is expected_code
    return exc_info.value


@pytest.fixture
def signing_key():
    return Ed25519PrivateKey.generate()


@pytest.fixture
def second_signing_key():
    return Ed25519PrivateKey.generate()


@pytest.fixture
def issuer(signing_key):
    return AuthorizationIssuer(
        signing_key,
        key_id=KEY_ID,
        issuer=ISSUER,
        allowed_audiences=AUDIENCES,
        ttl_seconds=60,
    )


@pytest.fixture
def verifier(signing_key):
    return AuthorizationVerifier(
        {
            KEY_ID: VerificationKeyRecord(
                issuer=ISSUER, public_key=signing_key.public_key()
            )
        },
        expected_issuer=ISSUER,
    )


@pytest.fixture
def valid_context(issuer):
    return issuer.sign_context(
        audience=FILE_SERVER,
        run_id=RUN_ID,
        correlation_id=CORRELATION_ID,
        now=NOW,
        nonce=NONCE,
    )


def test_valid_context_verifies_successfully(valid_context, verifier):
    verified = verifier.verify_context(
        valid_context,
        expected_audience=FILE_SERVER,
        expected_run_id=RUN_ID,
        expected_correlation_id=CORRELATION_ID,
        now=NOW,
    )
    assert verified.subject == PRODUCTION_SUBJECT
    assert verified.issuer == ISSUER
    assert verified.key_id == KEY_ID


@pytest.mark.parametrize("attribute", ["key_id", "issuer", "subject", "ttl_seconds"])
def test_issuer_security_configuration_is_immutable(issuer, attribute):
    with pytest.raises(FrozenInstanceError):
        setattr(issuer, attribute, "changed")
    context = issuer.sign_context(
        audience=FILE_SERVER,
        run_id=RUN_ID,
        correlation_id=CORRELATION_ID,
        now=NOW,
        nonce=NONCE,
    )
    assert json.loads(context)["claims"]["subject"] == PRODUCTION_SUBJECT


def test_issuer_audience_registry_is_immutable(issuer):
    assert isinstance(issuer.allowed_audiences, frozenset)
    with pytest.raises(AttributeError):
        issuer.allowed_audiences.add("other-server")
    with pytest.raises(FrozenInstanceError):
        issuer.allowed_audiences = frozenset({"other-server"})


@pytest.mark.parametrize(
    "attribute", ["expected_issuer", "expected_subject", "clock_skew_seconds"]
)
def test_verifier_security_configuration_is_immutable(verifier, attribute):
    with pytest.raises(FrozenInstanceError):
        setattr(verifier, attribute, "changed")


def test_verifier_key_registry_and_entries_are_immutable(verifier):
    record = verifier.verification_keys[KEY_ID]
    with pytest.raises(TypeError):
        verifier.verification_keys[SECOND_KEY_ID] = record
    with pytest.raises(FrozenInstanceError):
        record.issuer = "changed-issuer"
    with pytest.raises(FrozenInstanceError):
        verifier._verification_keys = {}


def test_production_issuer_api_has_no_subject_parameter(signing_key):
    assert "subject" not in inspect.signature(AuthorizationIssuer).parameters
    with pytest.raises(TypeError):
        AuthorizationIssuer(
            signing_key,
            key_id=KEY_ID,
            issuer=ISSUER,
            subject="execution_agent",
            allowed_audiences=AUDIENCES,
        )


def test_production_identity_is_always_research_agent(issuer, verifier):
    assert issuer.subject == PRODUCTION_SUBJECT
    assert verifier.expected_subject == PRODUCTION_SUBJECT


def test_test_only_unauthorized_principal_is_rejected(signing_key, verifier):
    context = make_raw_context(signing_key, subject="execution_agent")
    assert_validation_error(
        AuthorizationErrorCode.INVALID_SUBJECT,
        lambda: verifier.verify_context(
            context, expected_audience=FILE_SERVER, now=NOW
        ),
    )


def test_issuer_rejects_audience_outside_immutable_allowlist(signing_key):
    issuer = AuthorizationIssuer(
        signing_key,
        key_id=KEY_ID,
        issuer=ISSUER,
        allowed_audiences=frozenset({FILE_SERVER}),
    )
    assert_validation_error(
        AuthorizationErrorCode.INVALID_AUDIENCE,
        lambda: issuer.sign_context(
            audience=SEARCH_SERVER,
            run_id=RUN_ID,
            correlation_id=CORRELATION_ID,
            now=NOW,
            nonce=NONCE,
        ),
    )


def test_modified_claims_fail_signature_verification(valid_context, verifier):
    envelope = json.loads(valid_context)
    envelope["claims"]["audience"] = SEARCH_SERVER
    assert_validation_error(
        AuthorizationErrorCode.INVALID_SIGNATURE,
        lambda: verifier.verify_context(
            canonical_json(envelope), expected_audience=SEARCH_SERVER, now=NOW
        ),
    )


def test_modified_signature_fails_verification(valid_context, verifier):
    envelope = json.loads(valid_context)
    signature = envelope["signature"]
    envelope["signature"] = ("A" if signature[0] != "A" else "B") + signature[1:]
    assert_validation_error(
        AuthorizationErrorCode.INVALID_SIGNATURE,
        lambda: verifier.verify_context(
            canonical_json(envelope), expected_audience=FILE_SERVER, now=NOW
        ),
    )


def test_signature_copied_from_another_valid_context_is_rejected(issuer, verifier):
    first = json.loads(
        issuer.sign_context(
            audience=FILE_SERVER,
            run_id=RUN_ID,
            correlation_id="correlation-first",
            now=NOW,
            nonce="11111111111111111111111111111111",
        )
    )
    second = json.loads(
        issuer.sign_context(
            audience=FILE_SERVER,
            run_id=RUN_ID,
            correlation_id="correlation-second",
            now=NOW,
            nonce="22222222222222222222222222222222",
        )
    )
    first["signature"] = second["signature"]
    assert_validation_error(
        AuthorizationErrorCode.INVALID_SIGNATURE,
        lambda: verifier.verify_context(
            canonical_json(first), expected_audience=FILE_SERVER, now=NOW
        ),
    )


def test_key_id_mapped_to_wrong_issuer_is_rejected(signing_key):
    verifier = AuthorizationVerifier(
        {
            KEY_ID: VerificationKeyRecord(
                issuer="different-issuer", public_key=signing_key.public_key()
            )
        },
        expected_issuer=ISSUER,
    )
    context = make_raw_context(signing_key)
    assert_validation_error(
        AuthorizationErrorCode.KEY_ISSUER_MISMATCH,
        lambda: verifier.verify_context(
            context, expected_audience=FILE_SERVER, now=NOW
        ),
    )


def test_key_id_substitution_to_another_registered_key_is_rejected(
    signing_key, second_signing_key
):
    verifier = AuthorizationVerifier(
        {
            KEY_ID: VerificationKeyRecord(ISSUER, signing_key.public_key()),
            SECOND_KEY_ID: VerificationKeyRecord(
                ISSUER, second_signing_key.public_key()
            ),
        },
        expected_issuer=ISSUER,
    )
    envelope = json.loads(make_raw_context(signing_key))
    envelope["key_id"] = SECOND_KEY_ID
    assert_validation_error(
        AuthorizationErrorCode.INVALID_SIGNATURE,
        lambda: verifier.verify_context(
            canonical_json(envelope), expected_audience=FILE_SERVER, now=NOW
        ),
    )


def test_key_id_alias_for_same_public_key_is_rejected(signing_key):
    assert_key_error(
        AuthorizationErrorCode.KEY_REGISTRY_INVALID,
        lambda: AuthorizationVerifier(
            {
                KEY_ID: VerificationKeyRecord(ISSUER, signing_key.public_key()),
                SECOND_KEY_ID: VerificationKeyRecord(
                    ISSUER, signing_key.public_key()
                ),
            },
            expected_issuer=ISSUER,
        ),
    )


def test_modified_version_is_cryptographically_rejected(valid_context, verifier):
    envelope = json.loads(valid_context)
    envelope["version"] = CONTEXT_VERSION + 1
    assert_validation_error(
        AuthorizationErrorCode.INVALID_SIGNATURE,
        lambda: verifier.verify_context(
            canonical_json(envelope), expected_audience=FILE_SERVER, now=NOW
        ),
    )


def test_modified_key_id_is_cryptographically_rejected(
    valid_context, signing_key, second_signing_key
):
    verifier = AuthorizationVerifier(
        {
            KEY_ID: VerificationKeyRecord(ISSUER, signing_key.public_key()),
            SECOND_KEY_ID: VerificationKeyRecord(
                ISSUER, second_signing_key.public_key()
            ),
        },
        expected_issuer=ISSUER,
    )
    envelope = json.loads(valid_context)
    envelope["key_id"] = SECOND_KEY_ID
    assert_validation_error(
        AuthorizationErrorCode.INVALID_SIGNATURE,
        lambda: verifier.verify_context(
            canonical_json(envelope), expected_audience=FILE_SERVER, now=NOW
        ),
    )


def test_validly_signed_unsupported_version_is_rejected(signing_key, verifier):
    context = make_raw_context(signing_key, version=CONTEXT_VERSION + 1)
    assert_validation_error(
        AuthorizationErrorCode.UNSUPPORTED_VERSION,
        lambda: verifier.verify_context(
            context, expected_audience=FILE_SERVER, now=NOW
        ),
    )


def test_unknown_key_id_is_rejected(valid_context, verifier):
    envelope = json.loads(valid_context)
    envelope["key_id"] = "unknown-key"
    assert_validation_error(
        AuthorizationErrorCode.UNKNOWN_KEY_ID,
        lambda: verifier.verify_context(
            canonical_json(envelope), expected_audience=FILE_SERVER, now=NOW
        ),
    )


def test_wrong_issuer_is_rejected(signing_key, verifier):
    context = make_raw_context(signing_key, issuer="untrusted-issuer")
    assert_validation_error(
        AuthorizationErrorCode.INVALID_ISSUER,
        lambda: verifier.verify_context(
            context, expected_audience=FILE_SERVER, now=NOW
        ),
    )


def test_wrong_audience_is_rejected(valid_context, verifier):
    assert_validation_error(
        AuthorizationErrorCode.INVALID_AUDIENCE,
        lambda: verifier.verify_context(
            valid_context, expected_audience=SEARCH_SERVER, now=NOW
        ),
    )


def test_context_cannot_be_reused_for_another_server(valid_context, verifier):
    assert_validation_error(
        AuthorizationErrorCode.INVALID_AUDIENCE,
        lambda: verifier.verify_context(
            valid_context, expected_audience=SEARCH_SERVER, now=NOW
        ),
    )


def test_missing_required_claim_is_rejected(valid_context, verifier):
    envelope = json.loads(valid_context)
    del envelope["claims"]["nonce"]
    assert_validation_error(
        AuthorizationErrorCode.INVALID_SCHEMA,
        lambda: verifier.verify_context(
            canonical_json(envelope), expected_audience=FILE_SERVER, now=NOW
        ),
    )


def test_extra_claim_is_rejected_even_with_valid_signature(
    valid_context, signing_key, verifier
):
    envelope = json.loads(valid_context)
    envelope["claims"]["authorized"] = True
    context = resign_envelope(envelope, signing_key)
    assert_validation_error(
        AuthorizationErrorCode.INVALID_SCHEMA,
        lambda: verifier.verify_context(
            context, expected_audience=FILE_SERVER, now=NOW
        ),
    )


def test_extra_top_level_field_is_rejected(valid_context, verifier):
    envelope = json.loads(valid_context)
    envelope["algorithm"] = "Ed25519"
    assert_validation_error(
        AuthorizationErrorCode.INVALID_SCHEMA,
        lambda: verifier.verify_context(
            canonical_json(envelope), expected_audience=FILE_SERVER, now=NOW
        ),
    )


def test_missing_top_level_field_is_rejected(valid_context, verifier):
    envelope = json.loads(valid_context)
    del envelope["signature"]
    assert_validation_error(
        AuthorizationErrorCode.INVALID_SCHEMA,
        lambda: verifier.verify_context(
            canonical_json(envelope), expected_audience=FILE_SERVER, now=NOW
        ),
    )


@pytest.mark.parametrize("malformed", [None, "", "not-json", "[]", b"\xff", '{"version":NaN}'])
def test_malformed_context_is_rejected(malformed, verifier):
    expected = (
        AuthorizationErrorCode.INVALID_SCHEMA
        if malformed == "[]"
        else AuthorizationErrorCode.MALFORMED_CONTEXT
    )
    assert_validation_error(
        expected,
        lambda: verifier.verify_context(
            malformed, expected_audience=FILE_SERVER, now=NOW
        ),
    )


def test_noncanonical_serialization_is_rejected(valid_context, verifier):
    noncanonical = json.dumps(json.loads(valid_context), indent=2)
    assert_validation_error(
        AuthorizationErrorCode.NON_CANONICAL_CONTEXT,
        lambda: verifier.verify_context(
            noncanonical, expected_audience=FILE_SERVER, now=NOW
        ),
    )


def test_duplicate_top_level_key_is_rejected(valid_context, verifier):
    duplicate = valid_context.replace(
        f'"key_id":"{KEY_ID}"',
        f'"key_id":"{KEY_ID}","key_id":"{KEY_ID}"',
        1,
    )
    assert_validation_error(
        AuthorizationErrorCode.MALFORMED_CONTEXT,
        lambda: verifier.verify_context(
            duplicate, expected_audience=FILE_SERVER, now=NOW
        ),
    )


def test_duplicate_key_inside_claims_is_rejected(valid_context, verifier):
    duplicate = valid_context.replace(
        f'"issuer":"{ISSUER}"',
        f'"issuer":"{ISSUER}","issuer":"{ISSUER}"',
        1,
    )
    assert_validation_error(
        AuthorizationErrorCode.MALFORMED_CONTEXT,
        lambda: verifier.verify_context(
            duplicate, expected_audience=FILE_SERVER, now=NOW
        ),
    )


@pytest.mark.parametrize("signature", ["bad+character", "abcd=", "A"])
def test_invalid_base64url_or_truncated_signature_is_rejected(
    valid_context, verifier, signature
):
    envelope = json.loads(valid_context)
    envelope["signature"] = signature
    assert_validation_error(
        AuthorizationErrorCode.INVALID_SIGNATURE,
        lambda: verifier.verify_context(
            canonical_json(envelope), expected_audience=FILE_SERVER, now=NOW
        ),
    )


def test_expiry_accepts_exact_clock_skew_boundary(valid_context, verifier):
    verified = verifier.verify_context(
        valid_context, expected_audience=FILE_SERVER, now=NOW + 65
    )
    assert verified.expires_at == NOW + 60


def test_expiry_rejects_immediately_outside_clock_skew(valid_context, verifier):
    assert_validation_error(
        AuthorizationErrorCode.EXPIRED_CONTEXT,
        lambda: verifier.verify_context(
            valid_context, expected_audience=FILE_SERVER, now=NOW + 66
        ),
    )


def test_future_issued_accepts_exact_clock_skew_boundary(signing_key, verifier):
    context = make_raw_context(
        signing_key, issued_at=NOW + 5, expires_at=NOW + 65
    )
    assert verifier.verify_context(
        context, expected_audience=FILE_SERVER, now=NOW
    ).issued_at == NOW + 5


def test_future_issued_rejects_immediately_outside_clock_skew(signing_key, verifier):
    context = make_raw_context(
        signing_key, issued_at=NOW + 6, expires_at=NOW + 66
    )
    assert_validation_error(
        AuthorizationErrorCode.FUTURE_ISSUED_CONTEXT,
        lambda: verifier.verify_context(
            context, expected_audience=FILE_SERVER, now=NOW
        ),
    )


def test_lifetime_of_300_seconds_is_accepted(signing_key, verifier):
    context = make_raw_context(
        signing_key, expires_at=NOW + MAX_CONTEXT_LIFETIME_SECONDS
    )
    assert verifier.verify_context(
        context, expected_audience=FILE_SERVER, now=NOW
    ).expires_at == NOW + MAX_CONTEXT_LIFETIME_SECONDS


def test_lifetime_of_301_seconds_is_rejected_by_issuer_and_verifier(
    signing_key, verifier
):
    with pytest.raises(AuthorizationValidationError) as issuer_error:
        AuthorizationIssuer(
            signing_key,
            key_id=KEY_ID,
            issuer=ISSUER,
            allowed_audiences=AUDIENCES,
            ttl_seconds=MAX_CONTEXT_LIFETIME_SECONDS + 1,
        )
    assert issuer_error.value.code is AuthorizationErrorCode.INVALID_TIME_RANGE

    context = make_raw_context(
        signing_key, expires_at=NOW + MAX_CONTEXT_LIFETIME_SECONDS + 1
    )
    assert_validation_error(
        AuthorizationErrorCode.INVALID_TIME_RANGE,
        lambda: verifier.verify_context(
            context, expected_audience=FILE_SERVER, now=NOW
        ),
    )


def test_configured_clock_skew_boundary_is_applied(signing_key):
    verifier = AuthorizationVerifier(
        {KEY_ID: VerificationKeyRecord(ISSUER, signing_key.public_key())},
        expected_issuer=ISSUER,
        clock_skew_seconds=10,
    )
    context = make_raw_context(signing_key)
    assert verifier.verify_context(
        context, expected_audience=FILE_SERVER, now=NOW + 70
    )
    assert_validation_error(
        AuthorizationErrorCode.EXPIRED_CONTEXT,
        lambda: verifier.verify_context(
            context, expected_audience=FILE_SERVER, now=NOW + 71
        ),
    )


@pytest.mark.parametrize(
    "nonce",
    ["short", "A" * 129, "A" * 15 + "+", "A" * 15 + "="],
)
def test_invalid_nonce_formats_and_lengths_are_rejected(signing_key, verifier, nonce):
    context = make_raw_context(signing_key, nonce=nonce)
    assert_validation_error(
        AuthorizationErrorCode.INVALID_NONCE,
        lambda: verifier.verify_context(
            context, expected_audience=FILE_SERVER, now=NOW
        ),
    )


@pytest.mark.parametrize("correlation_id", ["", "invalid value", "x" * 129, "bad/value"])
def test_invalid_correlation_id_formats_are_rejected(
    signing_key, verifier, correlation_id
):
    context = make_raw_context(signing_key, correlation_id=correlation_id)
    assert_validation_error(
        AuthorizationErrorCode.INVALID_CORRELATION_ID,
        lambda: verifier.verify_context(
            context, expected_audience=FILE_SERVER, now=NOW
        ),
    )


def test_run_and_correlation_mismatches_are_rejected(valid_context, verifier):
    assert_validation_error(
        AuthorizationErrorCode.INVALID_RUN_ID,
        lambda: verifier.verify_context(
            valid_context,
            expected_audience=FILE_SERVER,
            expected_run_id="different-run",
            now=NOW,
        ),
    )
    assert_validation_error(
        AuthorizationErrorCode.INVALID_CORRELATION_ID,
        lambda: verifier.verify_context(
            valid_context,
            expected_audience=FILE_SERVER,
            expected_correlation_id="different-correlation",
            now=NOW,
        ),
    )


def test_private_key_material_is_not_serialized(valid_context, signing_key):
    private_pem = signing_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("ascii")
    envelope = json.loads(valid_context)
    assert "PRIVATE KEY" not in valid_context
    assert private_pem not in valid_context
    assert set(envelope) == {"version", "key_id", "claims", "signature"}


def test_verifier_retains_public_keys_only(verifier):
    assert not hasattr(verifier, "_signing_key")
    assert not hasattr(verifier, "sign_context")
    for record in verifier.verification_keys.values():
        assert isinstance(record.public_key, Ed25519PublicKey)
        assert not hasattr(record.public_key, "sign")


def test_pem_key_loading_keeps_signing_and_verification_separate(signing_key):
    private_pem = signing_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    public_pem = signing_key.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    assert isinstance(load_signing_key_from_pem(private_pem), Ed25519PrivateKey)
    assert isinstance(load_verification_key_from_pem(public_pem), Ed25519PublicKey)


@pytest.mark.parametrize("loader", [load_signing_key_from_pem, load_verification_key_from_pem])
def test_malformed_pem_has_stable_key_loading_error(loader):
    error = assert_key_error(
        AuthorizationErrorCode.KEY_LOADING_FAILED,
        lambda: loader(b"secret malformed PEM contents"),
    )
    assert "secret malformed PEM contents" not in str(error)
    assert error.__cause__ is None


def test_non_ed25519_key_material_is_rejected():
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private_pem = private_key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    public_pem = private_key.public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    assert_key_error(
        AuthorizationErrorCode.KEY_LOADING_FAILED,
        lambda: load_signing_key_from_pem(private_pem),
    )
    assert_key_error(
        AuthorizationErrorCode.KEY_LOADING_FAILED,
        lambda: load_verification_key_from_pem(public_pem),
    )


@pytest.mark.parametrize("loader", [load_signing_key, load_verification_key])
def test_missing_key_file_has_stable_error_without_path_leak(loader, tmp_path):
    secret_path = tmp_path / "highly-sensitive-private-key.pem"
    error = assert_key_error(
        AuthorizationErrorCode.KEY_LOADING_FAILED,
        lambda: loader(secret_path),
    )
    assert str(secret_path) not in str(error)
    assert error.__cause__ is None


@pytest.mark.parametrize("loader", [load_signing_key, load_verification_key])
def test_unreadable_key_file_has_stable_error_without_path_leak(loader):
    with patch.object(
        Path,
        "read_bytes",
        side_effect=PermissionError("C:/secret/location/private.pem"),
    ):
        error = assert_key_error(
            AuthorizationErrorCode.KEY_LOADING_FAILED,
            lambda: loader("C:/secret/location/private.pem"),
        )
    assert "C:/secret/location/private.pem" not in str(error)
    assert error.__cause__ is None


@pytest.mark.parametrize(
    "loader_name,loader",
    [
        ("load_pem_private_key", load_signing_key_from_pem),
        ("load_pem_public_key", load_verification_key_from_pem),
    ],
)
def test_unsupported_algorithm_has_stable_classification(loader_name, loader):
    with patch.object(
        serialization,
        loader_name,
        side_effect=UnsupportedAlgorithm("sensitive algorithm details"),
    ):
        error = assert_key_error(
            AuthorizationErrorCode.KEY_LOADING_FAILED,
            lambda: loader(b"sensitive PEM material"),
        )
    assert "sensitive" not in str(error)
    assert error.__cause__ is None


def test_validation_exception_does_not_leak_context_or_signature(
    valid_context, verifier
):
    envelope = json.loads(valid_context)
    signature = envelope["signature"]
    envelope["signature"] = ("A" if signature[0] != "A" else "B") + signature[1:]
    tampered = canonical_json(envelope)
    error = assert_validation_error(
        AuthorizationErrorCode.INVALID_SIGNATURE,
        lambda: verifier.verify_context(
            tampered, expected_audience=FILE_SERVER, now=NOW
        ),
    )
    rendered = f"{error!r} {error}"
    assert tampered not in rendered
    assert envelope["signature"] not in rendered
    assert error.__cause__ is None
