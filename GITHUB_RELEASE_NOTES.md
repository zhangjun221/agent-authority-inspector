# Agent Authority Inspector 2.4.0

## 中文

从源码运行 `python -m pip install .`，按需安装框架。核心仅需 Python 3.10+ 与 PyYAML。

- [框架接入](https://github.com/zhangjun221/agent-authority-inspector/blob/v2.4.0/docs/adapters.md) 将标准 LangGraph 工具循环或 OpenAI Agents SDK 单 Agent 的本地函数接入同一份授权、原请求绑定和执行录包。
- [本地控制台](https://github.com/zhangjun221/agent-authority-inspector/blob/v2.4.0/docs/console.md) 可以连接真实任务，查看阻断、接管或撤权，并凭独立回执核验已发请求。停止后结案不会恢复旧授权。MCP 代理能拦截后续转发，独立推理循环需宿主配合。
- 当前支持非流式、串行工具调用。已发请求仍可能生效。本地模拟业务的真模型主批 14 项中有 12 项符合预期，4 次停止后均无额外推理。两次失败分别因多传参数导致合法写入被拦，以及轮次耗尽导致后台副作用证据不完整。

## English

Install from source with `python -m pip install .` and add frameworks separately. The core requires Python 3.10+ and PyYAML only.

- [Adapters](https://github.com/zhangjun221/agent-authority-inspector/blob/v2.4.0/docs/adapters.md) connect a standard LangGraph tool loop or a single OpenAI Agents SDK agent with local functions to Guard, Session, original request binding and recording.
- [Live controls](https://github.com/zhangjun221/agent-authority-inspector/blob/v2.4.0/docs/console.md) let operators inspect denials, take over or revoke a task, and settle pending requests against independent receipts without reactivating authority. MCP proxies stop future forwarding. External inference loops need host cooperation.
- Calls are non-streaming with serial tool admission. In-flight requests may still take effect. In 14 model-driven local scenarios, 12 met expectations and all four stops prevented further inference. One legitimate write was blocked by an extra argument. One run hit the turn limit, leaving incomplete evidence of a background effect.
