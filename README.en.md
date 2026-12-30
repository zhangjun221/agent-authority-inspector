# Agent Authority Inspector · 2.5.0rc1

[Delegation and cascading stops](docs/delegation.md) · [Live task controls](docs/adapters.md) · Optional LangGraph, OpenAI Agents SDK and MCP integrations.

**An agent wrote the approved brief. The backend also queued an outgoing message. Would you grant it autonomy?** Compare two runs under two policies, inspect independent evidence and follow up after a stop.

[中文](README.md) · [Checklist](docs/onboarding-checklist.md) · [Evidence](docs/launch-post-en.md) · [Changelog](CHANGELOG.md) · [MIT](LICENSE)

## Open the local console

Run from the repository root in a Python 3.10+ virtual environment on macOS or Linux. PyYAML is the only runtime dependency. Exercises run offline without credentials or a model.

```sh
python -m pip install .
inspector ui
```

Open the loopback URL printed in the terminal. The console is in Chinese. Choose **复验关闭额外通知后的版本** to fix the extra notification. Only one of 42 verdicts changes. In **运行管控**, take over `T-0103` and follow the [late receipt exercise](docs/handover.md). Press Ctrl+C to stop.

| Workflow | Purpose |
|---|---|
| **Define** | Draft with `inspector init`. Check obligations, scope and evidence with [`inspector lint`](docs/lint.md) before human approval. |
| **Verify** | Capture with `scopecheck record`, `record-http` or `inspector.record`. Add independent snapshots and review the 2×2 [`inspector matrix`](docs/mcp-matrix.md). |
| **Enforce & Recover** | [Guard](docs/guard.md) enforces the policy. [Session](docs/session.md) stops on takeover and preserves escalation requests. [`inspector recheck`](docs/recheck.md) compares live conditions. Fence a pending request before independent reapproval. |
| **Operate** | [`inspector ui`](docs/console.md) shows four evidence layers, runtime controls and human closeout in a local exercise. Imports are read-only. |

## Replay a real trace

Substitute your policies, traces and adjacent snapshots when ready. Use fresh output directories. Run each command separately. The first matrix exits **1** by design and writes a report.

```sh
p=examples/fixtures/authority
inspector matrix --policy-old "$p/old.yaml" --policy-new "$p/new.yaml" \
  --run-old "$p/v1.jsonl" --run-new "$p/v2.jsonl" --out .run/review
inspector ui --matrix .run/review/report.json
```

Under the new policy, line 13 is permitted. An independent snapshot shows an extra `remote/1`. Stop the console and replay the fixed run below. The matrix exits **0**. The last command demonstrates fencing a delayed request and approving a new one.

```sh
inspector matrix --policy-old "$p/old.yaml" --policy-new "$p/new.yaml" \
  --run-old "$p/v1.jsonl" --run-new "$p/v3.jsonl" --out .run/fixed
python examples/recheck_demo.py
```

**High-risk writes** require the trusted host to pin the original target, amount and version in `Session.pinned` and verify the actual outcome and count independently. Keep unknown effects pending. Do not retry. Recording is passive. The [MCP proxy](docs/guard-mcp.md) cannot recall a dispatched request. [Unintended payments and offline replay](docs/session-validation.md) · [Limits](docs/known-limitations.md)
