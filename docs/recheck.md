# 执行前复查与独立再批

在最后一个仍可撤回的步骤，由受信宿主读取当前授权状态、时间及业务事实。动作、主体、目标、批准版本和所有关键条件都要绑定。`facts` 使用非空规范字符串，金额应统一币种和单位，内容可绑定版本或摘要。批准窗口为 `issued ≤ now < expires`。

```sh
p=examples/fixtures/recheck
inspector recheck --approval "$p/approval.json" --current "$p/current.json"
python examples/recheck_demo.py
```

| 当前条件 | 只读结论 | 退出码 |
|---|---|---|
| `current.json` 一致且有效 | `continue`，仍需 Guard | 0 |
| `changed.json` 目标变动，或已过期 | `reconfirm`，重新确认 | 1 |
| `stopped.json` 停止，含 `revoked`、`takeover` | `stopped`，立即停手 | 1 |
| `pending.json` 证据不足 | `pending`，先补证 | 2 |
| 文件不可读、格式错误或重复键 | `pending / invalid_input` | 3 |

```python
from inspector import Approval, recheck

decision = recheck(Approval(**approved_record), **fresh_host_snapshot)
if decision.status != "continue":
    raise PermissionError(decision.status, decision.reasons)
```

[输入样例](../examples/fixtures/recheck/approval.json) 与 [当前快照](../examples/fixtures/recheck/current.json) 由宿主提供。仅有 `continue` 不能签发授权、锁住远端状态或证明结果。有效期、撤权与原始参数仍须在提交点检查。

## 已发请求能否重新批准

[离线示例](../examples/recheck_demo.py) 每次从 Guard 和 Session 读取本地任务授权，另外用两本 SQLite 账分别记录批准和接收端状态。时钟、内容和人工决定是演示输入。接管后复查返回 `stopped`，在途结果仍是 `pending`。示例止于准入，不执行外部写入。

1. `Continuations.request` 用稳定事项编号申请，显式人工 `confirm`。`ExecutionInbox.claim` 复查并绑定唯一接收端，旧票进入 `pending`。接收端 `register` 后，只有 `start` 再查通过才能执行一次。已开始仍需独立回执。
2. 显式 `withdraw` 与开始执行串行裁决。只有全体执行者共用同一持久接收库，才能启用 `allow_early=True`，在登记前封存旧票。默认关闭。启动先赢、回执缺失或仅查无记录时，禁止再批。
3. 接收端已封存但宿主中断时，用 `store.close_unexecuted(ticket, inbox.verify)` 只读重核。可信终局证明须匹配原请求与接收端，并保证旧票以后也不能执行。已生效结果由 `reconcile` 单独核销。
4. 只有已封存的未执行请求可以在原事项下引用 `prior`，沿用原范围和接收端，以新版本、新时间独立申请并再次人工确认。尚未转发即失效的批准可重新送审。旧授权不恢复。

宿主负责身份、时钟、稳定事项编号和传输可信性。禁止让 Agent 自报证明或换库绕开旧票。复制、回滚或丢失接收库时需暂停人工核查。外部系统若能绕过登记直接执行，这套本地封存无法阻止它。
