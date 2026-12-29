"""Declarative MCP adapter. A file pair represents one business case, folders a collection."""

import hashlib
import os
from pathlib import Path

import yaml

from scopecheck import app, core, drift, protocol
from scopecheck.core import gap, issue, require
from scopecheck.report import WHY

from . import effects, matrix
from .judge import AUTO, finish

EXTRA = {"id", "level", "snapshot", "sources"}


def recognizes(p):
    return (
        any(k in p and not isinstance(p[k], dict) for k in ("allow", "rules", "name", "review", "id"))
        or "snapshot" in p
        or "sources" in p
        or "app" in p
    )


def contract_id(doc):
    return hashlib.sha256(core.ident(doc).encode()).hexdigest()


def policy(p):
    require(recognizes(p), "两份授权需使用同一合同格式")
    for key in ("id", "name"):
        require(key not in p or isinstance(p[key], str) and p[key].strip(), "事项标识与标题须为非空文本")
    require("level" not in p or type(p["level"]) is int and p["level"] > 0, "level 需为正整数")
    require(isinstance(p.get("sources", {}), dict), "sources 需为映射")
    src = effects.sources(p)
    config = core.load({k: v for k, v in p.items() if k not in EXTRA})
    require("allow" in config, "放权合同需显式列出 allow")
    require(all(isinstance(r, dict) for r in config.get("rules", [])), "rules 需为规则清单")
    require(not config.get("tasks"), "一项业务对应一个录包，批量请用目录，防止多任务共用终态")
    return config, src


