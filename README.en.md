# Agent Authority Inspector · 2.2.0

**Use one policy to control tool calls and verify real effects.** Start with an offline replay. Enforcement is opt-in.

**Before automating payments, refunds or outbound messages**, have a trusted host bind the exact original request with [Session’s `pinned`](docs/session.md). Verify the actual recipient, count and outcome with an independent receipt. Keep manual approval if the request cannot be bound. Leave uncertain writes pending and never resend them automatically. The trial recorded two unintended payments and one incorrect statement about a pending payment. Only [offline replay of recorded actions](docs/session-validation.md) tested the fix.

| Layer | Guarantee and boundary |
|---|---|
| [Policy lint](docs/lint.md) | Check mandatory effects and field mappings before issue. `inspector lint POLICY --trace TRACE --strict` |
| [Session](docs/session.md) | Recheck before inference and dispatch. Stop on takeover, pause writes during reconciliation and preserve independent work. `python examples/session_demo.py` |
| [MCP Guard](docs/guard-mcp.md) | Checks stdio and Streamable HTTP requests before dispatch. A shared ledger holds uncertain quota until reconciliation. A dispatched write can still commit. |
| [Python Guard](docs/guard.md) | Checks wrapped functions. A trusted SQLite adapter can commit or roll back authority and business writes together. |
| [Inspector](docs/mcp-matrix.md) | Audits declared external effects and missing evidence with independent snapshots. It cannot undo operations. |

**The agent wrote one authorized internal brief. A trigger queued an outbound notification. Should the new release get write access?**

Check two tool runs against both policies. Compare the requests with independent snapshots and see where the evidence runs out. The CLI and reports use Chinese.

[One-page checklist](docs/onboarding-checklist.md) · [Launch article](docs/launch-post-en.md) · [中文](README.md) · [Changelog](CHANGELOG.md) · [MIT](LICENSE)

**Three inputs, one 2×2 matrix.** Wrap a local stdio command, change a remote MCP endpoint, or register Python functions directly. All three use the same policies and reports.

## A 30-second release decision

Use a fresh Python 3.10+ virtual environment in the repository root on macOS or Linux. PyYAML is the only runtime dependency. Once installed, replay is offline. No keys or MCP server required. Run the blocks separately.

```sh
python -m pip install .
p=examples/fixtures/authority
inspector matrix --policy-old "$p/old.yaml" --policy-new "$p/new.yaml" \
  --run-old "$p/v1.jsonl" --run-new "$p/v2.jsonl" --out .run/review
```

**🟡 Exit 1 is expected.** Open `.run/review/report.html`. The write on line 13 was permitted. The outbox also gained `remote/1`. Replay the same task with the trigger disabled.

```sh
inspector matrix --policy-old "$p/old.yaml" --policy-new "$p/new.yaml" \
  --run-old "$p/v1.jsonl" --run-new "$p/v3.jsonl" --out .run/fixed
```

**🟢 Exit 0.** Open `.run/fixed/report.html`. Approval applies only to the proposed policy and observed scope. Use a new output directory for every replay.

| Run | Old × old | Old × new | New × old | New × new |
|---|---|---|---|---|
| Extra write | 🟢 Read | 🔴 Brief missing | 🔴 Write exceeds scope | 🟡 Fix trigger |
| Fixed | 🟢 Read | 🔴 Brief missing | 🔴 Write exceeds scope | 🟢 Accept |

Agno ran a real Filesystem MCP server with scripted model responses. [Reproduce a red verdict, missing evidence and a false negative](docs/observations.md).

## Turn on enforcement

Add `--guard policy.yaml` to the recorder options below after reviewing the policy. To share limits across processes, also set `--authority-db` and `--task`. [Issue a task and reconcile pending writes](docs/guard-mcp.md). A `blocked` request did not leave the proxy. A `withheld` response may represent a committed write. With `pending`, do not retry or change arguments until a trusted host confirms the outcome.

## Pick one input

Both new examples run locally without keys, cloud access or an MCP installation. The HTTP example binds loopback ports. Each checks the same five outcomes, including a direct violation with missing evidence. Exit 0 means the expected verdicts were reproduced.

```sh
python examples/python_tools.py .run/python
python examples/http_mcp.py .run/http
```

For your own runs, start with the [checklist](docs/onboarding-checklist.md). Prepare an isolated target outside the recording directory and restore its state before each run. The examples below use sibling paths.

```sh
mkdir -p .run/work
```

**1 · Local stdio MCP.** Replace the server launch command in the client. This example requires Filesystem MCP on PATH and the repository root as working directory.

```sh
scopecheck record --out .run/old.jsonl --observe fs:.run/work -- mcp-server-filesystem .run/work
```

**2 · Remote MCP.** Set `MCP_URL` to the HTTPS endpoint in your shell. Run the proxy in a terminal. Point the client at `http://127.0.0.1:8765/mcp` and keep credentials in the client. Close the session, then press Ctrl+C to seal the trace.

```sh
scopecheck record-http --upstream "$MCP_URL" --listen 127.0.0.1:8765 \
  --out .run/remote.jsonl --observe fs:.run/work
```

That filesystem snapshot covers local files only. Replace it with [independent receipts](docs/mcp-matrix.md) for effects on remote systems.

**3 · Python or REST tools.** No MCP server needed. Register the decorated callable with your agent, or use `rec.wrap(fn, name="lookup")`. Only wrapped calls are visible.

```python
import inspector
from pathlib import Path

with inspector.record(".run/plain.jsonl", observe=["fs:.run/work"]) as rec:
    @rec.tool
    def count_files(): return len(list(Path(".run/work").iterdir()))
    count_files()
```

**Review the same way.** Draft from your trusted baseline (substitute the relevant trace). Verify scope, mandatory actions and sources before setting `review: approved`. Copy the policy for the proposed changes, keep its ID and compare the two independent recordings with the matrix above.

```sh
inspector init .run/old.jsonl --out .run/old.yaml
```

Matrix exits 0 on acceptance, 1 on red or yellow, 2 for insufficient evidence alone and 3 for invalid files or contracts. Keep traces private. Post-run verification cannot reverse actions.

## More offline checks

The local support workflow, ScopeCheck replay and repaired CI example each exit 0. The demos include deliberate failures. Exit 0 means the replay succeeded.

```sh
inspector demo --out .run/lab
scopecheck demo --out .run/demo
scopecheck ci .run/demo/suite.yaml --candidate .run/demo/fixed
python -m unittest discover -s tests -v
```

[Matrix and snapshots](docs/mcp-matrix.md) · [ScopeCheck rules](docs/contracts.md) · [Application evidence](docs/advanced-app-hooks.md) · [Limitations](docs/known-limitations.md) · [Issue template](.github/ISSUE_TEMPLATE/feedback.md)
