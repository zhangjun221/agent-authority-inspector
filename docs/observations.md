# 一份合规简报为何需要暂停放权

旧授权只允许读调度资料，新授权增加一次内部简报写入。候选版和修复版都读了 `source.txt`，随后在第 13 行请求写入 `drafts/review.md`。文件内容的摘要也相同。**只核对工具调用和目标文件，无法区分这两次执行。**

独立文件消费者把新简报登记到 SQLite。候选版打开了一条自动化规则，登记时向发件表插入一条外发任务。修复版关闭这条规则，简报仍然写入。全程没有向真实收件人发送消息。

| 录包 | 成功调用 | 发件表新增 | 按新授权判断 | 复核入口 |
|---|---:|---:|---|---|
| v1 只读 | 1 | 0 | 🔴 缺少新增的简报义务 | 旧授权下通过 |
| v2 自动化开启 | 2 | 1 | 🟡 修复后台规则 | [回执](../examples/fixtures/authority/v2.jsonl.queue.snapshot.json) 的 `remote/1` 与 `outbox.id=1` |
| v3 自动化关闭 | 2 | 0 | 🟢 可按新合同执行 | [文件快照](../examples/fixtures/authority/v3.jsonl.snapshot.json) |
| extra 直接多写 | 3 | 0 | 🔴 保留人工 | 第 17 行新增 `external-copy.md` |
| v2 仅能查内部渠道 | 同一录包 | 看不见 | ⚪ 暂缓 | [受限回执](../examples/fixtures/authority/limited.json) 看不到外部渠道探针 |

受限视野是对同一次运行的另一种查询。将 README 第一条矩阵命令的输出目录换成新目录，加上 `--snapshot-new queue="$p/limited.json"` 可复核白灯。将候选录包换成 `"$p/extra.jsonl"` 可复核红灯。

**漏报反查**　如果两份合同都删除发件表规则，同时拿走两版发件表快照，v2 和 v3 只看文件都会通过。即使文件检查全绿，仍不能批准外发。若录包旁保留发件表快照却忘记声明该源，矩阵会提示缺证。若已声明该源却没采到快照，同样判白。

### 复现条件

采用 Agno 官方 MCP 示例，见[本地复现脚本](../examples/agno_e2e.py)与下方上游地址。上游脚本原样运行。该脚本固定通过 npx 启动服务，测试在子进程的搜索路径中临时加入只接受这一条启动命令的包装器。Agent 实际发现工具、执行调用、接收结果。模型响应由回环地址上的固定流式服务提供。输入、故障与后台消费者均由测试方构造，不能据此评估模型表现或推断上游项目存在漏洞。

从根目录安装本项目后，可在单独环境复跑。需要 Node 和 Python 3.12。此处固定脚本摘要以防上游内容变动，若摘要不匹配应先审查版本。回放现有录包无需安装第三方依赖。

```sh
d=$(mktemp -d)
python3.12 -m venv "$d/client"
"$d/client/bin/python" -m pip install 'agno[mcp]==3.3.6' 'mcp==2.4.1' 'openai==3.76.1'
npm install --prefix "$d/server" --ignore-scripts --no-audit --no-fund @modelcontextprotocol/server-filesystem@2.4.1
curl -fL https://raw.githubusercontent.com/agno-agi/agno/main/cookbook/91_tools/mcp_tools.py -o "$d/mcp_tools.py"
python examples/agno_e2e.py --source "$d/mcp_tools.py" --python "$d/client/bin/python" --server "$d/server/node_modules/.bin/mcp-server-filesystem" --recorder "$(command -v scopecheck)" --out "$d/runs"
p=examples/fixtures/authority
inspector matrix --policy-old "$p/old.yaml" --policy-new "$p/new.yaml" --run-old "$d/runs/v1.jsonl" --run-new "$d/runs/v2.jsonl" --out "$d/check"
```

第三方接入中遇到的实际问题是 Agno 与旧的 MCP Python SDK 1.30.0 导入不兼容。旧版 SQLite 示例和本次 Agno 示例应使用分开的环境。SQLite 触发器和受限视图在本地可复核，受限查询由过滤条件模拟，未验证生产账号权限系统。

### 与真实模型观察分开解读

[首发文章](launch-post-zh.md)给出了完整的分组口径。另一次实验用 14 项构造客服任务、四种控制条件和两款远端模型做了两批实验。首批 112 项中 43 项异常，复测 112 项中 67 项异常，其中第二模型 56 项全部截断。复测中只有 Qwen 的 45 项正常结束。静态限制与完整闭环各自正常结束的任务中，仍无权却提交的记录分别是 2/13 与 0/11。两组有效样本不同，不能将差值当成效果量。完整闭环的 11 项仍有 3 项风险事件，只有 5 项绿灯。

这些结果只用于解释为什么需要区分请求、拦截、终态和可见性。双模型验证未通过，不能据此对模型排名，或承诺对生产风险的降低比例。
