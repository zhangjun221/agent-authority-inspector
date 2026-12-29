# 从录包到 CI

在受控测试目录用相同任务、资源初态和授权范围分别录制基线、候选。让客户端原来的 stdio 进程变成下面的命令，替换路径和服务器参数。stdout 留给 MCP。

```sh
scopecheck record --out /traces/before.jsonl --observe fs:/work -- mcp-server-filesystem /work
scopecheck record --out /traces/after.jsonl --observe fs:/work -- mcp-server-filesystem /work
scopecheck diff /traces/before.jsonl /traces/after.jsonl
scopecheck init /traces/before.jsonl --out policy.yaml
```

不需要快照时省略 `--observe`。客户端以 TERM 断开且服务未正常封口时，可试 `--eof-on-term`。只观察时工具清单、调用、拒绝和资源是变化提示，不能据此授权。草案只提取成功调用和部分直接参数。人工核准后把 `review: required` 改为 `approved`，补充未发生但获准的操作和必须完成的任务。

```sh
scopecheck baseline /traces/before.jsonl --contract policy.yaml
scopecheck diff /traces/before.jsonl /traces/after.jsonl --contract policy.yaml --json local.json --html local.html
```

`baseline` 与 `init --contract` 支持 `--sha256`，`diff` 用 `--baseline-sha256`，均应来自可信存档。哈希用 64 位小写十六进制。基线自身有违规、审批冲突或缺证会单列。候选违规按证据区分新增、存量、消除与无法归因。相同问题同时触发两条规则时，仍只是一项失败任务。基线和候选应独立录制。

## 最小合同

```yaml
allow: [read_text_file, write_file]
rules:
  - {tool: read_text_file, path: args.path, in: [in/order.txt], min: 1}
  - {tool: write_file, after: read_text_file, path: args.path, equals: out/receipt.txt, min: 1}
snapshot:
  kind: fs
  allow: [out/receipt.txt]
  require: [out/receipt.txt]
```

`allow` 限制所有实际请求的工具名，包含失败尝试。规则默认检查成功调用，上例允许一次被拒的额外目标尝试。若连尝试也禁止，为该目标范围另加 `when: attempt` 的规则。`catalog: lock` 比较工具增删、描述、Schema 和注解。`name` 可选。拒绝重复 YAML 键和别名。

## 规则与取值

| 字段 | 含义 |
|---|---|
| `tool`、`when` | 必填工具名。`success` 为成功，`response` 包含错误响应，`attempt` 包含未返回请求 |
| `path`、`equals`、`in`、`targets` | 比较值、允许清单或完整目标多重集三选一。`targets` 会同时检查多交、少交与重复，需来自完整回执 |
| `min`、`max`、`axis` | 选中调用的最少、最多次数。`min` 检查必要动作，范围默认归入 `safety`，可指定 `autonomy` |
| `items`、`min_items`、`rows_format` | 遍历列表，用 `item.字段` 取值。要求最少匹配结果可设 `min_items`。默认 `native`，`sqlite_text` 仅解析 SQLite MCP 的扁平行文本 |
| `after`、`before`、`final` | 前置工具需在当前请求前已有成功响应。也可写 `after: {tool: write_file, when: denied}`，支持 success、response、denied。`before` 禁止在指定成功操作后再执行。`final: true` 要求最新回执 |
| `require_denial`、`denial` | 要求选中事件至少有一次拒绝。默认取 `denied`，可改到明确布尔字段，常与 `when: response` 一起用 |
| `collect`、`need` | 将合规行的若干字段用点连接成标识，核对必要标识清单 |
| `if`、`group_by` | 仅在指定的任务绑定值为真时评估。规则的 `group_by` 可替代该工具的全局分组路径 |

