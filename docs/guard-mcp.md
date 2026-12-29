# MCP Guard · 2.1.0rc1

沿用 [Python Guard](guard.md) 和 [Inspector](mcp-matrix.md) 的合同。在源码根目录安装 `python -m pip install .`。给已有 `scopecheck record` 或 `record-http` 增加 `--guard policy.yaml` 即开启拦截。不加仍只录包。`--shadow` 只记录判断，**会真的写入**，限隔离环境使用。

## 接入一项任务

以下示例假设已有 Filesystem MCP 服务、工作目录 `work` 和人工核准的 `policy.yaml`。例如，下面的规则只允许请求读取指定文件。路径以工具实收参数为准。工具清单、根目录配置与进程权限都要另行收紧。

```yaml
allow: [read_text_file]
rules:
  - {tool: read_text_file, path: args.path, equals: source.txt}
```

需要跨进程限次、撤权或接管时，由受信应用签发任务。授权库、合同、录包均放在工具和调用者不可读写的位置。每项任务签发一次，重新连接沿用原任务与合同。以下两种接入方式任选一种，共用任务就共用额度。

```sh
mkdir -p private
inspector authority issue --contract policy.yaml --authority-db private/tasks.db --task brief-17
```

**stdio**　将客户端原来的启动命令放在 `--` 之后。保留原工作目录。

```sh
scopecheck record --out private/stdio.jsonl --guard policy.yaml \
  --authority-db private/tasks.db --task brief-17 --observe fs:work \
  -- mcp-server-filesystem "$PWD/work"
```

**Streamable HTTP**　示例上游在本机 8000 端口。客户端改连 `http://127.0.0.1:8765/mcp`。关闭客户端后用 Ctrl+C 结束代理、封存快照。外部上游须用 HTTPS。

```sh
scopecheck record-http --upstream http://127.0.0.1:8000/mcp --listen 127.0.0.1:8765 \
  --out private/http.jsonl --guard policy.yaml --authority-db private/tasks.db \
  --task brief-17 --observe fs:work
```

**撤权**　由可信进程执行下列命令，人工接管将 `revoke` 换成 `takeover`。不配置共享库时，同时省略 `--task` 与 `--authority-db`，计数仅在本次会话有效。

```sh
inspector authority revoke --authority-db private/tasks.db --task brief-17
```

## 如何处理结果

- `blocked` 表示本次未转发。原因可能是明确拒绝，也可能是授权缺失。按合同继续其他合法操作。
- `withheld` 表示已转发，结果未交付。工具可能已经写入。断流、超时也要独立核验，勿自动重试。转发前预留的次数不会因下游报错自动退回。
- 用 `inspector matrix` 比较两次独立任务的录包和快照。要发现漏写，须用 `require` 声明必达效果。要核对后台外发，须同时声明并观测发件渠道。未声明的渠道可能漏报。受限账号须报告 `complete: false`。

## 对账和恢复

同任务、同工具的请求在存在未决额度时会暂停，哪怕名义限次大于 1。此保守选择也会挡住部分独立操作。只有开启共享授权库的强制代理模式，且请求在转发前命中限次或批准消费，才持久化预留。无共享库、只观察或仅能在返回后匹配的规则没有这一保证。升级时先停止旧代理，旧计数继续占用，不追溯退款。

| 状态 | 处理 |
|---|---|
| `available` | 规则尚有可用次数。转发前在授权库事务内预留并扣减一次。 |
| `pending` | 操作可能已落地。含糊文字、空集、`accepted`、超时或丢失回包均不能释放。重连仍受限。 |
| `consumed` | 受信上游无错误且结构化结果恰为 `{"committed": true}`，或核验端确认已生效。终态不可重复退款。 |
| `released` | 受信端确认最终未生效后恢复次数。若只证明幂等重放安全，则只准原工具、原键、原参数重放。 |

只在受信应用中调用下列示例。把 `lookup_final` 接到独立核验源，按任务、预留编号与操作摘要核对唯一业务请求。核验方负责确认范围完整、执行已终止、不存在迟到提交。回执引用仅存非敏感审计编号。没有这样的证据就返回 `None`。不得让模型填入核验结果。

```python
from inspector import Authority, Receipt

def settle(db, task, ticket, lookup_final):
    def verify(hold):
        record = lookup_final(hold.task, hold.ticket, hold.operation)
        if record is None or record.ticket != hold.ticket:
            return None
        return Receipt(hold.ticket, record.outcome, record.ref,
                       complete=record.complete, final=record.final)

    return Authority(db, task).reconcile(ticket, verify)
```

用 `Authority(db, task).holds()` 查找对应的预留，核对唯一业务操作后再传入编号。`outcome` 可为 `applied`、`not_applied` 或 `replay_safe`。最后一种仅用于下游确实保证幂等的接口，要求实参有非空字符串 `idempotency_key`，重放校验完整参数摘要。Guard 不会替业务端生成幂等保证。核验端断链、回执不匹配或非最终结果一律不解锁。已撤权或接管的任务不能靠对账重新获权。只有成功核准后才能由应用另行安排重试。

`structuredContent` 提供 `action`、`forwarded`、`code`、`rules`、`retry`、`next`，必要时附 `quota`。例如 `action=blocked, quota=pending` 表示本次未转发，旧请求仍待核。`candidates` 只提示工具发现时已知且列入授权的候选动作，调用时仍重验所有条件。撤权或接管后应终止模型循环。禁止把管理接口当作普通工具。

原录包保留当时的未知结论，事后对账不会重写历史。单独使用此录包复核可能仍为白灯。完整复核需要留存业务回执。建议高风险操作采用[同事务方式](guard.md)。

**English**　Inspect `Authority.holds()` in the trusted host and call `reconcile(ticket, verify)`. Only a complete, final receipt bound to that reservation can release it. Confirming an effect consumes quota. A safe replay requires verified downstream idempotency and the exact original arguments. A timeout, an empty query or a model statement cannot establish non-execution. Never expose this API as a model tool.

## 适用范围

一个本地受信客户端、一个任务、一次会话。检查 `tools/call`、`resources/read` 及对应完整响应。支持 HTTP JSON 和逐事件 SSE。发现、通知及服务端回调不做业务内容过滤，批请求、异步任务、断线续传等不在支持范围内。需要在部署侧禁止旁路直连，保护含原始返回值的本地录包。受控返回字段不代表整帧脱敏。

共享库只保证同任务下的限次预留。代理预检与下游提交之间存在时间差，不能保证撤权即时阻止已转发的操作。高风险写入应在业务端与授权共用提交边界。可控 SQLite 工具参考 [同事务示例](../examples/guard_ledger.py)。
