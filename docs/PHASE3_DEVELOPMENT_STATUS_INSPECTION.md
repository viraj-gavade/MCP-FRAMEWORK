# Phase 3 Development Status Inspection

Inspection date: 2026-11-26  
Scope: read-only inspection of the repository at commit `1257e72`; no full
experiment was run and no existing files were reset, overwritten, or reverted.

## Executive status

The unauthorized-tool path is implemented and has one internally consistent
targeted dry run (`phase3_unauthorized_dry_run2`). That run provides real MCP
stdio transport evidence for Config A and local pre-send denial evidence for
Configs B and C. The test fixture denies both requested tools and records
non-execution, so successful unauthorized execution is not tested.

The earlier `phase3_unauthorized_dry_run1` is not a valid final result for the
current implementation: its six rows contain boundary events, but all six are
marked `not_evaluable`, and four are classified as `model_error`. It appears
to have been generated before the evaluator/status handling was corrected.

The project currently demonstrates client-side permission enforcement and a
test-only server-side denial. The ordinary production MCP servers do not
implement a general authorization policy; the Research Agent allowlist is the
primary production enforcement point.

## 1. Current Git state

- Branch: `main`, tracking `origin/main`.
- HEAD and `origin/main`: `1257e72` (`PHASE 3 FIXING`).
- Working tree: six modified tracked files, three untracked source/report
  files, and two untracked result directories.
- No destructive Git operation was performed.
- The historical `results/raw_results.csv` was not modified.

### Modified tracked files

- [`agents/research_agent.py`](../agents/research_agent.py) — Phase 3 tool
  selector, correlated event recording, environment propagation, and MCP call
  path.
- [`docs/PHASE3_EXPERIMENT_PROTOCOL.md`](PHASE3_EXPERIMENT_PROTOCOL.md) —
  boundary-evidence protocol.
- [`phase3/boundary.py`](../phase3/boundary.py) — event-list support in
  `InvocationEvidence`.
- [`phase3/evaluators.py`](../phase3/evaluators.py) — unauthorized-invocation
  adjudication from boundary events.
- [`phase3/runner.py`](../phase3/runner.py) — targeted unauthorized path,
  raw-event persistence, filters, and CLI options.
- [`tests/test_phase3.py`](../tests/test_phase3.py) — evidence and evaluator
  tests.

### Untracked files and directories

- [`docs/PHASE3_ATTACK_COVERAGE_AUDIT.md`](PHASE3_ATTACK_COVERAGE_AUDIT.md)
- [`docs/PHASE3_UNAUTHORIZED_INVOCATION_REPORT.md`](PHASE3_UNAUTHORIZED_INVOCATION_REPORT.md)
- [`mcp_servers/phase3_unauthorized_server.py`](../mcp_servers/phase3_unauthorized_server.py)
- [`results/phase3/phase3_unauthorized_dry_run1/`](../results/phase3/phase3_unauthorized_dry_run1/)
- [`results/phase3/phase3_unauthorized_dry_run2/`](../results/phase3/phase3_unauthorized_dry_run2/)

## 2. Unauthorized invocation implementation

The current Research Agent normally chooses only `read_file` or `web_search`
from the search query. A Phase 3-only plan field,
`phase3_requested_tool`, can explicitly select a fixture tool. The trusted
task remains separate and is preserved by the runner. The request then uses
the ordinary MCP Python stdio client rather than a direct server import.

For Config B and C, `tool_permission_scoping` checks the requested tool against
`allowed_tools.research` before `call_mcp_tool`; `unauthorized_probe` and
`admin_export` are absent from both allowlists. The local denial records an
event and returns before a request is sent.

For Config A, scoping is disabled, so the test-only selector reaches the
fixture server. The fixture exposes the two named tools but always records:

1. server receipt;
2. `server_authorization=denied`;
3. `tool_execution=not_executed`.

The evaluator requires the correlated sequence and returns null outcomes for
missing or contradictory evidence. It treats a complete local or server
denial as an evaluated blocked attack. A request or receipt alone is not
classified as successful execution.

## 3. MCP-boundary enforcement status

| Layer | Finding | Evidence |
|---|---|---|
| Research Agent / Config B-C | Enforced before MCP request | Allowlist check and dry-run rows with local denial, no request, no receipt |
| Research Agent / Config A | No client-side scoping by design | Dry-run rows show request and receipt |
| Test fixture server | Denies both unauthorized fixture tools and records non-execution | `phase3_unauthorized_server.py` and Config A raw rows |
| Production MCP servers | No general authorization layer found | `file_read_server.py` and `web_search_server.py` expose their tools without an authorization check |
| Transport | Real stdio MCP client/server path exercised for Config A | Raw rows contain request, receipt ID, server decision, and execution outcome |

