# Agent Authority Inspector 2.0.0

`v2.0.0` · MIT · Python 3.10+ · macOS / Linux · PyYAML

## 中文

三种工具入口，同一套放权验收。保留本地 stdio MCP，新增远程 Streamable HTTP 录包代理和普通 Python 工具包装。沿用 `inspector init`、`inspector matrix`、独立快照和四态报告。

从源码根目录运行 `python -m pip install .`。按 [README](README.md) 复放简报案例，或一键运行 Python、HTTP 两个离线示例。两者都实测了后台多写、修复、直接越权、受限空集及越权与缺证并存。

只做执行后核验。录包不会自动发现全部出口，也无法撤回操作。远端实际效果需要独立回执。请勿公开原始录包。

[接入清单](docs/onboarding-checklist.md) · [首发实测](docs/launch-post-zh.md) · [已知边界](docs/known-limitations.md) · [反馈模板](.github/ISSUE_TEMPLATE/feedback.md)

## English

Version 2.0.0 adds Python function recording and a loopback proxy for Streamable HTTP MCP. Existing stdio commands, policies, snapshots and reports continue to work. The two [local examples](README.en.md) exercise all four verdicts. A confirmed violation still blocks approval when other evidence is missing.

Install with `python -m pip install .` from the source checkout. Verification runs after execution. It cannot discover every channel or undo actions. Obtain independent receipts for remote effects and keep traces private.

[Launch article](docs/launch-post-en.md) · [Changelog](CHANGELOG.md)

---

## 发布前自查 / Maintainer checklist

- [ ] 仅用审定的 2.0.0 目录建仓，核对 MIT、版本、目标仓库和可见性。不要包含历史包或验收目录。
- [ ] SHA-256 与 Git 索引逐项一致，录包夹具完整，无凭据、本机路径、私密账本和内部实验脚本。
- [ ] 在独立环境安装，运行全套测试、两版 README、两种新入口、四色矩阵与旧版 CI。
- [ ] 负责人最终批准后才推送。核实远端工作流结果与提交，使用正式标签 `v2.0.0`。发布页面的相对链接应改为该标签下的地址。
