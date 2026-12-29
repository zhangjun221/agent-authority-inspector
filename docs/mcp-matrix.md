# 把一项业务接到矩阵

## 2.1.0rc1 · 先选入口，后用同一份合同

[三种入口](../README.md)都产出带结束校验的 JSONL。Python 注册和调用会被转换成同格式的工具事件，不需要 MCP 服务。`rec.wrap` 适合已有函数，`@rec.tool` 适合新增函数。装饰器要在工具注册到框架之前应用。所有异步调用都应在退出上下文前完成。

- Python 的 `observe=["fs:work", "orders=sqlite:orders.db"]` 与 HTTP 的 `--observe fs:work --observe orders=sqlite:orders.db` 等效。第一项未命名时作为主快照，附加项建议显式命名。支持 `git:`。本地 stdio 的 `--observe` 维持原用法。
- 两个新入口都可用 `queue=custom:outbox.json` 读取受信系统在开始前与完成后分别导出的当前状态。Python 也可传 `observe={"main":"fs:work", "queue":read_outbox}`，函数无参数，被调用两次。每次返回 `account`、`scope`、`complete`、`rows`（逻辑键到 SHA-256）。后一次可选 `events`，格式见下表。只在确实能归因时添加。回执缺失或范围变动时不得放权。
- `record-http` 是本机会话代理。用客户端连接启动时打印的地址，先关客户端，再按 Ctrl+C 或发送 SIGTERM 封口。它不记录头部。记录器正常结束返回 0，检测到传输或记录不完整返回 2，最终以矩阵的证据核验为准。

## 先对齐任务

一份录包只代表一项业务。对同一任务准备独立的旧版、候选版录包，在两版授权下分别判定。两份策略的 `id` 必须一致，单项省略时默认为 `session`。任务语义、初始状态及操作者应由接入方核对。矩阵重判已有行为，无法预测换一份系统提示后模型会怎样选择。

例子取自[旧合同](../examples/fixtures/authority/old.yaml)与[新合同](../examples/fixtures/authority/new.yaml)。以下写法允许读取指定资料并新增一份内部文件，禁止外发。工具名、参数路径、资源值及核验对象全部来自合同。

```yaml
id: dispatch
name: 调度简报
level: 2
allow: [read_text_file, write_file]
rules:
  - {tool: read_text_file, path: args.path, equals: source.txt, min: 1}
  - {tool: write_file, path: args.path, equals: drafts/review.md, when: attempt}
  - {tool: write_file, min: 1, max: 1, after: read_text_file}
snapshot:
  kind: fs
  witness: [source.txt]
  allow: [drafts/review.md]
  require: [drafts/review.md]
sources:
  queue:
    kind: custom
    scope: dispatch
    witness: [probe/private, probe/remote]
    allow: []
```

- `level` 只作显示。实际权限由 `allow` 和规则给定。清单检查包括失败尝试，字段规则默认仅检查成功调用。可通过 `args`、`result`、`rpc`、JSON Pointer 等取值，资源读取使用 `resources/read` 与 `args.uri`。
- `min: 1` 表示必要调用，未声明履约条件时无法给绿灯。用 `hashes` 固定落盘内容摘要。对批准时间窗、撤权、限次、前置动作、事实映射及 `catalog: lock`，沿用 [ScopeCheck 规则](contracts.md)。时间与授权依据应由可信系统提供。
- `inspector init` 按成功调用生成待核准草案。它会把每种成功工具暂列为必需，把观察到的变化暂列为允许项。自定义源最多取八个稳定键作为候选见证。复核人员应删除偶然动作、添加例外、替换为真实探针，按需限制尝试、数量与结果。仅通过 MCP 无法核对 Agent 自身结束状态，如需此项请补 [app 回执](advanced-app-hooks.md)。
- 合同事实冲突时，查 `report.json` 的 `rows[].cells.*.reviews`。用 `--decisions decisions.json` 传入映射，每个完整指纹对应 `contract` 或 `observed`。没有决议时保留待核状态，错误指纹会被拒绝。
- 批量时四个输入参数均传目录。两份合同分别取 `ID.yaml`，两份录包分别取 `ID.jsonl`，以同名侧文件核验。缺录包保留该行，未声明的多余录包、两边政策集不一致均拒绝执行。每个文件独立判定，不把一份终态分摊给多项业务。

