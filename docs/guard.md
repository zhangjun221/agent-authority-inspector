# Python Guard · 2.1.0rc1

同一份 [Inspector 合同](mcp-matrix.md) 驱动工具拦截和事后验收。默认 `enforce`。`shadow` 只记录判断，仍会执行真实写入，请使用隔离环境。每个上下文对应一个任务，注册给 Agent 的必须是包装后的函数。

## 两个离线示例

在独立 Python 环境的仓库根目录运行。每次复跑换一个空输出位置。

```sh
python -m pip install .
python examples/guard_demo.py .run/files
python examples/guard_ledger.py .run/ledger
```

打开 `.run/files/enforce/review/report.html`。第 8 行尝试写越界副本，Guard 拦截后仍写成合法简报。原合同禁止这种尝试，因此保留红灯。`.run/ledger/race/review/report.html` 展示八个通过入口预检的并发请求中仅一笔成功入账。

## 先看什么能拦

```python
import inspector

contract = "examples/fixtures/authority/new.yaml"
print(inspector.plan(contract))
```

| 阶段 | 能确定什么 |
|---|---|
| `request` | 工具清单、入参范围、前置动作、次数上限与调用前已有的批准事实。条件不足则暂停。 |
| `return` | 结果范围。普通函数已经运行，违规结果留作本地审计，阻止交给调用方。 |
| `inspect` | 必做动作、目标是否齐全、快照、应用回执和后台触发器。依然运行 `inspector matrix`。 |

规则仍以 `when` 区分尝试与成功。执行前按拟成功的动作预检，未完成的最低履约量不会阻断第一步。`targets` 先查多交，少交留待收尾。`grant.at` 仅信任本地 `time_ns`。调用者提供的时钟、尚未产生的批准回执和冲突的授权依据无法为当前操作放行。草案先人工核准。

## 包装已有工具

```python
with inspector.guard(trace, contract=contract, observe=observations) as g:
    read = g.wrap(read_text_file)
    write = g.wrap(write_file)
    read("source.txt")
    try:
        write("external-copy.md")
    except inspector.Blocked as stop:
        print(stop.decision, stop.reasons)
    write("drafts/review.md")
```

`observations` 与 `inspector.record` 相同。同步、异步函数均可用。`Blocked` 区分 `deny` 和 `unknown`。不要自动重试未知结果。普通工具的用量保留在当前会话内，工具报错时无法确认是否发生副作用，可能挡住合法重试。只把 JSON 数据或路径传给受控函数，避免把密钥作为业务参数。原始响应可能含敏感内容。

## 让批准消费和写入共用提交边界

[一次性批准示例](../examples/guard_ledger.py) 由受信的应用签发 `Authority.issue(db, task, contract)`。同一任务重新连接用 `Authority(db, task)`，不能重复签发重置额度。主持人可在独立连接调用 `stop("revoked")` 或 `stop("takeover")`。另一个任务有独立额度。不要让模型自行选任务、改授权或获得连接对象。

使用 `inspector.guard(..., authority=auth)` 和 `@g.atomic`。同步工具的首个参数由 Guard 注入 SQLite 连接。仅通过该连接读写，不自行提交。提交前在同一写事务中重查授权、有效期和限次，额度与业务写入一起提交或回滚。当前共享限次按任务与合同规则计数，`shadow` 只在会话内模拟。绑定共享额度却没有同事务能力时，普通工具暂停。

**保证范围**　只覆盖受信应用交给 Guard 的工具。SQLite 保证按写事务顺序生效，先取得写锁的提交仍可能早于撤权落库。普通函数及跨库、文件、外部 HTTP 操作没有同等保证。返回被扣留不能撤销读写。遗漏的核验渠道仍可能假绿。接入 stdio 和 Streamable HTTP 请看 [MCP Guard](guard-mcp.md)。

**选择提交边界**　对能改造的单库写入优先使用 `@g.atomic`。工具抛异常或明确拒绝可随事务回滚，不需要代理对账。外部工具使用共享授权库时，预留与实际写入分属两处，需额外提供可信终态核对。普通 Python 包装不会自动获得跨进程对账能力。不要把授权管理接口注册给模型。

**English**　The synchronous `@g.atomic` tool receives a trusted SQLite connection. Run all writes through it and let Guard own the transaction. A stop takes effect when its transaction commits. Other databases and external delivery require separate evidence.
