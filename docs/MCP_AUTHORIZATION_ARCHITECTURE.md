# MCP Authorization Architecture (Stage 0)

Status: approved architecture and interface contract. The broker, gateway,
and trust-store loader are implemented according to this contract; production
key provisioning and server-side enforcement remain deployment/next-stage
work.

## 1. Approved security boundary

The production flow is:

```text
Research Agent
  -> Structured Tool Request
  -> Parent Pipeline
  -> Parent-owned MCP Gateway
  -> Signing Broker
  -> MCP stdio Server
  -> Server-side Authorization
  -> Tool Execution
```

The Research Agent is an untrusted requester. It must not receive the
parent-owned gateway object, a signing-broker client, broker IPC address or
handle, signed authorization contexts, an issuer, a private key, or any signing
callback. Only the parent-owned gateway may request a signed context. The
broker derives the audience from the immutable production registry and exposes
no generic signing operation. Production servers independently verify the
signature and apply their local authorization policy before executing a tool.

The current Stage 1 callback-based implementation is therefore transitional
and must not be treated as the target boundary.

## 2. Structured Tool Request contract

The Research Agent returns a plain, serializable request. It contains no
capability or transport object.

### 2.1 Schema

Required fields:

```json
{
  "request_type": "mcp_tool_request",
  "tool_name": "read_file",
  "tool_args": {},
  "run_id": "<authoritative run id>",
  "request_id": "<agent-local request id>"
}
```

Allowed fields are exactly `request_type`, `tool_name`, `tool_args`, `run_id`,
and `request_id`. Unknown fields are rejected before routing. Values must be
JSON-compatible and bounded by size and nesting limits. `request_id` is an
identifier for tracing and is not a signing nonce or authorization decision.

`tool_name` is resolved only through the application-owned immutable registry.
The initial production set is `read_file` and `web_search`; unknown names fail
closed. The request cannot contain a server script path, audience, issuer,
subject, key ID, signing parameter, authorization context, environment map, or
broker endpoint.

`tool_args` is validated by the parent gateway against the selected tool's
fixed argument schema and bounded limits. It is never used to select a server,
audience, identity, key, signing time, nonce, or environment. The model may
propose ordinary tool values only; the parent decides whether the request is
permitted and how it is routed.

The parent validates `run_id` against the authoritative pipeline run ID. A
missing, malformed, or mismatched ID is rejected. A plan-provided ID cannot
choose security accounting, authorization claims, metrics identity, or tool
budget identity. The parent generates a fresh correlation ID for every
production MCP request after validation; the agent cannot supply or reuse it.

Rejections are non-successful results with a sanitized category such as
`invalid_tool_request`, `unknown_tool`, `run_id_mismatch`, or
`tool_argument_invalid`. No signed context or raw exception is returned.

## 3. Parent-owned gateway contract

The gateway is constructed and retained only by the parent pipeline. The
Research Agent receives neither the gateway nor a reference, closure, proxy,
IPC client, callback, or object that can reach it. The parent invokes the
gateway after receiving and validating a structured request.

The gateway performs, in order:

1. Validate the exact request schema and authoritative run ID.
2. Resolve `tool_name` to an immutable registry descriptor.
3. Validate ordinary tool arguments.
4. Generate a fresh correlation ID.
5. Ask the signing broker for one context using only the descriptor identity,
   authoritative run ID, and generated correlation ID.
6. Construct the minimal production stdio environment and invoke the fixed
   server script.
7. Interpret MCP `CallToolResult.isError` structurally and return a sanitized
   success or failure result.

The signed context remains in the parent/gateway-to-child boundary. It is not
placed in graph state, agent state, tool arguments, model messages, metrics
labels, or returned results.

## 4. Signing broker IPC contract

The broker is a constrained per-run service owned by the trusted parent
pipeline. It is not a general-purpose signing oracle.

### 4.1 Request

The only supported operation is:

```json
{
  "operation": "issue_mcp_context",
  "server_id": "read_file",
  "run_id": "<authoritative run id>",
  "correlation_id": "<fresh parent-generated id>"
}
```

The broker rejects unknown fields, unknown operations, unknown server IDs,
malformed or mismatched run IDs, malformed correlation IDs, duplicates, and
oversized requests. It accepts no issuer, subject, audience, key ID, key path,
private key, script path, timestamp, nonce, environment, or arbitrary claims.

The broker derives the audience and script identity from the immutable registry.
Issuer is fixed to `mcp-framework-pipeline`, subject is fixed to
`research_agent`, and key ID is fixed to `mcp-framework-ed25519-v1`. The broker
generates timestamps and nonce internally using the approved short lifetime.
Correlation IDs must be parent-generated, bound to the current run, unique for
the broker lifetime, and consumed once.

### 4.2 Response

Success is an internal response containing the signed context and its request
identity only:

```json
{
  "status": "issued",
  "run_id": "<same authoritative run id>",
  "correlation_id": "<same correlation id>",
  "context": "<signed context>"
}
```

The gateway immediately forwards the context only through
`MCP_AUTHORIZATION_CONTEXT` to the fixed child process and does not expose it
to the agent. Failure responses contain only a sanitized category and stable
message, for example `invalid_broker_request`, `authorization_denied`,
`authorization_key_unavailable`, or `broker_unavailable`.

Request count, payload size, timeout, and replay/duplicate limits are required.
On malformed input, policy violation, key failure, protocol violation, or
timeout, the broker fails closed and returns no context. On shutdown, it
rejects new requests, drains or terminates active requests according to the
parent lifecycle policy, and erases in-memory key material before exit as far
as the platform permits.

### 4.3 Windows IPC choice

The first implementation uses Python's Windows-compatible spawned-process
duplex pipe (`multiprocessing.get_context("spawn").Pipe()`). The parent passes
the resulting inherited connection handle only to the broker child at process
creation; the Research Agent receives neither the handle nor a pipe name. The
anonymous per-run handle avoids a discoverable system-wide endpoint, while the
broker remains a single parent-created process. This mechanism does not by
itself provide an independent OS identity boundary: a same-user process that
can compromise the parent or broker may still interfere with the pipe. Broker
timeouts, one-use correlation IDs, close-on-failure, and forced termination
limit hangs and replay, but do not replace restrictive process ACLs. A future
deployment may replace this with a named pipe protected by explicit ACLs
without changing the message contract.

## 5. Production registry and trust store

The application-owned production registry is immutable and maps only approved
tool names to fixed server metadata and audiences. The broker may receive a
registry-derived `server_id`, never a caller-provided audience or script path.

The committed server-owned trust store is exactly:

`mcp_servers/trust_store.json`

```json
{
  "version": 1,
  "issuer": "mcp-framework-pipeline",
  "keys": {
    "mcp-framework-ed25519-v1": {
      "algorithm": "Ed25519",
      "public_key_pem": "-----BEGIN PUBLIC KEY-----\n<provisioned key>\n-----END PUBLIC KEY-----\n"
    }
  }
}
```

The placeholder above is documentation, not key material and must not be
committed as a usable public key. Strict validation requires an object with no
unknown top-level or key-entry fields, version `1`, issuer exactly
`mcp-framework-pipeline`, key ID exactly `mcp-framework-ed25519-v1`, algorithm
exactly `Ed25519`, a valid single-key SPKI PEM, and no private-key or path
fields. The verifier rejects duplicate IDs, malformed PEM, unsupported
algorithms, issuer/key-ID mismatches, and empty key sets.

Key rotation is additive and explicit: provision a new external private key,
publish its matching public key under a new reviewed key ID, deploy verifiers
with both old and new public keys during a bounded overlap, switch the broker
to the new fixed key, then remove the old key only after all old contexts have
expired and operational evidence is retained. The issuer binding remains
fixed. No key is generated or fabricated by this Stage 0 document.

## 6. Key provisioning and process boundaries