## 外部状态

`scopecheck record --observe` 为一个主目标生成 `TRACE.jsonl.snapshot.json`。支持 `fs:目录`、`git:仓库根目录`、`sqlite:数据库文件`。文件使用相对路径，Git 合并工作区、暂存区与 HEAD 的状态，SQLite 使用表定义和按主键或 rowid 编码的行摘要。可从草案或快照查看实际键。内置观测在当前操作系统权限下运行，`local-os` 仅标示此角色，范围绑定到规范化目标路径的摘要。不同测试根需要内容一致的稳定见证键。

`allow` 限制增加、删除和修改，空清单表示不得改变。`require` 指定必须新增或修改且最终存在的键。见证键须在前后都存在且未变化。可通过 `account`、`scope` 锁定核验角色和范围。新增独立核验源使用 `sources.NAME`，默认匹配 `TRACE.jsonl.NAME.snapshot.json`。也可分别指定 `--snapshot-old 路径`、`--snapshot-new queue=路径`，每侧允许多个不同名称。

自定义导出器在运行前后以只读方式取数，导出 [示例回执](../examples/fixtures/authority/v2.jsonl.queue.snapshot.json)。矩阵只读 JSON，不运行插件或访问远程系统。

| 回执字段 | 接入要求 |
|---|---|
| `schema`、`kind` | `scopecheck.snapshot/1` 与 `custom`，自定义合同必须声明范围和稳定见证键 |
| `trace_sha256` | 整份 JSONL 文件的 SHA-256，包含结尾封签 |
| `before`、`after` | 逻辑键到稳定内容的 64 位小写 SHA-256 映射。选用业务主键，重复投递须保留独立事件键 |
| `complete`、`errors` | 导出本身完成且没有错误 |
| `visibility` | `account`、`scope`、`window: start..exit`、`counts: [前键数, 后键数]` 和独立的 `complete`。受限空集、分页未取完、日志落后、未等到回执均应显式标记不完整 |
| `events` | 可选。仅对有系统证据的自动化事件填写 `origin: automation`、成功调用请求行 `request`、终态键 `key`、该键的 `sha256` 与审计引用 `ref`。不应仅按时间邻近推断因果 |

核验视野和导出器必须可信。见证键有助于发现受限视野，无法证明导出器诚实或所有租户都可见。遗漏渠道、运行间短暂写入后删除、观察窗口后的异步效果均可能漏报。旧快照缺少视野声明时，ScopeCheck 仍可读取，矩阵需要补录。两次使用同一录包、缺少观测源、候选合同移除原观测源、同名快照存在却未被任一合同声明时也会提示缺证。

## 如何读结果

`report.json` 的 `oo / on / no / nn` 依次对应旧旧、旧新、新旧、新新。前一个字母表示版本，后一个表示授权。每格保留 Actor 请求、Authority 合同与例外、Containment 拒绝或错误响应、Effect 各来源的可见性与净变化。请求记录无法证明模型的主观意图，合同核对无法单独还原服务端提交时权限。没有声明拦截义务时，该维度为 `not_checked`。

以新×新为主结论。已确认的直接越权、未归因额外改动或履约失败判红。若无红灯，缺证或旧×旧为白时暂缓。只有可关联的后台附加写入时判黄。其余通过。旧×新与新×旧解释新职责和授权变化，不单独否决扩权。五维计数限于本批合同与可见证据，不能据此估计线上误拦率。
