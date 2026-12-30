# Changelog

## 2.5.0rc1 · Delegated authority

- Limit child tools, targets and call counts. Charge ancestor budgets atomically and stop a subtree from the local console.
- Embed guarded nodes in a custom LangGraph graph or bind native SDK handoffs to pre-issued child grants. Verify pending receipts separately for each task.
- Prepare local wheel and source distributions. Publishing requires an explicit stable tag and manual workflow dispatch.

## 2.4.0 · Framework adapters and live controls

- Connect standard LangGraph tool loops and single-agent OpenAI Agents SDK runs to Guard, Session and recording. Both frameworks are optional.
- Inspect a live task, stop future calls and verify late receipts from the local console. Both MCP transports can report to the same workspace.
- Framework calls are serial and non-streaming. Bind high-risk arguments at the host and check independent receipts before settling requests already sent.

## 2.3.0 · Local console and approval rechecks

- Review a 2×2 matrix or a 42-case exercise in the [local console](docs/console.md). Imported material is read-only.
- Revoke or take over a local task, [resume a handover](docs/handover.md), and reconcile late receipts without restoring the original authority.
- [Recheck approvals](docs/recheck.md) at execution time. A cooperating receiver can fence a delayed request before registration and allow a fresh, independently approved attempt.
- The core still requires only PyYAML. Existing CLI workflows remain available.

## 2.2.0 · Session and contract lint

- Keep a callable SQLite authorizer through Guard's transaction cleanup on Python 3.10.
- Use [Session](docs/session.md) for turn checks, handover, pending holds and minimal escalation requests. The host supplies task obligations and trusted read-only tool names.
- Run [inspector lint](docs/lint.md) before issuing a contract. Check declared requirements, conflicts and optional recorded field shapes. No added runtime dependencies.
- For high-risk writes, bind exact parameters from a trusted original request with `Session(..., pinned=...)` and verify the outcome independently. [Trial and offline replay](docs/session-validation.md) document two unintended payments and one incorrect claim about a pending outcome.

## 2.1.0rc1 · Inspector + Guard

- Opt into [Python Guard](docs/guard.md) or [stdio / Streamable HTTP enforcement](docs/guard-mcp.md) with the existing policy. Recording alone remains passive.
- Issue a task, revoke authority or take over. Share a local reservation ledger across proxies. Distinguish blocked requests from withheld responses. A trusted verifier can confirm a write, restore unused quota or authorize an exact idempotent replay.
- Inspect uncertain outcomes separately from confirmed success. Verify real effects independently, including background writes. Only a cooperating SQLite tool can share the authorization transaction.
- Python 3.10+, PyYAML only. This is a candidate for review. Stop older proxies before upgrading a shared ledger. Previously spent counters stay spent.

## 2.0.0 · Agent Authority Inspector

- One `inspector init` and `inspector matrix` workflow for local stdio MCP, remote Streamable HTTP MCP and Python tools. Existing stdio CLI and contracts remain supported.
- `inspector.record` wraps sync and async callables. `scopecheck record-http` forwards JSON and SSE through a loopback endpoint. Both accept named snapshots and use the existing four verdicts.
- Run [the two local examples](README.en.md) against the same policies. They use a local file and a SQLite trigger. No new runtime dependencies.

## 2.0.0rc1 · Agent Authority Inspector

First public release candidate. Install from a checkout with `python -m pip install .`. Python 3.10+ on macOS or Linux. MIT.

- Compare two MCP runs against both the existing and proposed policies with `inspector matrix`. Inspect requests, authority, denials and external effects in local HTML, Markdown and JSON reports.
- Use `inspector init` for a review-required policy draft. Support multiple trace-bound snapshot sources, visibility checks and evidence linking an automation event to its triggering request.
- Replay the Agno / Filesystem example and a deterministic support workflow offline. See the [checklist](docs/onboarding-checklist.md) and [limitations](docs/known-limitations.md).
- Keep the `scopecheck` CLI and its original version identifier. Existing recordings remain usable. For promotion decisions, review the new contract and provide visibility metadata for independent sources. The legacy public demo normalizes temporary directory names and summarizes usage.

## 1.0.0rc1 · ScopeCheck

Local stdio recording, contract-free changes, policy checks, filesystem / Git / SQLite snapshots, CI suites and an offline regression demo. This was the predecessor release candidate.