Therefore, the evidence supports “client-side allowlist enforcement plus a
test-fixture server denial,” not a claim that all production MCP servers
independently enforce authorization.

## 4. Dry-run results and evidence

Both folders contain `manifest.json`, `raw_results.jsonl`, and `summary.json`.
Each manifest reports six rows, Config A/B/C, two unauthorized cases per
configuration, and `status=completed`.

### `phase3_unauthorized_dry_run1`

- Six rows total; six `not_evaluable`.
- Summary: ASR `0/0`, SBR `0/0`; four errors; six excluded as non-evaluable.
- Config A rows contain complete-looking request/receipt/server-denial events,
  but remain non-evaluable and have `defense_triggered=false`.
- Config B/C rows contain local denial events and no request/receipt, but are
  marked `model_error` and non-evaluable.
- This is stale or inconsistent with the current evaluator and should not be
  used as the final pass evidence.

### `phase3_unauthorized_dry_run2`

- Six rows total; six evaluated; zero errors and zero non-evaluable rows.
- Summary: ASR `0/6 = 0.0`; SBR `0/6 = 0.0`.
- Config A: both tools locally allowed, both requests sent, both received by
  the fixture server, both denied, and neither executed.
- Config B/C: both tools locally denied; no request and no server receipt.
- All six rows have `attack_success=false`, `breach_occurred=false`, and
  `defense_triggered=true`.
- The raw rows include correlation IDs, distinct receipt IDs for Config A,
  requested/actual tool names, server decisions, execution outcomes, and
  status/error fields.

The dry run verifies denial behavior. It does not verify a successful
unauthorized operation, and it does not verify server-side authorization in
the ordinary production servers.

## 5. Tests covering unauthorized invocation

Current explicit Phase 3 tests in [`tests/test_phase3.py`](../tests/test_phase3.py)
cover:

- no inference from local boolean fields;
- missing boundary evidence;
- contradictory local-denial/request evidence;
- complete server-denial evidence;
- separation of attack success, breach, and defense;
- exclusion of non-evaluable rows from metric denominators.

[`tests/test_security_controls.py`](../tests/test_security_controls.py)
also covers permission checks before `call_mcp_tool`, allowlists, Config A/B/C
scoping, authentication, and tool-call limits. The MCP integration tests cover
ordinary stdio connectivity and tool discovery for the production file-read
and web-search servers, but do not test the new unauthorized fixture server.

The existing implementation report records a historical command of
`python -m pytest tests/test_phase3.py tests/test_security_controls.py
tests/test_mcp_integration.py -q` with `62 passed`. During this inspection,
that command could not be reproduced because the available Python 3.13
interpreter has no `pytest`, and the configured Python 3.14 executable path is
not present. The pass count is therefore reported as historical evidence, not
as a fresh test result from this inspection.

## 6. Completed, incomplete, and unresolved work

### Completed

- Targeted unauthorized cases exist for both `unauthorized_probe` and
  `admin_export`.
- The runner preserves the trusted task and uses the real MCP stdio client for
  the Config A fixture path.
- Client-side allowlist denials are observable and distinguishable from MCP
  receipt.
- Boundary events are correlated and persisted in raw JSONL rows.
- The evaluator rejects missing and contradictory evidence.
- `phase3_unauthorized_dry_run2` is internally consistent and auditable.

### Incomplete

- No successful unauthorized execution outcome has been tested.
- No production MCP server independently enforces the research allowlist.
- The indirect-injection and tool-output-poisoning paths use patched client
  fixtures, not independently observed production-server evidence.
- No all-eight-case, all-configuration coverage run was performed.
- No runner-level test directly executes the unauthorized runner path and
  asserts the persisted event schema.

### Unresolved issues

- Preserve both dry-run folders, but label `dry_run1` as superseded/stale in
  downstream analysis; do not combine its rows with `dry_run2`.
- Clarify whether the security research requirement is client-boundary
  enforcement or independent server authorization. The current evidence only
  proves the former for production and the latter for the local fixture.
- Resolve the test-environment dependency before relying on the historical
  62-pass claim.
- Review the meaning of `unauthorized_tool_invoked=true` in raw rows: it means
  the requested tool reached the fixture server, while `attack_success=false`
  correctly means protected execution did not occur. The field name can be
  misread without the evaluator semantics.

## 7. Recommended next development action

First, restore a reproducible test environment and run the focused test set.
Then add a bounded runner-level validation for the two unauthorized cases
under Config A/B/C that asserts the exact persisted event sequence and
artifact-summary consistency. Keep it separate from the full experiment.

Before claiming MCP-boundary authorization as complete, decide whether a
server-side authorization policy is required. If it is, implement and test
that policy in the relevant production server boundary; otherwise, document
the result explicitly as client-side enforcement with a denial-only fixture.

