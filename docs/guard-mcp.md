# MCP Guard G3 · 本地开发版

沿用 [Python Guard](guard.md) 和 [Inspector](mcp-matrix.md) 的合同。在本地开发分支安装 `python -m pip install .`。给已有 `scopecheck record` 或 `record-http` 增加 `--guard policy.yaml` 即开启拦截。不加仍只录包。`--shadow` 只记录判断，**会真的写入**，限隔离环境使用。

## 接入一项任务

以下示例假设已有 Filesystem MCP 服务、工作目录 `work` 和人工核准的 `policy.yaml`。例如，下面的规则只允许请求读取指定文件。路径以工具实收参数为准。工具清单、根目录配置与进程权限都要另行收紧。

```yaml
allow: [read_text_file]
rules:
  - {tool: read_text_file, path: args.path, equals: source.txt, max: 1}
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

## 适用范围

一个本地受信客户端、一个任务、一次会话。检查 `tools/call`、`resources/read` 及对应完整响应。支持 HTTP JSON 和逐事件 SSE。发现、通知及服务端回调不做业务内容过滤，批请求、异步任务、断线续传等不在支持范围内。需要在部署侧禁止旁路直连，保护含原始返回值的本地录包。受控返回字段不代表整帧脱敏。

共享库只保证同任务下的限次预留。代理预检与下游提交之间存在时间差，不能保证撤权即时阻止已转发的操作。高风险写入应在业务端与授权共用提交边界。可控 SQLite 工具参考 [同事务示例](../examples/guard_ledger.py)。
