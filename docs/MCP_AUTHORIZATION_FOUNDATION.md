# MCP Authorization Foundation

`security/mcp_authorization.py` provides the isolated Ed25519 cryptographic
foundation. Stage 1 adds the parent-side runtime in
`security/mcp_authorization_runtime.py`, the immutable production registry in
`mcp_servers/registry.py`, and restricted stdio transport in
`agents/research_agent.py`. Production MCP servers do **not** verify or enforce
these contexts yet; that remains Stage 2.

## Trust boundary

The production issuer owns an Ed25519 private key. Its key ID, trusted issuer,
context lifetime, audience registry, and fixed service subject
(`research_agent`) are immutable after construction. The signing operation has
no subject or principal parameter and can issue only for an audience in the
issuer's configured registry.

The application-owned registry binds `read_file` to `file_read_server.py` and
the exact `file-read-server` audience, and binds `web_search` to
`web_search_server.py` and the exact `web-search-server` audience. Frozen
descriptors are held in a read-only mapping. Unknown production tools fail
closed. Plans, tool arguments, callers, and environment variables cannot
provide or override an audience.

At pipeline entry, orchestration validates the selected Config A/B/C, creates
one authoritative run ID, and (for Config B/C) completes pipeline
authentication before touching the signing key. It then creates one
`AuthorizationIssuer` for the run and captures only a descriptor-based issuance
callback in the Research node closure. The issuer, signing key, and signing API
are never placed in graph state or returned results. Every invocation gets a
fresh correlation ID; the cryptographic issuer creates its timestamp and nonce
internally using the existing 60-second lifetime.

Verifiers contain public keys only. The server-owned production trust store is
designed as a committed, versioned file binding
`mcp-framework-ed25519-v1` to issuer `mcp-framework-pipeline` and its Ed25519
public key. A server verifier is permanently bound to that issuer and the exact
`research_agent` subject; server-local policy still decides which verified
subject may execute each tool. The real production public key has not been
supplied, so Stage 1 does not commit fabricated key material. The trust-store
file and its real public key must be committed and reviewed before Stage 2
server enforcement is enabled.

## Signed context

The versioned envelope contains `version`, `key_id`, `claims`, and `signature`.
The Ed25519 signature covers one canonical JSON object containing the version,
key ID, and every claim. Claims contain issuer, subject, audience, issued-at and
expiry timestamps, nonce, run ID, and correlation ID. Contexts contain no
authorization decision, tool allowlist, pipeline token, algorithm selector, or
private key material.

Verification fails closed for malformed or non-canonical UTF-8 JSON, duplicate
or extra fields, unknown or incorrectly bound keys, invalid signatures,
unsupported versions, untrusted identities, wrong audiences, invalid
identifiers, and invalid time windows. The default clock-skew tolerance is five
seconds, and no context may live longer than five minutes.

## Key provisioning

Provision an Ed25519 PKCS#8 PEM private key outside the repository with OS ACLs
granting read access only to the trusted parent pipeline identity. Deployment
sets `MCP_AUTHORIZATION_SIGNING_KEY_PATH` for the parent process to that fixed
external location. Model output, plans, tool arguments, graph state, and MCP
callers cannot select this path. Missing or invalid key provisioning fails the
pipeline before graph execution with a generic error; Config B/C authentication
failure occurs even earlier. Key-loading errors do not include PEM data or
sensitive filesystem details.

The matching public key is exported during controlled provisioning and
reviewed into the committed server-owned trust store described above. The
private key and its path must never be committed, logged, serialized, returned,
or passed to a child process.

## Stdio transport boundary

For a production call, `StdioServerParameters.env` contains exactly one
application-supplied entry: `MCP_AUTHORIZATION_CONTEXT`. MCP SDK 1.9.2 then
adds its documented safe platform defaults required to start the child (for
example `PATH`, Windows system roots, profile locations, and temporary
directories). The parent does not forward `AUTH_TOKEN`, `AUTH_SECRET`, signing
key paths or material, Groq or LangSmith credentials, pipeline security
configuration, or arbitrary environment entries. The signed context is never
an MCP tool argument.

The Phase 3 unauthorized-invocation fixture uses a separate function and only
the fixed evidence variables `PHASE3_BOUNDARY_EVENT_FILE` and
`PHASE3_CORRELATION_ID`. It cannot add entries to production environments or
change a production server descriptor.

MCP `CallToolResult.isError` is handled structurally. Server denials and tool
errors become failed retrievals with sanitized internal categories; signed
contexts, signatures, tokens, and paths are not copied into error state.

## Authoritative run ID

`run_pipeline` is the sole run-ID generator. The same value initializes graph
state and is signed into every MCP context. CLI entry points no longer generate
or overwrite a second ID; the metrics collector records the ID returned in the
pipeline state. Authentication failures also retain their pipeline-generated
ID.

## Current limitations

Environment minimization prevents accidental secret inheritance, but stdio
children still run under the same Windows user as the parent. That user may be
able to inspect or interfere with same-user processes or files unless deployment
adds OS-level isolation and restrictive ACLs. Signed contexts also contain a
nonce but Stage 1 has no server-side replay cache because server enforcement is
not implemented yet. The short expiry limits exposure but does not prevent
same-window replay. These limitations must be addressed and tested during
Stage 2; this document does not claim server-side authorization enforcement.

No production private key is stored in this repository. Unit tests generate
ephemeral keys under pytest temporary directories; test-only helpers are not
part of the production API.
