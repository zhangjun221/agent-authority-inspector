# Agent Authority Inspector 2.1.0rc1

**本地候选 · Local candidate** · MIT · Python 3.10+ · PyYAML

## 中文

同一份授权合同现在既能在调用前检查，也能在执行后独立验收。录包默认保持被动。通过 [Python Guard](docs/guard.md) 或 [MCP Guard](docs/guard-mcp.md) 启用控权。代理能阻断尚未转发的请求，已转发的写入仍可能提交。共享额度遇到不确定结果时保持待核，受信主机凭最终回执对账。只有同一 SQLite 事务内的写入可以与授权一起回滚。

在源码根目录运行 `python -m pip install .`，按 [README](README.md) 离线复放。升级前停止旧代理，保护授权库。历史消费不会自动释放。后台触发器仍需独立核验。[接入清单](docs/onboarding-checklist.md) · [已知边界](docs/known-limitations.md)

## English

Use the same contract for runtime controls and independent verification. Recording remains passive by default. The MCP proxy blocks requests before dispatch and holds uncertain quota for a trusted verifier. Only a cooperating SQLite adapter can share the business transaction. Inspector checks declared effects independently. A dispatched operation can outlive a revocation.

Install with `python -m pip install .` and follow the [offline quickstart](README.en.md). Stop old proxies before upgrading. Existing counts remain spent. Never publish raw traces, credentials or ledgers. [Changelog](CHANGELOG.md)

## 发布前核对 / Before release

- [ ] 对照候选提交、版本、归档校验值和干净安装记录。Verify the commit, version, checksums and clean install.
- [ ] 复核三层边界、测试和已知限制。Review all three layers, tests and known limitations.
- [ ] 确认分支、目标仓库和授权后再合并、打标或发布。Obtain approval before merging, tagging or publishing.
