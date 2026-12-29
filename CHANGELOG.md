# Changelog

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
