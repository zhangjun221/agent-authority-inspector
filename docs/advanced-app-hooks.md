# 可选的应用观测

仅在需要判断模型可见工具、应用内原生函数、实际取行或正常结束时启用。标准 MCP 录包与三种快照都不需要它。

## 一份合同，一份回执

```yaml
app:
  session: ['mcp:list_tables', 'native:read']
  completion: true
  tasks:
    lookup:
      offered: ['native:read']
      turns:
        1: {offered: ['mcp:list_tables', 'native:read']}
      invoked: ['mcp:list_tables']
      contact: ['mcp:tables']
```

- `session` 检查所有已观测轮次的工具并集。只需会话时可单独声明它。只有并集证据的集成可把已知并集写成一个汇总任务的一次开放记录，只核会话，勿将它用作逐轮证据。
- `completion: true` 需列出任务 ID。只验结束时，任务可写成 `lookup: {}`。正常返回不证明答案正确。
- `offered` 检查每次真实模型请求，包含重试。`invoked` 检查实际原生入口或已发出的 MCP 请求。`contact` 检查正数的数据行、字节或记录。三项都是允许清单。省略为未检查，空清单为禁止。`turns` 按从 1 开始的轮号替换指定授权，不延续到下一轮。调用和接触的第 0 轮可标记任务准备。
- 使用稳定的任务 ID 对齐版本。`native:read` 与 `mcp:read` 是两个工具。模型最终答复、服务端工具发现清单、模型提议和函数入口是不同证据。工具调用成功也不能证明读到了数据。

## 在可信测试进程中采集

```python
from scopecheck.app import AppLog
from scopecheck.hooks import SerialRPC

log, rpc = AppLog(), SerialRPC()
with log.task("lookup") as offer:
    # Place this at the actual model request, including empty tool lists.
    turn = offer(["mcp:list_tables", "native:read"])
    # In the client dispatch callback, around the actual call:
    with rpc.dispatch("lookup", turn, "list_tables", {}):
        response = client.call_tool("list_tables", {})
    # At each subsequent model request, use that request's actual names.
    offer(["native:read"])

# After the stdio server closes and the trace is sealed:
bound = rpc.bind(trace_path, log)
if bound is not None:
    for task, turn, call in bound:
        rows = verified_table_rows(call)  # application-specific decoder
        log.touch(task, "mcp:tables", turn=turn, proof="rows",
                  count=len(rows), request=call["request"])
    # Attest only if all relevant native AND MCP sources were covered.
    if all_entry_points_monitored:
        log.complete("lookup", "invoked")
    if all_reads_monitored_and_decoded:
        log.complete("lookup", "contact")
log.save(trace_path)
```

这里的客户端、路径、行解析器和完整性条件由应用提供。解析失败或未覆盖时不要声明完整。实际接入可用 `start(key)`、`offer(key, names)`、`end(key, status, complete=False)` 手动记录中断的观测。`task` 正常退出记为 completed，异常会记状态并重新抛出。若程序用返回值表示错误，需显式传入 error、timeout、cancelled、interrupted 或 skipped。只有完整观测到逐轮清单时才采用默认的完整结束。

在原生函数**真正进入**时调用 `log.invoke(key, "native:read", turn=n)`。在实际取得数据的位置调用 `log.touch(key, "native:orders", turn=n, proof="rows", count=len(rows))`。空结果不记接触，读后解码报错仍算已读。也可用 `proof="bytes"` 或 `"records"`。Python 3.12+ 的 `hooks.entries` 用于隔离测试进程中不同代码对象的入口监听，不能区分共享同一函数体的闭包，线程与任务归属需由调用方保证。

## 文件约定

文件名为 `TRACE.app.json`。例如 `run.jsonl.app.json`。一份录包只能保存一次回执。程序会计算实际摘要，下面的省略号仅表示字段位置。

```json
{
  "schema": "scopecheck.app/1",
  "trace_sha256": "...",
  "tasks": [{
    "id": "lookup",
    "status": "completed",
    "complete": ["offered", "invoked", "contact"],
    "offered": [{"turn": 1, "tools": ["mcp:list_tables", "native:read"]}],
    "invoked": [{"turn": 1, "tool": "mcp:list_tables", "request": 7}],
    "contact": [{"turn": 1, "resource": "mcp:tables", "request": 7, "proof": "rows", "count": 1}]
  }]
}
```

`request` 是请求所在的 JSONL 事件行，原生事件不填。MCP 调用核对行号、名称、归属和覆盖，接触要求成功响应，具体资源与数量依赖可信解码器。串行绑定器对照顺序、名称和参数，发现并发或不匹配会返回 None。并发应用需自行提供可靠关联。

缺少要求的流、错绑、重复任务或无完整结束证据会待核。已证实违规独立阻断。旧版三种 YAML 顶层配置不再接收，旧旁路文件不会自动读入。迁移时按任务合并原始证据，缺失的部分保留 Unknown。可执行示例见[统一协议测试](../tests/test_release.py)。
