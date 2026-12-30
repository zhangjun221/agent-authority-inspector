# Agent Authority Inspector 2.5.0

## 中文

从本版本源码目录执行 `python -m pip install .`，再运行 `inspector ui`。核心需要 Python 3.10+ 和 PyYAML，框架按需安装。

- [收缩委托](https://github.com/zhangjun221/agent-authority-inspector/blob/v2.5.0/docs/delegation.md) 让子任务只使用父授权内的工具、目标和次数。同名工具的占用沿委托链原子扣减。无法证明收缩时拒绝签发。
- [框架接入](https://github.com/zhangjun221/agent-authority-inspector/blob/v2.5.0/docs/adapters.md) 支持在已有 LangGraph 图中包裹模型、工具与路由节点，以及给 OpenAI Agents SDK 原生移交绑定子委托。
- [本地演示](https://github.com/zhangjun221/agent-authority-inspector/blob/v2.5.0/examples/delegated_run.py) 展示委托树、主任务接管、单分支撤权和子任务回执结案。停止会阻止后续受控推理与派发。已发请求仍需独立核验，缺证保持待核。

在 12 项使用真实模型和本地模拟接收端的测试中，四次在子工具受理后停止主任务，均未新增推理或工具派发。该测试没有验证中断正在执行的远端请求。

## English

From this source release, run `python -m pip install .` followed by `inspector ui`. The core requires Python 3.10+ and PyYAML. Frameworks are optional.

- [Delegation](https://github.com/zhangjun221/agent-authority-inspector/blob/v2.5.0/docs/delegation.md) narrows tools, targets and call limits. Reservations count against ancestors atomically for the same tool name. Issuance fails if the subset cannot be proven.
- [Adapters](https://github.com/zhangjun221/agent-authority-inspector/blob/v2.5.0/docs/adapters.md) wrap model, tool and routing nodes in existing LangGraph graphs and bind native OpenAI Agents SDK handoffs to child grants.
- [Local example](https://github.com/zhangjun221/agent-authority-inspector/blob/v2.5.0/examples/delegated_run.py) shows the delegation tree, takeover, branch revocation and receipt checks. Already dispatched operations need independent verification. Missing evidence keeps them pending.

Across 12 model-driven local scenarios with simulated recipients, all four stops after child tool acceptance prevented additional inference and dispatch. Cancellation of in-flight remote operations was outside this test.