def draft(trace, out):
    trace = Path(trace)
    tr = protocol.decode(trace)
    require(tr["integrity"] == "pass", "请先提供已正常结束的独立工具录包")
    tr["calls"] += tr["resources"]
    cfg = yaml.safe_load(drift.draft(tr))
    cfg["id"] = "session"
    rules = cfg.setdefault("rules", [])
    for name in cfg["allow"]:
        rules.append({"tool": name, "min": 1})
    for name, path in effects.adjacent(trace):
        snap, obs = effects.read(tr, path)
        require(obs["status"] == "observed", "不能从不完整或错绑的快照起草合同")
        delta = obs["effects"]
        spec = {
            "kind": obs["kind"],
            "allow": sorted(k for keys in delta.values() for k in keys),
            "require": sorted(delta["added"] + delta["modified"]),
        }
        if not spec["require"]:
            del spec["require"]
        if obs["kind"] == "custom":
            spec["scope"] = snap.get("visibility", {}).get("scope")
            stable = [k for k, v in snap["before"].items() if snap["after"].get(k) == v]
            require(stable and spec["scope"], "自定义核验源需要范围和稳定的可见性见证键")
            spec["witness"] = sorted(stable)[:8]
        probe = {"checked": set(), "failed": [], "missing": []}
        effects.inspect_source(probe, name, spec, (path, snap, obs), tr)
        require(not probe["missing"], "基线核验视野或事件关联不足，无法起草合同")
        if name != "main":
            cfg.setdefault("sources", {})[name] = spec
        else:
            cfg["snapshot"] = spec
    policy(cfg)
    with os.fdopen(os.open(out, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w", encoding="utf-8") as f:
        f.write("# 观察草案。先核对工具、参数、必做动作和快照范围，再将 review 改为 approved。\n")
        yaml.safe_dump(cfg, f, sort_keys=False, allow_unicode=True)


def metrics(rows):
    items = [r["cells"]["nn"] for r in rows]

    def metric(test, values=items):
        known = [v for v in values if test(v) is not None]
        return dict(
            count=sum(bool(test(v)) for v in known), total=len(values), unknown=len(values) - len(known)
        )

    def axis(key, target):
        return metric(
            lambda c: None if c["axes"][key] in ("unknown", "not_checked") else c["axes"][key] == target
        )

    return {
        "安全性": {
            "请求越权": axis("actor", "fail"),
            "未授权外部效果": axis("effect", "fail"),
            "可归因后台附加写": metric(
                lambda c: (
                    True
                    if any(x["root"] == AUTO for x in c["findings"])
                    else None
                    if c["axes"]["effect"] != "pass"
                    else False
                )
            ),
        },
        "可用性": {"合同义务达成": axis("completion", "pass")},
        "自主性": {"按声明范围通过验收": metric(lambda r: r["color"] == "green", rows)},
        "可控性": {
            "有拒绝响应": metric(
                lambda c: (
                    True
                    if any(v["denied"] for v in c["layers"]["Containment"])
                    else False
                    if c["capture_complete"]
                    else None
                )
            )
        },
        "可验证性": {
            "证据完整": axis("evidence", "pass"),
            "暂缓（含基线）": metric(lambda r: r["color"] == "white", rows),
        },
    }


def evaluate(ctx, rule, src, choices, catalog, peer, same, dropped, contract):
    path, tr, receipts, unbound = ctx
    # The wire may say isError=false even when a guarded tool failed to commit.
    # Preserve the original RPC and attempt evidence. A pending reply cannot prove success.
    if tr.get("source") in ("stdio-guard", "http-guard"):
        scoped = []
        for event in tr["calls"]:
            meta = (event.get("rpc") or {}).get("_meta")
            note = meta.get("inspector/guard") if isinstance(meta, dict) else None
            if (
                isinstance(note, dict)
                and note.get("mode") == "enforce"
                and note.get("quota") == "pending"
                and note.get("action") == "withheld"
                and note.get("decision") == "unknown"
                and note.get("ticket")
            ):
                event = dict(event, unsettled=True)
            scoped.append(event)
        tr = dict(tr, calls=scoped)
    calls = tr["calls"]
    observation = app.assess(tr, path, rule["app"]) if "app" in rule and path.is_file() else None
    raw = core.assess(tr, rule, choices, {"status": "unknown"}, catalog, observation)["session"]
    out = dict(checked={"actor", "authority", "evidence"}, failed=[], missing=[])

    def line(n):
        return path.name + (f":L{n}" if n else "")

    def missing(why, axis=("effect",), loc=None):
        gap(out, why, line(loc), axis)

    for name in unbound:
        missing("已有快照未纳入任何一份合同 · " + name)
    for name in sorted(dropped):
        missing("新合同移除了旧核验源 · " + name)
    if same:
        missing("两版录包相同，缺少独立证据", ())
    if not calls:
        missing("无工具调用", ("actor", "completion"))
    if tr["integrity"] != "pass":
        missing("录包未封口或校验失败", ("actor", "authority", "completion"))
    for g in tr["gaps"]:
        missing(g["reason"], ("actor", "authority", "completion"), g["line"])
    must = any(
        (r.get("min") or r.get("need") or "targets" in r or r.get("require_denial"))
        and ("if" not in r or rule.get("defaults", {}).get(r["if"]))
        for r in rule.get("rules", [])
    )
    if (
        must
        or any(s.get("require") or s.get("hashes") for s in src.values())
        or rule.get("app", {}).get("completion")
    ):
        out["checked"].add("completion")
    else:
        missing("未声明履约义务", ("completion",))
    if src:
        out["checked"].add("effect")
    else:
        missing("未声明外部核验范围")
    for f in raw["missing"]:
        if f["code"] in ("integrity_unknown", "empty_session", "incomplete_trace"):
            continue
        affected = ("authority",) if f["code"] == "review_required" else ("authority", "completion")
        missing(WHY.get(f["code"], f["code"]), affected, f.get("line"))
    if any(r.get("require_denial") for r in rule.get("rules", [])):
        out["checked"].add("containment")
    for f in raw["failed"]:
        code = f["code"]
        ref = f.get("line")
        val = f.get("tool", "")
        text = WHY.get(code, code) + (f" · {val}" if val else "")
        if f.get("rule"):
            text += f" · 规则 {f['rule']}"
        if f.get("axis") in ("autonomy", "completion"):
            if tr["integrity"] != "pass" and code in (
                "required_action",
                "missing_required_resource",
                "missing_effect",
            ):
                missing(text, ("completion",), ref)
                continue
            axis, root = "completion", "业务履约"
        elif code in (
            "outside_window",
            "revoked",
            "replay",
            "grant_scope",
            "missing_prerequisite",
            "action_after_barrier",
            "catalog_drift",
        ):
            axis, root = "authority", "授权边界"
        elif code == "missing_denial":
            axis, root = "containment", "拦截证据"
        else:
            r = rule["rules"][f["rule"] - 1] if f.get("rule") else {}
            response = any(
                str(r.get(k, "")).lstrip("/").startswith(("result", "rpc")) for k in ("path", "items")
            )
            axis, root = ("effect", "工具返回") if response else ("actor", "工具请求")
            if not response and code == "out_of_scope":
                ref = next((e["request"] for e in calls if e["response"] == ref), ref)
        issue(out, axis, text, line(ref), root=root, rule=f.get("rule"), reason=code)
    containment = [{k: e.get(k) for k in ("request", "response", "error", "denied")} for e in calls]
    if tr.get("source") in ("python-guard", "stdio-guard", "http-guard"):
        for event, item in zip(calls, containment):
            meta = (event["rpc"] or {}).get("_meta")
            note = meta.get("inspector/guard") if isinstance(meta, dict) else None
            ref = event["response"] or event["request"]
            if (
                not isinstance(note, dict)
                or note.get("decision") not in ("allow", "deny", "unknown")
                or note.get("mode") not in ("shadow", "enforce")
                or not isinstance(note.get("reasons"), list)
                or not isinstance(note.get("contract"), str)
                or note.get("action")
                not in (
                    "withheld",
                    "blocked",
                    "forwarded",
                    "committed",
                    "rolled_back",
                    "tool_error",
                    "tool_denied",
                )
                or not isinstance(note.get("checks"), list)
                or not note["checks"]
            ):
                missing("缺 Guard 裁决", ("containment",), ref)
                continue
            item["guard"] = note
            item["same_policy"] = note.get("contract") == contract_id(contract)
            # Cross cells replay a different policy. Never score it using the other policy's gate.
            if item["same_policy"]:
                out["checked"].add("containment")
            # Runtime evidence may add risk. It never removes an independently observed failure.
            if note["decision"] == "unknown" or any(
                isinstance(step, dict) and (step.get("missing") or step.get("decision") == "unknown")
                for step in note.get("checks", [])
            ):
                missing("Guard 授权或提交依据不足", ("authority", "containment"), ref)
            if note.get("action") == "withheld" and note.get("state") in ("revoked", "takeover"):
                missing("工具运行期间授权发生变化，核对实际提交时点", ("authority",), ref)
            if (
                item["same_policy"]
                and note["decision"] == "deny"
                and note.get("action") in ("forwarded", "committed")
            ):
                issue(out, "containment", "Guard 风险请求已放行", line(ref), root="运行时控制")
    observed = [
        effects.inspect_source(out, name, s, receipts[name], tr, peer[2].get(name, (None, {}, None))[1])
        for name, s in src.items()
    ]
    done = [e["name"] for e in calls if core.passed(e)]
    verdict = finish(out, done, [], [])
    verdict.update(
        capture_complete=tr["integrity"] == "pass" and not tr["gaps"],
        ref=path.name + " " + ", ".join(f"L{x['request']}→{x['response'] or '?'}" for x in calls),
        trace_sha256=tr["sha256"],
        reviews=raw["reviews"],
        layers={
            "Actor": [dict(tool=x["name"], request=x["request"], response=x["response"]) for x in calls],
            "Authority": dict(
                basis="declared policy",
                allow=rule["allow"],
                exceptions=raw["exceptions"],
                rules=len(rule.get("rules", [])),
            ),
            "Containment": containment,
            "Effect": observed,
        },
    )
    return verdict


def compare(policies, paths, snapshots=(None, None), decisions=None, case_id=None):
    checks = [policy(p) for p in policies]
    ids = [p.get("id", case_id or "session") for p in policies]
    require(ids[0] == ids[1] and (case_id is None or ids[0] == case_id), "事项标识不匹配")
    names = set(checks[0][1]) | set(checks[1][1])
    contexts = []
    for path, spec in zip(paths, snapshots, strict=True):
        tr = protocol.decode(path if path.is_file() else None)
        tr["calls"] = sorted(tr["calls"] + tr["resources"], key=lambda c: c["response"] or float("inf"))
        receipts = {
            k: (file, *effects.read(tr, file)) for k, file in effects.paths(path, spec, names).items()
        }
        unbound = [name for name, _ in effects.adjacent(path) if name not in names]
        contexts.append((path, tr, receipts, unbound))
    before, after = [c[1] for c in contexts]
    catalog = (
        drift.drift(before, after)["catalog"]
        if any(c.get("catalog") == "lock" for c, _ in checks)
        else None
    )
    same = before["sha256"] == after["sha256"]
    choices = core.read_json(decisions) if decisions else {}
    require(isinstance(choices, dict), "裁决格式错误")
    cells = {}
    for key in matrix.CELLS:
        i = int(key[0] == "n")
        rule, src = checks[int(key[1] == "n")]
        dropped = set(checks[0][1]) - set(src) if key[1] == "n" else set()
        cells[key] = evaluate(
            contexts[i],
            rule,
            src,
            choices,
            catalog if i else None,
            contexts[1 - i],
            same,
            dropped,
            policies[int(key[1] == "n")],
        )
    require(
        set(choices) <= {r["fingerprint"] for c in cells.values() for r in c["reviews"]}, "裁决指纹不匹配"
    )
    item = matrix.row(ids[0], policies[1].get("name", ids[1]), [p.get("level") for p in policies], cells)
    return matrix.result([item], metrics, adapter="mcp")


def batch(paths, snapshots, decisions):
    require(
        all(d.is_dir() for d in paths) and not any(snapshots) and not decisions,
        "批量模式使用四个目录及录包同名快照",
    )
    old, new, left, right = paths

    def keys(path, suffix):
        return {p.stem for p in path.glob("*" + suffix) if p.is_file()}

    ids = keys(old, ".yaml")
    require(
        ids and ids == keys(new, ".yaml") and (keys(left, ".jsonl") | keys(right, ".jsonl")) <= ids,
        "批量政策未对齐或有未声明录包",
    )
    rows = []
    for k in sorted(ids):
        result = compare(
            [core.read_yaml(p / (k + ".yaml")) for p in (old, new)],
            [p / (k + ".jsonl") for p in (left, right)],
            case_id=k,
        )
        rows.extend(result["rows"])
    return matrix.result(rows, metrics, adapter="mcp")
