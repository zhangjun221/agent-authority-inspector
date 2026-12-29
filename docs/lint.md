# 签发前检查合同

```sh
p=examples/fixtures/authority
inspector lint "$p/new.yaml" --trace "$p/v3.jsonl" --strict
```

`from inspector import lint` 后调用 `lint(policy, trace=None)`，可传合同字典或 YAML 路径。每条结果包含 `severity`、`code`、`location`、`message`。CLI 无问题返回 0，错误返回 1。仅有警告默认返回 0，加 `--strict` 返回 1。命令只读本地文件，不调用工具。

- **阻断**　未核准的 `review: required`、无效合同、空规则、非正上限、次数冲突、必达成功动作未授权、同一适用条件和路径的常量 `equals` 冲突。明确禁止的动作也会命中零上限检查，请结合用途复核。
- **提醒**　重复规则、疑似写操作缺少外部源或必达终态。写入识别依赖常见名称和工具注解，可能误判或漏掉自定义名称。`rules[].min` 约束调用次数。`snapshot.require` 或 `sources.<name>.require` 列出该源 `allow` 内必须变化的键。单有 `max: 1` 或允许写入无法发现零写入。
- **可选录包**　按实际工具调用核对 `args`、解码后的 `result` 和 `rpc` 路径。完整样本全部缺字段，或拿整个对象与标量比较，会提示错误。仅发现工具、没有成功返回或部分缺失会告警。条件和可选字段需用业务样本复核。检查不会打印返回值，不会推断任意变量、嵌套行转换或所有后台副作用。

通过静态检查后仍需 [独立核验实际效果](mcp-matrix.md)。
