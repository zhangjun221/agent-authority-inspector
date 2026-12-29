"""Lint existing Inspector contracts. Never replay calls or print observed values."""

import re
from pathlib import Path

from scopecheck import core, protocol
from .mcp import policy as parse

_WRITES = set(
    """add append archive book cancel charge close commit create credit delete dispatch
edit email execute export insert issue mail modify move mutate note notify pay payment post publish
push refund remove rename replace reply save send set submit transfer update upload upsert write""".split()
)


def _writes(name, tools):
    hints = tools.get(name, {}).get("annotations")
    if isinstance(hints, dict) and (
        hints.get("readOnlyHint") is False or hints.get("destructiveHint") is True
    ):
        return True
    words = re.sub(r"([a-z])([A-Z])", r"\1_\2", name).lower()
    return bool(_WRITES.intersection(re.split("[^a-z]+", words)))


def _variable(v):
    return isinstance(v, str) and v.startswith("$")


def _static(doc, sources, tools, error, warn):
    allowed = set(doc["allow"])
    if not allowed and not sources:
        error("empty", "allow", "没有可执行工具或核验源")
    if len(allowed) != len(doc["allow"]):
        warn("duplicate", "allow", "重复工具名")
    if doc.get("review") == "required":
        error("review", "review", "尚未人工复核，请核准合同后再标记 approved")
    writes = {n for n in allowed if _writes(n, tools)}
    if writes and not sources:
        warn("unobserved", "sources", "疑似写操作缺少 snapshot 或 sources，无法独立核验")
    if writes and not any(s.get("require") for s in sources.values()):
        warn("missing_require", "sources", "缺少必达终态 require，零写入也可能通过。min 只约束调用")
    seen, limits, equals = set(), {}, {}
    for i, r in enumerate(doc.get("rules", []), 1):
        key = core.ident(r)
        loc, name = f"r{i}", r["tool"]
        if key in seen:
            warn("duplicate", loc, "重复规则")
            continue
        seen.add(key)
        lo, hi = r.get("min", 0), r.get("max")
        if type(lo) is int and lo < 0 or not _variable(lo) and type(lo) is not int:
            error("minimum", loc, "min 需为非负整数或变量")
        if hi == 0:
            error("zero_max", loc, "max 为零，检查该动作是否应被禁止")
        if name not in allowed:
            if type(lo) is int and lo > 0 and r.get("when", "success") == "success":
                error("outside_allow", loc, "必达工具未在 allow 中声明")
            elif not r.get("require_denial"):
                warn("outside_allow", loc, "工具不在 allow 内，请确认是否为拒绝测试")
        after = r.get("after")
        if after and type(lo) is int and lo > 0:
            dep = after if isinstance(after, dict) else {"tool": after}
            if dep.get("when", "success") == "success" and dep["tool"] not in allowed:
                error("prerequisite", loc, "必达步骤依赖 allow 外的成功动作")
        group = (name, r.get("when", "success"), core.ident(r.get("if")))
        low, high = limits.get(group, (0, float("inf")))
        if type(lo) is int:
            low = max(low, lo)
        if type(hi) is int:
            high = min(high, hi)
        if high < low:
            error("counts", loc, "同一工具最少次数大于最多次数")
        limits[group] = low, high
        if r.get("in") == [] and not r.get("grant"):
            error("empty_scope", loc, "范围为空且没有例外批准")
        if "equals" in r and not _variable(r["equals"]) and "grant" not in r:
            k = (group, r.get("items"), r["path"])
            if equals.setdefault(k, core.ident(r["equals"])) != core.ident(r["equals"]):
                error("conflict", loc, "同一适用条件与字段的 equals 相互冲突")


def _present(value):
    if isinstance(value, list):
        return any(_present(x) for x in value)
    return not core.absent(value)


def _baseline(doc, tr, error, warn):
    calls = tr["calls"] + tr["resources"]
    if tr["integrity"] != "pass":
        warn("incomplete", "trace", "录包不完整，无法证明未观察到的字段不存在")
    observed = {e["name"] for e in calls}
    for name in sorted(set(doc["allow"]) - observed):
        if name not in tr["tools"]:
            warn("unseen_tool", "allow", f"{name} 未出现在基线清单或调用中")
        else:
            warn("no_sample", "allow", f"{name} 仅发现，未实际调用")
    rules = [(f"r{i}", r) for i, r in enumerate(doc.get("rules", []), 1)]
    rules.extend((f"facts.{k}", f) for k, f in doc.get("facts", {}).items())
    for loc, r in rules:
        all_calls = [e for e in calls if e["name"] == r["tool"]]
        grant = r.get("grant", {})
        paths = [r.get(k) for k in ("path", "items", "denial")]
        paths += [*grant.get("match", {}), *r.get("collect", []), grant.get("at")]
        for path in dict.fromkeys(paths):
            if path is None:
                continue
            if not isinstance(path, str) or not path:
                error("path", loc, "路径必须是非空字符串")
                continue
            root = re.split(r"[./\[]", path.lstrip("/"))[0]
            if root not in ("args", "result", "rpc"):
                continue
            samples = (
                all_calls
                if root == "args"
                else core.candidate(
                    calls, r["tool"], "response" if r.get("when") == "response" else "success"
                )
            )
            if not samples:
                warn("no_sample", loc, f"{path} 缺少可用样本")
                continue
            values = [core.select(e, path) for e in samples]
            present = [v for v in values if _present(v)]
            if not present:
                severity = error if tr["integrity"] == "pass" and "if" not in r else warn
                severity("missing_path", loc, f"{path} 在可用样本中均缺失，请核对路径")
            elif len(present) < len(samples):
                warn("partial_path", loc, f"{path} 仅在部分样本出现")
            if path == r.get("path") and "equals" in r and not _variable(r["equals"]) and present:
                expected = isinstance(r["equals"], dict)
                if all(not isinstance(v, list) and isinstance(v, dict) != expected for v in present):
                    error("shape", loc, f"{path} 与 equals 的对象层级不匹配，请核对返回子字段")


def lint(policy, trace=None):
    """Return findings (severity, code, location and message) for a mapping or YAML path."""
    findings = []

    def add(level):
        def emit(code, loc, msg):
            findings.append(dict(severity=level, code=code, location=loc, message=msg))

        return emit

    error, warn = add("error"), add("warning")
    try:
        doc = policy if isinstance(policy, dict) else core.read_yaml(policy)
        if isinstance(doc, dict) and "require" in doc:
            requested = doc["require"]
            if isinstance(requested, list) and not set(requested) <= set(doc.get("allow", [])):
                error("outside_allow", "require", "必达工具不在 allow 内")
            error("require_location", "require", "工具义务写入 rules[].min，终态键写入各核验源的 require")
            doc = {k: v for k, v in doc.items() if k != "require"}
        cfg, sources = parse(doc)
        tr = None
        if trace is not None:
            if not Path(trace).is_file():
                error("trace", "trace", "基线录包不存在")
            else:
                tr = protocol.decode(Path(trace))
        _static(cfg, sources, tr["tools"] if tr else {}, error, warn)
        if tr is not None:
            _baseline(cfg, tr, error, warn)
    except (ValueError, TypeError, OSError, IndexError, AttributeError, KeyError) as exc:
        message = str(exc) if type(exc) is ValueError and trace is None else "请检查合同或基线格式"
        error("invalid", "policy", message)
    return findings