On a trusted deployment host, generate an Ed25519 key pair outside Git, store
the PKCS#8 private key in an ACL-protected external secret location readable
only by the broker/trusted parent identity, and export the matching public SPKI
PEM into the reviewed trust-store change. Verify the public-key fingerprint
out-of-band. The private key and its path are never committed, logged,
serialized, placed in graph state, passed to the Research Agent, or inherited
by MCP children. The parent/broker receives the path only from trusted
deployment configuration, never from a request or model output.

## 7. Error categories and leakage rules

At minimum, implementations use these stable categories:

- `authorization_key_unavailable`
- `broker_unavailable`
- `invalid_broker_request`
- `authorization_denied`
- `transport_error`
- `tool_execution_error`

Additional categories must be similarly non-sensitive. Logs and graph state
may contain category, phase, bounded tool name, authoritative run ID, and
correlation ID where operationally necessary. They must not contain raw
exceptions, signed contexts, signatures, private-key objects or contents, key
paths, server command lines, broker endpoints, credentials, or arbitrary
transport payloads. Exception chaining and serialized result objects must be
sanitized at gateway, broker-client, graph-node, CLI, and Phase 3 manifest
boundaries.

## 8. Child environment and MCP transport

For production calls, the gateway supplies exactly one application entry:
`MCP_AUTHORIZATION_CONTEXT`. The MCP SDK may add only its documented safe
platform defaults. No `AUTH_TOKEN`, `AUTH_SECRET`, signing-key path/material,
Groq or LangSmith credentials, arbitrary parent variables, pipeline security
configuration, caller environment entries, broker endpoint, or server command
details may reach the child. The context is never an MCP tool argument.

Fixture transport is a separate, fixed route with a separate fixed evidence
allowlist. Fixture inputs cannot select production descriptors, production
scripts, broker operations, or production environment entries.

## 9. Phase 3 isolation

Fixture-only Phase 3 execution uses a dedicated fixture harness/gateway that
does not construct the production broker, load the production signing key, or
call production registry routes. It may issue only fixture evidence variables
through the fixed fixture transport. The fixture harness must reject production
tool names, production descriptors, broker requests, and arbitrary environment
maps. Production pipeline tests and fixture tests are separate entry points;
fixture success must never be evidence of production authorization enforcement.

## 10. Security invariants and acceptance criteria

The implementation is acceptable only when tests demonstrate all of the
following:

1. No private key, issuer, broker client, broker endpoint, or signing callback
   is reachable from Research Agent code, state, callbacks, results, logs, or
   exceptions.
2. The Research Agent API returns structured requests only; it cannot receive
   or invoke a gateway or broker capability.
3. Only immutable registry-approved tools can be executed; fabricated
   descriptors, audiences, paths, or callers fail closed.
4. Every production MCP request receives exactly one server-specific signed
   context, generated by the broker with internal time and nonce values.
5. Production authorization cannot be disabled by Config A, B, or C.
6. Missing or mismatched run IDs are rejected; plan-provided IDs cannot control
   security accounting, budgets, metrics, or signed claims.
7. The same authoritative run ID appears in pipeline state, metrics, gateway
   validation, broker claims, and CLI results.
8. Production child inspection proves only the authorization context plus SDK
   defaults are present and all listed secrets/configuration are absent.
9. MCP `isError` responses and authorization denials cannot become successful
   tool results.
10. Fixture execution cannot enter production transport or broker operations.

## 11. Unresolved design decisions before implementation

- Windows named-pipe ACL and broker identity details versus inherited-handle
  lifecycle and restart semantics.
- Exact request/argument size limits and correlation-ID format.
- Broker process lifetime, crash recovery, and key-memory zeroization strategy
  within the guarantees of the deployed Python/runtime platform.
- The final production public key and reviewed trust-store rotation schedule.
- Whether parent orchestration executes requests synchronously or queues them;
  either choice must preserve one-use correlation IDs and authoritative run IDs.

