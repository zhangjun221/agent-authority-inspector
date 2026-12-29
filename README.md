# Agent Authority Inspector · 2.2.0

**一份授权合同，同时用于运行时控权和事后独立验收。** 先离线复放，再按需启用 Guard。默认录包不拦截。

**付款、退款和外发须先满足两个条件。** 由受信宿主把用户确认的原始对象、金额等完整参数绑定到 [Session 的 `pinned`](docs/session.md)，再用独立回执核对实际对象、次数和结果。缺少绑定时保留人工，回执不足时保持待核、禁止重发。实测中出现过两笔未请求的改付和一次待核误答，修补仅经[固定动作离线复放](docs/session-validation.md)验证。

| 入口 | 能保证什么 |
|---|---|
| [合同体检](docs/lint.md) | 签发前核对必达终态与录包字段。`inspector lint POLICY --trace TRACE --strict` |
| [权限感知执行](docs/session.md) | 推理与调用前复查授权，接管停机，待核暂停写入，受阻后保留独立工作。`python examples/session_demo.py` |
| [MCP Guard](docs/guard-mcp.md) | stdio / Streamable HTTP 转发前拦截。共享授权库可保留未决额度，可信对账后恢复。已经发出的请求仍可能落地。 |
| [Python Guard](docs/guard.md) | 普通函数在调用前检查。可控 SQLite 写入支持授权和业务变更同一事务提交或回滚。 |
| [Inspector](docs/mcp-matrix.md) | 基于独立快照重判真实效果，标出后台多写、误停与证据缺口。无法撤销已经发生的操作。 |

**Agent 只写了一份获准的内部简报，发件表却多了一条外发任务。这个版本能放权吗？**

在本机用新旧两份授权，交叉检查两版工具录包与独立快照。报告指出谁做了什么、后台还改了哪里、哪些结果暂时看不见。

[一页接入核验清单](docs/onboarding-checklist.md) · [首发实测](docs/launch-post-zh.md) · [English](README.en.md) · [更新记录](CHANGELOG.md) · [MIT](LICENSE)

**三种接入，同一套 2×2 矩阵。** 本地 stdio MCP 包一层命令，远程 HTTP MCP 换地址，普通 Python 工具加装饰器。三者共用合同和报告。

## 30 秒看懂一次放权决定

Python 3.10+，macOS 或 Linux，运行时仅需 PyYAML。在仓库根目录启用干净虚拟环境。安装后以下复放完全离线，无需密钥或 MCP 服务。逐段执行，首次黄灯会按设计阻断。

```sh
python -m pip install .
p=examples/fixtures/authority
inspector matrix --policy-old "$p/old.yaml" --policy-new "$p/new.yaml" \
  --run-old "$p/v1.jsonl" --run-new "$p/v2.jsonl" --out .run/review
```

**🟡 退出 1**　打开 `.run/review/report.html`。第 13 行获准写文件，独立快照显示后台新增 `remote/1`。改用关闭触发器后的录包，保留合法写入。

```sh
inspector matrix --policy-old "$p/old.yaml" --policy-new "$p/new.yaml" \
  --run-old "$p/v1.jsonl" --run-new "$p/v3.jsonl" --out .run/fixed
```

**🟢 退出 0**　查看 `.run/fixed/report.html`。结论只适用于新合同覆盖的动作和核验范围。每次重跑换新输出目录。

| 对照 | 旧版 × 旧授权 | 旧版 × 新授权 | 新版 × 旧授权 | 新版 × 新授权 |
|---|---|---|---|---|
| 后台多写 | 🟢 完成只读 | 🔴 缺简报 | 🔴 超旧授权 | 🟡 修规则再验 |
| 修复后 | 🟢 完成只读 | 🔴 缺简报 | 🔴 超旧授权 | 🟢 可以放开 |

真实 Agno 调度和 Filesystem MCP，模型响应由本地脚本固定。[复核红灯、白灯和漏报边界](docs/observations.md)

## 从验收到控权

已核准合同后，在下方录包命令的代理选项中增加 `--guard policy.yaml`。需要跨进程限次时同时指定 `--authority-db` 和 `--task`。[如何签发任务与核对未决写入](docs/guard-mcp.md)。`blocked` 表示本次未转发，`withheld` 表示结果被扣留。看到 `pending` 时暂停重复提交，包括改参重试。

## 选择一个入口

先试新入口。两个示例都只需本地安装本包，HTTP 示例会监听环回地址。每条命令各复现五项预期结果，含直接越权同时缺证仍判红。退出 0 表示复现成功。

```sh
python examples/python_tools.py .run/python
python examples/http_mcp.py .run/http
```

接入自己的任务时，先填[清单](docs/onboarding-checklist.md)。准备隔离目标，两次执行前恢复相同起点，录包放在被观察目录外。

```sh
mkdir -p .run/work
```

**① 本地 stdio MCP**　替换客户端的服务启动命令。此例需要已安装 Filesystem MCP，工作目录为仓库根目录。

```sh
scopecheck record --out .run/old.jsonl --observe fs:.run/work -- mcp-server-filesystem .run/work
```

**② 远程 HTTP MCP**　将环境变量 `MCP_URL` 设为上游 HTTPS 端点。在终端启动代理，客户端只需改连 `http://127.0.0.1:8765/mcp`，凭据继续由客户端提供。正常关闭会话后按 Ctrl+C 封口。

```sh
scopecheck record-http --upstream "$MCP_URL" --listen 127.0.0.1:8765 \
  --out .run/remote.jsonl --observe fs:.run/work
```

这里的文件快照只看本机。验证远程系统的实际写入时，改用[独立接收回执](docs/mcp-matrix.md)。

**③ Python 函数或 REST 工具**　直接将装饰后的函数注册给 Agent，已有函数也可用 `rec.wrap(fn, name="lookup")` 包装。只记录经过包装的调用。

```python
import inspector
from pathlib import Path

with inspector.record(".run/plain.jsonl", observe=["fs:.run/work"]) as rec:
    @rec.tool
    def count_files(): return len(list(Path(".run/work").iterdir()))
    count_files()
```

**统一验收**　以可信基线起草合同，按入口替换文件名。核对范围、必做动作和核验源，审批后才设 `review: approved`。另存新合同，保持事项 ID 一致。再录候选版，替换上方矩阵命令的四份输入和输出目录。

```sh
inspector init .run/old.jsonl --out .run/old.yaml
```

矩阵退出码为 0 通过、1 红或黄、2 仅缺证、3 文件或合同错误。录包和报告可能含敏感内容，请留在本地。执行后核验无法撤回已发生的操作。

## 更多离线示例

四库客服演示、ScopeCheck 原版录包复放和修复版 CI 均预期退出 0。演示退出 0 表示成功复现预期结果，包含故意触发的风险。

```sh
inspector demo --out .run/lab
scopecheck demo --out .run/demo
scopecheck ci .run/demo/suite.yaml --candidate .run/demo/fixed
python -m unittest discover -s tests -v
```

[矩阵合同与多源快照](docs/mcp-matrix.md) · [ScopeCheck 规则](docs/contracts.md) · [应用层证据](docs/advanced-app-hooks.md) · [已知边界](docs/known-limitations.md) · [反馈模板](.github/ISSUE_TEMPLATE/feedback.md)
