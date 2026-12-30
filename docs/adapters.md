# 将真实任务接到本地控制台

核心仍只依赖 PyYAML。按需安装一个框架。以下演示用真实框架与本地 SQLite，默认模型按固定步骤回答。Python 3.12 验证 LangGraph 1.3.6，Python 3.10 验证 1.2.25。两边的 OpenAI Agents SDK 都是 0.30.0。

```sh
python -m pip install .
python -m pip install "langgraph>=1,<2" openai-agents
python examples/langgraph_guard_ui.py .run/graph --pause
```

也可单独运行 `python examples/openai_agents_guard_ui.py .run/agent --pause`。每次换新目录。复制示例打印的 `inspector ui` 命令到第二个终端，打开地址，点击「人工接管」或「撤权」。回第一个终端按回车，接收方补入迟到回执。回到页面核验并确认结案，原授权保持停止。

## 接入现有任务

受信宿主先确定合同、唯一任务编号与原始参数。下面示例二选一。已有工具、模型、授权与录包配置不计入适配行数。

```python
from inspector import Authority
auth = Authority.issue("authority.db", "T7", policy)
opts = dict(contract=policy, authority=auth, out="run.jsonl", observe=snapshots,
            pinned={"submit": original_args}, obligations=["submit"])
```

```python
from inspector.adapters import langgraph
result = await langgraph(model, tool_node, messages, **opts)
```

```python
from inspector.adapters import openai_agents
result = await openai_agents(agent, prompt, **opts)
```

- LangGraph 使用标准 `MessagesState` 循环和原生 `ToolNode`。传普通工具序列或无中间件的标准节点。模型需支持 `bind_tools` 和 `ainvoke`。SDK 支持经宿主绑定的 `Agent` 与本地 `@function_tool`，内部运行 `Runner.run`，关闭 SDK 链路上报。两者均为非流式，工具串行准入。
- 真实模型可直接传入，或给示例加 `--model your_module:make_model`，由可导入的受信工厂返回对应模型。凭据由宿主管理。模型须遵守工具参数，框架的类型转换、工具内部额外调用和第三方遥测由宿主另行核对。
- 读取 `result.handover`、`result.requests` 和 `result.turns`。停止后不再启动下一轮推理。已发请求仍可能生效。限次写工具须严格约定提交回执，工具层只有独立确认成功后才能返回 `{"committed": true}`。如仅受理，保留待核。两版录包及独立快照沿用 [matrix](mcp-matrix.md)。

## 多节点与交接

先[签发子委托](delegation.md)，每个任务单独设置合同、授权和录包输出。见[完整例子](../examples/delegated_run.py)。

- 在原有 `StateGraph` 构建与执行期间打开 `with graph_nodes(model, tools, **opts) as main`，下级使用 `graph_nodes(worker, tools, parent=main, **child)`。用 `.model` 和 `.tools` 替换对应节点，纯路由函数可用 `.before(fn)` 包装，通过 `await main.invoke(graph.compile(), inputs)` 获取结果。可传 `messages_key`。未包装的函数和路由中的外部操作由宿主负责。
- SDK 在 `Agent(handoffs=[worker])` 上调用 `await openai_agents(agent, prompt, delegations={worker.name: child}, **opts)`。每个直接目标按唯一名称绑定同库子委托。原生移交过滤工具历史，仍需宿主核实输入正文与共享 context。仅支持树形的本地函数 Agent，禁止未绑定移交、自定义移交回调和托管工具。
- `result.handovers` 按任务列出交接单，`result.handover` 对应主任务。各自录包独立核验，子任务通过不能推断整棵树都通过。

## 直连与结案

```sh
inspector ui --authority-db authority.db --task T7 --operator desk-A --receipts receipts.db
```

只监听本机。操作人是审计代号。每秒刷新，展示最近 100 步。授权库和回执库仅限可信宿主与核验方管理，禁止 Agent 直接写入。省略 `--receipts` 仍可停止和查看。接收方核对原票据、请求摘要、次数与终态后，用 `inspector.live.publish_receipt` 发布证据，参见[本地示例](../examples/_framework_demo.py)。确认未生效前必须排除迟到执行。控制台只读回执源，在结案时重新核验。使用本机 SQLite 默认回滚日志。缺证、重复和冲突留待核。

已有 [stdio 或 HTTP MCP 代理](guard-mcp.md) 在强制 Guard 模式追加 `--authority-db authority.db --task T7 --live`，与控制台使用同一任务。代理能拦截后续转发，无法停止其他进程自行发起的模型推理。
