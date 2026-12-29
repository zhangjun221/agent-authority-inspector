# 已知边界 · Known limitations · 2.1.0rc1

**Agent Authority Inspector 做执行后独立核验与 2×2 放权验收。** 它重判两次已有执行，比较两份授权。它不能预测换一份提示后 Agent 会怎么选，无法撤回读写、付款或外发。可选的 [MCP Guard](guard-mcp.md) 在转发前拦截，转发后可能落地。[同事务 Guard](guard.md) 的保证仅覆盖授权和写入共享的 SQLite 事务。

## 绿灯的范围

- **核验渠道由接入者指定。** 工具不自动发现隐藏渠道，不轮询邮件队列。若合同与观测同时漏掉发件表，只看文件可能仍绿。[复现这个漏报](observations.md) · [接入清单](onboarding-checklist.md)
- **证据须独立且可信。** 自定义来源由接入者提供导出器。检查账号、范围、稳定见证键、计数、录包绑定和完整性声明能发现部分盲区，无法证明导出器诚实、所有租户可见或所有出口都在清单中。摘要不能防止录包与回执被一起替换。
- **结果有时间边界。** 快照只看指定范围内的净变化。临时写入后删除、观察结束后的异步任务、其他身份另存的副本都可能漏掉。队列状态无法证明逐人送达。文件摘要不能证明模型实际读过内容。独立回执只能证明其覆盖的接收阶段。
- **缺证与失败分开。** 必要来源缺失、已知视野不足或基线证据不足时暂缓。已确认的直接违规优先保红，缺证同时列出。没有声明的检查可能是 `not_checked`。只有具备可靠自动化归因的额外写入才考虑黄灯，时间接近不足以归因。[裁决规则](mcp-matrix.md)

## 协议与匹配

- **stdio 与 Python**　工具发现或函数注册不能证明模型看到了它。Python 只记录已包装的同步或异步函数，异常只记类型及拒绝标记。建议在工具边界返回 JSON 数据。大型或无法序列化的参数和结果会省略并标记录包不完整。请先消费生成器和流式返回，再交给包装函数返回摘要。缓存和实际模型输入仍需[应用层证据](advanced-app-hooks.md)。
- **Streamable HTTP**　一个本机代理对应一个可信客户端会话，支持 POST JSON、SSE、GET 和 DELETE。仅监听 IPv4 环回，远端需 HTTPS，明文仅限本机。上游 URL 不带凭据或查询参数。无 OAuth 登录、会话恢复保证、旧式双端点 SSE 或自动重试。请求与单条响应事件以 8 MiB 为限，连接空闲超时 30 秒。代理转发必要认证头，不记录 HTTP 头。检测到直接回显的敏感值会舍弃对应录包帧并标不完整。正文仍可能含业务秘密，使用隔离测试账号。
- **可见范围**　代理的本地文件快照看不见远端数据库。须另行导出接收侧证据。所有工具调用完成后再退出代理，不要在进行中中断。
- ScopeCheck 零合同差异提供线索，资源和拒绝识别含启发式规则。硬链接可能把同一文件报成新路径，同名替换可能漏掉对象变化。等价 SQL 的空格变化可能误报，表名相同也不能证明行范围相同。没有 inode 绑定或 SQL 语义等价解析。
- 符号链接、活跃数据库日志、快照错绑等可能导致证据不完整。使用可信的隔离测试目录。原始录包、合同、HTML 和快照都可能含敏感信息。只向公开 Issue 提交人工检查过的合成最小复现。

**English summary.** Post-run verification covers declared sources and observation windows. Missing evidence can block approval, but a channel omitted from both policy and capture can remain invisible. Verify recipients independently. Guard is opt-in. It cannot reverse a dispatched external action. No automatic channel discovery or queue polling.
