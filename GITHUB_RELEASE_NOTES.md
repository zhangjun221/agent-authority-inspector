# Agent Authority Inspector 2.3.0rc1

**本地候选，待审。** 从源码目录运行 `python -m pip install .`，再运行 `inspector ui`。Python 3.10+，运行时仅依赖 PyYAML。

- [控制台](docs/console.md) 支持查看四格证据、撤权与人工接管。本地工作区独立运行，外部报告和交接单只读。
- [人工结案](docs/handover.md) 在停止后核对迟到回执。原授权保持停止，缺证不重发。
- [执行前复查](docs/recheck.md) 检查批准条件。已发请求只有取得接收端可信封存证明后，才能重新申请独立批准。

## English

Local candidate for review. Run `python -m pip install .` from source, then `inspector ui`. Python 3.10+ with PyYAML only. [Quickstart](README.en.md)

- Review four evidence layers, take over a local exercise and resume human settlement after a restart. Imported reports and handovers stay read-only.
- Use `inspector recheck` before dispatch. A fresh approval for a pending attempt requires trusted proof that the old request cannot take effect. A timeout is insufficient.
- Bind high-risk actions to the original request and verify effects independently. [Prior model failures and offline replay](docs/session-validation.md)

## 审定前核对

- [ ] 从干净源码安装，运行 Python 3.10 和 3.12 全量测试。
- [ ] 检查四格复验、停止后结案、旧票迟到登记与并发执行。
- [ ] 复核发布文件、依赖、历史引用和版本号。正式发布另行审定。
