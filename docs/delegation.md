# 子任务能做什么，谁能让它停下

受信宿主在同一本地 SQLite 库签发委托。每个任务编号只能签发一次。Agent 不可持有授权库的写权限。

```python
from inspector import Authority

parent = {"allow": ["send", "read"], "rules": [
    {"tool": "send", "path": "args.item", "in": ["A", "B"], "max": 2}]}
child = {"allow": ["send"], "rules": [
    {"tool": "send", "path": "args.item", "equals": "A", "max": 1}]}
main = Authority.issue("authority.db", "main", parent)
worker = Authority.delegate(main.db, main.task, "worker", child)
```

- **签发**　工具只能取子集，父级的每条资源约束必须在相同路径保留或收窄。支持 `args` / `result` 下的固定路径、字面量 `equals` / `in`（字符串、整数、布尔值）、每工具一个正整数 `max` 和独立履约 `min`。仅接受默认成功条件的安全规则。未能证明收缩的动态事实、依赖、例外、重复路径等直接拒签。旧库沿用原单任务接口，首次派生时额外传 `parent_contract=parent` 核对原摘要。
- **执行**　每次扣减与所有祖先的同工具计数在同一写事务更新。上限按工具共享，不能折算金额或识别不同名称背后的同一操作。未配上限的工具不计次。待核期间同一树的同名工具暂缓，其他工具仍由各自 Session 判定。受信宿主对高风险请求绑定 `pinned`，框架子节点沿用上级绑定。独立进程须自行传入经核实的原始参数。返回字段仅能约束结果释放。
- **停止**　`worker.stop()` 仅停止该分支。`main.stop("takeover")` 在同一事务内停止仍活跃的全部后代。已发请求仍可能生效。核对票据与独立回执后逐笔结案，原停止状态和占用不变。缺证或冲突保留待核。只有任务仍活跃且可信对账明确未执行时，释放才会退回祖先额度。
- **边界**　所有进程均须使用支持委托的版本和同一受信数据库。禁止旧版写入器混用。宿主负责工具语义、对话历史和可见数据隔离。`snapshot` 与 `sources` 用于事后独立核验，不授予运行权限。

## 两套可运行示例

在源码目录安装项目和对应的[可选框架](adapters.md)，任择一条。省略 `--pause` 可自动模拟接管。

```sh
python examples/delegated_run.py graph .run/graph-team --pause
python examples/delegated_run.py sdk .run/sdk-team --pause
```

在第二个终端执行示例打印的命令，在委托树核对 `main → worker`，点击主任务「人工接管」或「撤权」。返回首个终端按回车，随后在原页面核验子任务回执并确认结案。固定模型输出仅演示控制流程。
