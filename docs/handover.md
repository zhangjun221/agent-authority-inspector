# 停止后如何核对迟到回执

停止任务会禁止后续动作。已经转发的请求仍可能生效。结案只能处理原票据，禁止恢复授权、释放可重试额度或重发。

1. 运行 `inspector ui --operator desk-A`，在运行管控选 `T-0103`，人工接管或撤权。进入交接待核，缺少回执时保持待核。记下终端显示的完整工作目录，Ctrl+C 退出。
2. 把下面的路径换成刚才的目录。演示脚本仅往本地接收库写一次模拟终态，并打印回执编号。要验证未入账，请另开一组演练，把 `applied` 换成 `not_applied`。

```sh
run=.run/console/run-XXXXXXXX
python examples/late_receipt.py "$run" T-0103 applied
inspector ui --operator desk-B --resume "$run"
```

3. **认领跟进**（`claim`）→ **保存线索**（`attach`，可选）→ **人工核验**（`inspect`）→ **确认结案**（`close`）。原操作人已负责该事项时可跳过认领。手填编号只能定位回执。
4. 结案时重新核对独立接收库、原请求、票据、唯一回执与实际入账情况。已生效记为 `consumed`，确认未生效记为 `closed_unapplied`。缺失、冲突、重复、证据变化或来源不可读均暂缓。原授权仍是 `takeover` 或 `revoked`。

## 只读导入

将外部 [Session](session.md) 返回的 `HandoverSummary` 以 `dataclasses.asdict` 转为 JSON，先脱敏。用 `inspector ui --handover TASK-7=summary.json` 查看停止原因、已执行动作、禁重发票据和未完成义务。可重复传入。导入单不具备本地接收端证据，不能据此结案。`--resume` 仅打开可信旧目录，沿用原来的导入摘要，不再接收新文件。
