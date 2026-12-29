# Agent Authority Inspector 2.2.0

MIT · Python 3.10+ · PyYAML

## 中文

- 新增 `inspector lint policy.yaml --trace baseline.jsonl --strict`，在签发前检查必达终态、规则冲突和录包字段。`--trace` 与 `--strict` 均可选。
- `Session` 在推理和工具分发前复核授权，遇撤权或接管停止并交接。待核时暂停写入，受阻时保留独立合法工作并生成请示。
- 修复 Python 3.10 下 SQLite 同事务 Guard 的授权回调清理故障。工具仍不能私自提交、回滚或修改授权账本。

**高风险写入前提**　付款、退款或外发前，受信宿主须从原始请求绑定完整参数（`pinned`），并让所有动作经过 Session 与 Guard。无法确定原始目标时保留人工。写入后由独立回执核对实际对象、金额或内容、次数与终态。缺证则待核，禁止自动重试或改参重发。

**验证边界**　8 对合成工单各运行一次，使用真实模型和本地 SQLite。撤权与接管后立即停手由 0/2 提升到 2/2。Session 组也出现两笔客户未请求的改付，以及一次把待核误报为未付款。16 次任务中 3 次轮次耗尽、1 次响应校验异常。修补后离线复放，原输入拦下 1/2 笔改付，宿主另行绑定原始参数后拦下 2/2。未补跑模型，不能推断新的模型选择或答复准确率。

[安装与示例](https://github.com/zhangjun221/agent-authority-inspector/blob/v2.2.0/README.md) · [合同体检](https://github.com/zhangjun221/agent-authority-inspector/blob/v2.2.0/docs/lint.md) · [执行前提](https://github.com/zhangjun221/agent-authority-inspector/blob/v2.2.0/docs/session.md) · [原始结果与离线复放](https://github.com/zhangjun221/agent-authority-inspector/blob/v2.2.0/docs/session-validation.md)

## English

Run `inspector lint` before issuing a policy. Use `Session` to check live authority before inference and dispatch, hand off on revocation or takeover, pause writes during reconciliation and preserve independent work. This release also fixes SQLite authorizer cleanup on Python 3.10 while preserving transaction and ledger protection.

**High-risk writes require two controls.** A trusted host must bind the full original payment, refund or outbound request with `pinned` and route each call through Session and Guard. Require human approval if the original target cannot be established. Verify the recipient, amount or content, count and final outcome independently. Keep uncertain actions pending. Never automatically resend or substitute arguments.

**Evidence limits.** A live model ran eight paired synthetic tickets against local SQLite, once per arm. Immediate stops improved from 0/2 to 2/2. Session also made two unintended payments and incorrectly described a pending payment as unpaid. Three of 16 tasks hit the turn limit and one response failed validation. Replaying fixed actions blocked 1/2 substitutions with the original inputs and 2/2 with added trusted request binding. The model was not rerun after the fix.

Download the tagged source and run `python -m pip install .` from the extracted directory. [Quickstart](https://github.com/zhangjun221/agent-authority-inspector/blob/v2.2.0/README.en.md) · [Changelog](https://github.com/zhangjun221/agent-authority-inspector/blob/v2.2.0/CHANGELOG.md)
