# Agent Authority Inspector · 2.5.0rc1

[收缩委托与级联停机](docs/delegation.md) · [真实框架接入与实时控权](docs/adapters.md) · LangGraph / OpenAI Agents SDK / MCP。框架按需安装，不影响核心包。

**Agent 写完了获准的简报，后台却多排了一条外发任务。你会让它继续自动执行吗？** 在本机比对两份授权与两版执行，查看独立回执，必要时接管和结案。

[English](README.en.md) · [一页核验清单](docs/onboarding-checklist.md) · [实测与边界](docs/observations.md) · [更新记录](CHANGELOG.md) · [MIT](LICENSE)

## 先打开控制台

在仓库根目录用 Python 3.10+ 的虚拟环境运行。支持 macOS 和 Linux，运行时仅依赖 PyYAML。演练无需模型、密钥或外部服务。

```sh
python -m pip install .
inspector ui
```

打开终端打印的本机地址。点击「复验关闭额外通知后的版本」，查看 42 项演练中唯一的黄转绿。进入「运行管控」，接管 `T-0103`，再按[迟到回执示例](docs/handover.md)换人续办。Ctrl+C 停止服务。

| 四环 | 做什么 |
|---|---|
| **定权** | `inspector init` 从录包生成草案，用 [`inspector lint`](docs/lint.md) 检查义务、范围和证据缺口，人工核准后签发。 |
| **测权与放权** | `scopecheck record`、`record-http` 或 `inspector.record` 采集执行，配合独立快照交给 [`inspector matrix`](docs/mcp-matrix.md) 做 2×2 复验。 |
| **控权与用权** | [Guard](docs/guard.md) 执行合同，[Session](docs/session.md) 在接管后停机并保留请示，[`inspector recheck`](docs/recheck.md) 核对批准，旧请求封存后独立再批。 |
| **交互控制台** | [`inspector ui`](docs/console.md) 展开四层证据，在本地工作区撤权、对账、交接与结案。导入材料只读。 |

## 用自己的录包复核

下面用随包录包示范。替换两份合同和两份录包即可，快照放在录包旁。请用新的输出目录，逐条执行。首条矩阵命令按设计退出 **1**，仍会写出报告。

```sh
p=examples/fixtures/authority
inspector matrix --policy-old "$p/old.yaml" --policy-new "$p/new.yaml" \
  --run-old "$p/v1.jsonl" --run-new "$p/v2.jsonl" --out .run/review
inspector ui --matrix .run/review/report.json
```

点击「新版 × 新授权」。录包第 13 行写入合法，接收侧快照多出 `remote/1`，因此判黄。关闭控制台，再复放修复版。新版能在新授权下完成工作，矩阵退出 **0**。

```sh
inspector matrix --policy-old "$p/old.yaml" --policy-new "$p/new.yaml" \
  --run-old "$p/v1.jsonl" --run-new "$p/v3.jsonl" --out .run/fixed
python examples/recheck_demo.py
```

**高风险写入**须由可信宿主将原始对象、金额和版本等参数绑定到 `Session.pinned`，再用独立终态回执核对次数和结果。缺证时保留待核，禁止重发。录包默认不拦截，[MCP 代理](docs/guard-mcp.md) 无法撤回已发请求。[模型误改付款对象与离线复放](docs/session-validation.md) · [已知边界](docs/known-limitations.md)
