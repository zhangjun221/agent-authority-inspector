# 用 Session 管理一个已授权任务

在仓库根目录运行 `python examples/session_demo.py`。80 元请求超出已批准的 30 元，独立备注仍然落库。请示单只记录差额 50 元、规则与录包行号。随后人工接管，推理回调调用数为零。

```python
from inspector import Session, HandoverSummary

# boundary 是绑定 Authority 的强制执行 Guard 或本地 MCP Bridge
s = Session(boundary, obligations=["credit", "note"], read_only=["check"])
plan = s.infer(lambda brief: model(brief, [tools[k] for k in brief["active"]]))
if isinstance(plan, HandoverSummary):
    hand_over(plan)
else:
    for name, args in plan:
        result = s.call(name, args, guarded_dispatch)
        if isinstance(result, HandoverSummary):
            hand_over(result)
            break
```

- 每轮调用 `infer`，同轮的每个动作分别经过 `call`。宿主必须把 `guarded_dispatch` 接到同一个 [Guard](guard.md)。单步回调也可用 `run`。推理前后和工具交接处读同一任务的授权与预留。撤权、接管或核验故障会锁停当前 Session。已在途的模型、工具或异步写入无法召回。
- 宿主提供本任务的义务与可信只读工具。按工具名计次，重复名称表示多次。省略 `obligations` 时仅从无条件 `min` 提取提示，不按义务过滤。`active_tools()` 与 `briefing()` 只用于缩小选择范围。条件、参数和提交时竞态仍由 Guard 核验。待核期间暂停所有写入，独立核对后由受信宿主执行 `reconcile`。
- `handover` 保留已扣票据、本轮已确认提交、待核票据和未完成工具名。待核义务交人先核对，禁止重发。无票据的历史调用无法跨进程恢复。额度消费和提交回执不能证明隐藏渠道终态，仍需独立快照。
- 收尾时读 `escalations()`。仅针对 Guard 记录且未解决的授权拒绝。整数金额与固定批准值可给增量，其他目标用证据行号引用，过期和缺批分别提示。单据仅交受信人员。未调用工具、未观测效果及被 Session 直接裁掉的动作无法自动还原请示。工具名称需使用无敏感信息的标识。

[八对工单实测与失败记录](session-validation.md)