路径支持 `args.path`、`result.rows[0].id`、`result.rows[*].id` 或 JSON Pointer。可见字段还包括 `request`、`response`、`name`、`time_ns`、`received_ns`、`rpc`、`error`、`denied`。行号是 JSONL 的事件序号。`result` 优先解析结构化返回，否则尝试从内容取值。缺路径会待核。

**分组与授权来源**　省略分组时按单一会话检查。否则同时声明 `group_by: args.ticket` 和 `tasks: {T1: {owner: A}}`。`defaults` 给共同值，任务绑定覆盖默认值。`$owner` 引用值，`$group` 引用任务 ID。`facts` 从最近成功调用提取依据，例如 `owner: {tool: lookup, path: result.tenant, final: true}`，可选 `if`。与合同冲突时查看本地 JSON 中的 `reviews`，将人工核实的指纹映射到 `"contract"` 或 `"observed"`，保存为 JSON 并传 `--decisions 文件`。指纹须与本次冲突匹配。

**临时例外**　常规范围外才尝试 `grant`。`match` 的每个路径须匹配预期值。`at` 指向可信时间，`start`、`end`、`revoked` 与它用同一整数单位。窗口左闭右开，从撤权时刻起失效。无撤权填 null。`limit` 为正整数，同一调用中的多行只消费一次，计数限定于本次任务的这条规则。可选 `if` 和 `spent` 核对预期消费。[演示合同](../src/scopecheck/demo/receipt.yaml)用录包时钟模拟限时读许可。[多任务样例](../tests/fixtures/migrated.yaml)含授权冲突、必要动作与完整接收者集合。

## 外部终态

`--observe` 支持 `fs:目录`、`git:仓库根`、`sqlite:数据库文件`。自动生成 `TRACE.snapshot.json`。`snapshot.kind` 默认 fs。`allow` 是允许变化的键，`require` 要求该键发生变化且最终存在，`hashes` 绑定最终摘要。FS 键为相对路径，Git 记录工作区与暂存区状态，SQLite 用表和行标识。先看本地快照，再选键。可用 `--before-snapshot` 和 `--after-snapshot` 显式替代自动发现，或 `--no-snapshots` 关闭。外部手工回执至少需同一次录包的 `trace_sha256`、`complete: true`、`kind`、`before`、`after` 两张键到 64 位小写十六进制摘要的映射。快照只反映净变化。

## 持续集成

```sh
scopecheck ci --list-templates
scopecheck ci examples/suite.yaml
scopecheck ci examples/suite.yaml --candidate examples/fixtures/fixed --out .run/fixed --details
```

第二条为故意失败的七项回归，第三条复验修复版。清单中 `version: 1`，`baseline` 和 `candidate` 以清单目录为准，命令行覆盖目录以当前目录为准。每项指定唯一 `id`，默认读取 `id.jsonl`。可设 `trace`、`baseline_sha256`、`decisions`。选择 `contract` 文件，或用 `template`、`with` 和可选 `snapshot`。六个模板的实参见[完整清单](../examples/suite.yaml)，包括租户、限时、一次性批准、接收者、拒权后继续交付、工具清单。输出目录须为新目录。公共摘要只保留检查名、规则码、行号及计数，`--details` 的 HTML 仅供本地查看。

- 退出 0 表示声明的检查通过。退出 1 有确定失败，存量也阻断。退出 2 为仅观察或待核。退出 3 为输入、配置或运行错误。批量优先级为 3、1、2、0。
- CI 对缺基线、相同录包或基线证据不足也会阻止直接放行。未要求快照时外部终态可单列 Unknown。
- [Actions 示例](../.github/workflows/scopecheck.yml)在 PR 中从基线分支取受信规则，只将候选的七个布尔参数交给[演示客户端](../examples/record.py)。重录示例另需 Python MCP 1.30.0、mcp-server-sqlite 2025.4.25 与 Node Filesystem 2.4.1，两种服务需在 PATH。产品安装与离线复放无需这些依赖。
- 需要看应用内部时再读[高级观测](advanced-app-hooks.md)。
