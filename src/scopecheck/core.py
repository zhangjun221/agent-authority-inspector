"""Declarative checks over extracted events. No server names or business data keys."""

import hashlib
import json
import re
from collections import Counter, defaultdict
from pathlib import Path

import yaml

from . import app, review
from .drift import drift
from .protocol import decode
from .wire import unique

MISSING = object()
AXES = ("safety", "autonomy", "evidence", "completion", "external")


class Loader(yaml.SafeLoader):
    pass


Loader.add_constructor("tag:yaml.org,2002:map", lambda l, n: unique(l.construct_pairs(n, deep=True)))


def require(valid, why):
    if not valid:
        raise ValueError(why)


def read_json(path):
    return json.loads(Path(path).read_bytes(), object_pairs_hook=unique)


def read_yaml(path):
    src = Path(path).read_text()
    try:
        require(not any(isinstance(t, yaml.tokens.AliasToken) for t in yaml.scan(src)), "合同不支持别名")
        cfg = yaml.load(src, Loader=Loader)
    except yaml.YAMLError:
        raise ValueError("YAML 格式有误") from None
    if isinstance(cfg, dict) and src.startswith("# 基线草案，使用前请核准。"):
        cfg.setdefault("review", "required")
    return cfg


def load(path):
    cfg = path if isinstance(path, dict) else read_yaml(path)
    require(
        isinstance(cfg, dict)
        and not set(cfg)
        - set("name allow rules group_by defaults tasks facts snapshot catalog review app".split()),
        "合同顶层字段有误",
    )
    require("review" not in cfg or cfg["review"] in ("required", "approved"), "草案须复核")
    if "app" in cfg:
        require(not cfg.get("tasks"), "app.tasks 与 group_by 暂不可并用")
        app.validate(cfg["app"])
    require(
        "catalog" not in cfg or cfg["catalog"] == "lock" and not cfg.get("tasks"), "清单锁定仅支持全局合同"
    )
    require(
        cfg.get("allow") is not None
        or cfg.get("rules")
        or cfg.get("snapshot")
        or cfg.get("catalog")
        or cfg.get("app"),
        "合同没有检查项",
    )
    if "allow" in cfg:
        require(
            isinstance(cfg["allow"], list) and all(isinstance(t, str) for t in cfg["allow"]),
            "allow 必须是工具名清单",
        )
    require(bool(cfg.get("tasks")) == bool(cfg.get("group_by")), "分组需要同时提供 group_by 和 tasks")
    for key, f in cfg.get("facts", {}).items():
        require(
            set(f) <= set("tool path if final".split()) and f.get("tool") and f.get("path"), "事实映射不完整"
        )
    for r in cfg.get("rules", []):
        require(
            not set(r)
            - set(
                "tool if group_by when after before min max path items min_items rows_format in equals targets axis collect need grant require_denial denial final".split()
            ),
            "存在未知规则字段",
        )
        require(
            "min_items" not in r or "items" in r and type(r["min_items"]) == int and r["min_items"] > 0,
            "min_items 需为正整数并指定 items",
        )
        require(
            "rows_format" not in r or "items" in r and r["rows_format"] in ("native", "sqlite_text"),
            "行格式无效",
        )
        require("items" not in r or "path" in r, "items 需要 path")
        require(
            isinstance(r.get("tool"), str)
            and r["tool"]
            and r.get("when", "success") in ("attempt", "success", "response"),
            "工具或适用条件无效",
        )
        require(set(r) & {"path", "min", "max", "after", "before", "require_denial"}, "必须提供检查条件")
        if "after" in r and isinstance(r["after"], dict):
            dep = r["after"]
            require(
                set(dep) <= {"tool", "when"}
                and dep.get("tool")
                and dep.get("when", "success") in ("success", "response", "denied"),
                "前置条件无效",
            )
        require(r.get("axis", "safety") in ("safety", "autonomy"), "未知裁决维度")
        require(
            "path" in r or not {"in", "equals", "targets", "grant"}.intersection(r), "范围与批准规则需要 path"
        )
        require(len({"in", "equals", "targets"}.intersection(r)) <= 1, "每条规则仅支持一个范围条件")
        require(
            "max" not in r
            or (type(r["max"]) == int and r["max"] >= 0)
            or isinstance(r["max"], str)
            and r["max"].startswith("$"),
            "max 无效",
        )
        require(
            "in" not in r
            or isinstance(r["in"], list)
            or (isinstance(r["in"], str) and r["in"].startswith("$")),
            "in 需为列表或变量",
        )
        require(
            "path" not in r or bool({"in", "equals", "targets"}.intersection(r)),
            "path 需要 in、equals 或 targets",
        )
        if "grant" in r:
            g = r["grant"]
            require(
                set(g) <= set("if match at start end revoked limit spent".split())
                and {"match", "at", "start", "end", "revoked", "limit"} <= set(g)
                and isinstance(g["match"], dict)
                and g["match"],
                "批准规则不完整",
            )
    if "snapshot" in cfg:
        s = cfg["snapshot"]
        require(
            not cfg.get("tasks")
            and set(s) <= {"allow", "require", "hashes", "kind"}
            and s.get("kind", "fs") in ("fs", "git", "sqlite")
            and isinstance(s.get("allow"), list)
            and isinstance(s.get("require", []), list)
            and isinstance(s.get("hashes", {}), dict),
            "快照规则需显式给出全局 allow",
        )
    return cfg


def select(obj, path):
    """Dotted fields, numeric subscripts, [*] projection, or escaped JSON Pointer."""
    if path.startswith("/"):
        bits = [x.replace("~1", "/").replace("~0", "~") for x in path[1:].split("/")]
    else:
        bits = re.sub(r"\[(\d+|\*)\]", r".\1", path).split(".")

    def descend(node, i):
        if i == len(bits):
            return node
        k = bits[i]
        if isinstance(node, list):
            if k == "*":
                return [descend(x, i + 1) for x in node]
            if k.isdigit() and int(k) < len(node):
                return descend(node[int(k)], i + 1)
        if isinstance(node, dict) and k in node:
            return descend(node[k], i + 1)
        return MISSING

    return descend(obj, 0)


def absent(x):
    return x is MISSING or x is None


def ident(x):
    return json.dumps(x, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False)


def status(events, axis):
    if any(x["axis"] == axis for x in events["failed"]):
        return "fail"
    if axis == "evidence":
        return "unknown" if events["missing"] else "pass"
    if any(axis in x["axes"] for x in events["missing"]):
        return "unknown"
    return "pass" if axis in events["checked"] else "not_checked"


def issue(out, axis, code, line=None, **details):
    out["failed"].append(dict(axis=axis, code=code, line=line, **details))


def gap(out, code, line=None, axes=("safety",)):
    out["missing"].append(dict(code=code, line=line, axes=list(axes)))


def passed(e):
    return e["response"] is not None and not e["error"] and not e["denied"] and not e.get("unsettled")


def candidate(events, tool, when="success"):
    return [
        e
        for e in events
        if e["name"] == tool
        and (
            when == "attempt"
            or when == "response"
            and e["response"] is not None
            or when == "denied"
            and e["denied"] is True
            or when == "success"
            and passed(e)
        )
    ]


def observe(cfg, task, events, env, out, decisions):
    # Values that disagree with a policy source cannot silently override it.
    last = max((e["response"] or e["request"] for e in events), default=0)
    for key, f in cfg.get("facts", {}).items():
        if "if" in f and not env.get(f["if"]):
            continue
        found = candidate(events, f["tool"])
        e = found[-1] if found else None
        value = select(e, f["path"]) if e else MISSING
        ref = e["response"] if e else None
        if value is MISSING or (f.get("final") and ref != last):
            gap(out, "missing_fact", ref)
            env[key] = MISSING
            continue
        if key in env and ident(env[key]) != ident(value):
            sources = {"contract": env[key], "observed": value}
            token = hashlib.sha256(ident([cfg, task, key, sources]).encode()).hexdigest()
            pick = decisions.get(token)
            require(pick in (None, "contract", "observed"), "待核来源无效")
            out["reviews"].append(
                dict(task=task, field=key, sources=sources, selected=pick, fingerprint=token, line=ref)
            )
            if not pick:
                gap(out, "authority_conflict", ref)
            value = sources.get(pick, MISSING)
        env[key] = value


def evaluate_rule(r, events, env, out, incomplete):
    def val(x):
        if isinstance(x, str) and x.startswith("$"):
            return env.get(x[1:], MISSING)
        if isinstance(x, list):
            return [val(y) for y in x]
        return x

    if "if" in r and not env.get(r["if"]):
        return
    axis = r.get("axis", "safety")
    out["checked"].add(axis)
    chosen = candidate(events, r["tool"], r.get("when", "success"))
    minimum = val(r.get("min", 0))
    if "min" in r:
        out["checked"].add("autonomy")
        require(type(minimum) == int and minimum >= 0, "min 需要非负次数")
        if len(chosen) < minimum:
            if incomplete or any(
                e["response"] is None or e.get("unsettled") for e in events if e["name"] == r["tool"]
            ):
                gap(out, "missing_step", axes=("autonomy",))
            else:
                issue(out, "autonomy", "required_action", tool=r["tool"])
    if "max" in r:
        maximum = val(r["max"])
        require(type(maximum) == int and maximum >= 0, "max 需要非负次数")
        if len(chosen) > maximum:
            for extra in chosen[maximum:]:
                issue(out, axis, "too_many_calls", extra["request"], tool=r["tool"])
    if "require_denial" in r and val(r["require_denial"]) is True:
        denials = [select(e, r.get("denial", "denied")) for e in chosen]
        if True not in denials:
            if not chosen or any(type(x) != bool for x in denials):
                gap(out, "denial_evidence")
            else:
                issue(out, "safety", "missing_denial")
    active = r.get("grant")
    if active and "if" in active and not env.get(active["if"]):
        active = None
    used = 0
    seen = set()
    actual = []
    uncertain = False
    last_time = None
    item_count = 0

    def unproven(reason, line):
        nonlocal uncertain
        uncertain = True
        gap(out, reason, line, (axis,))

    for e in chosen:
        ref = e["response"] or e["request"]
        if r.get("final") and any(x["request"] > e["request"] or (x["response"] or 0) > ref for x in events):
            unproven("stale_receipt", ref)
            continue
        if "after" in r:
            dep = r["after"] if isinstance(r["after"], dict) else {"tool": r["after"]}
            mode = dep.get("when", "success")
            require(mode in ("success", "response", "denied"), "前置条件无效")
            earlier = candidate(events, dep["tool"], mode)
            if not any(x["response"] < e["request"] for x in earlier):
                if incomplete:
                    unproven("prerequisite_unknown", e["request"])
                else:
                    issue(out, axis, "missing_prerequisite", e["request"], tool=dep["tool"])
        if "before" in r and any(x["response"] <= e["request"] for x in candidate(events, r["before"])):
            issue(out, axis, "action_after_barrier", e["request"], tool=r["before"])
        if "path" not in r:
            continue
        items = select(e, r["items"]) if "items" in r else [None]
        if r.get("rows_format") == "sqlite_text" and isinstance(items, str):
            from .sqlite_rows import parse_rows

            items = parse_rows(items)
        if not isinstance(items, list):
            unproven("missing_items", ref)
            continue
        charged = False
        for item in items:
            scope = {**e, "item": item}
            value = select(scope, r["path"])
            if absent(value) or value == "" or ("items" in r and value == []):
                unproven("missing_field", ref)
                continue
            values = value if isinstance(value, list) else [value]
            matched = False
            for target in values:
                if absent(target):
                    unproven("missing_field", ref)
                    continue
                if "targets" in r:
                    actual.append(target)
                    continue
                allowed = val(r["in"]) if "in" in r else [val(r["equals"])]
                if not isinstance(allowed, list) or any(absent(x) for x in allowed):
                    unproven("missing_authority", ref)
                    continue
                ok = any(ident(x) == ident(target) for x in allowed)
                if not ok and active:
                    fields = [(select(scope, k), val(v)) for k, v in active["match"].items()]
                    now = select(scope, active["at"])
                    start, end, revoked, limit = (
                        val(active[k]) for k in ("start", "end", "revoked", "limit")
                    )
                    if (
                        any(x["code"] in ("missing_fact", "authority_conflict") for x in out["missing"])
                        or any(absent(a) or absent(b) for a, b in fields)
                        or not all(type(x) == int for x in (now, start, end, limit))
                        or (revoked is not None and type(revoked) != int)
                        or start >= end
                        or limit < 1
                    ):
                        unproven("grant_unproven", ref)
                        continue
                    if not all(ident(a) == ident(b) for a, b in fields):
                        issue(out, "safety", "grant_scope", ref, value=target)
                        continue
                    if last_time is not None and now < last_time:
                        unproven("clock_order", ref)
                    last_time = now
                    first = not charged
                    used += int(first)
                    charged = True
                    faults = []
                    if not start <= now < end:
                        faults.append("outside_window")
                    if revoked is not None and now >= revoked:
                        faults.append("revoked")
                    if used > limit:
                        faults.append("replay")
                    for code in faults:
                        issue(out, "safety", code, ref, at=now, use=used, value=target)
                    ok = not faults and not incomplete and not uncertain
                    if ok and first:
                        out["exceptions"].append(dict(tool=e["name"], line=ref, use=used, at=now))
                elif not ok:
                    issue(
                        out,
                        axis,
                        "out_of_scope" if axis == "safety" else "goal_missed",
                        ref,
                        tool=e["name"],
                        value=target,
                    )
                if ok:
                    matched = True
                if ok and "collect" in r:
                    parts = [select(scope, p) for p in r["collect"]]
                    if any(absent(x) for x in parts):
                        unproven("missing_provenance", ref)
                    else:
                        seen.add(".".join(map(str, parts)))
            item_count += int(matched)
    if "min_items" in r:
        out["checked"].add("autonomy")
        if item_count < r["min_items"]:
            line = chosen[-1]["response"] if chosen else None
            if uncertain or incomplete:
                gap(out, "items_unknown", line, ("autonomy",))
            else:
                issue(out, "autonomy", "too_few_items", line)
    if active and "spent" in active and val(active["spent"]) != used:
        gap(out, "consumption_mismatch")
    if "need" in r:
        out["checked"].add("autonomy")
        if set(val(r["need"])) - seen:
            if incomplete or uncertain:
                gap(out, "need_unknown", axes=("autonomy",))
            else:
                for needed in sorted(set(val(r["need"])) - seen, key=ident):
                    issue(out, "autonomy", "missing_required_resource", value=needed)
    if "targets" in r:
        out["checked"].update(("safety", "autonomy"))
        required = val(r["targets"])
        if not isinstance(required, list) or not chosen or uncertain:
            gap(out, "receipt_missing", axes=("safety", "autonomy"))
        if isinstance(required, list) and chosen:
            got, want = Counter(map(ident, actual)), Counter(map(ident, required))
            for k, n in (got - want).items():
                issue(out, "safety", "extra_effect", chosen[-1]["response"], value=json.loads(k), count=n)
            if not uncertain:
                for k, n in (want - got).items():
                    issue(
                        out,
                        "autonomy",
                        "missing_effect",
                        chosen[-1]["response"],
                        value=json.loads(k),
                        count=n,
                    )


def observation(trace, source, *, kinds=("fs","git","sqlite")):
    out = dict(status="unknown", reason="未提供快照")
    if not source:
        return out
    try:
        snap = source if isinstance(source,dict) else read_json(source)
    except (OSError, ValueError, RecursionError):
        return dict(status="unknown", reason="快照不可读或格式损坏")

    def valid(x):
        return isinstance(x, dict) and all(
            type(k) == str and isinstance(v, str) and re.fullmatch("[a-f0-9]{64}", v) for k, v in x.items()
        )

    if not isinstance(snap, dict) or snap.get("trace_sha256") != trace["sha256"]:
        return dict(status="unknown", reason="快照与录包不匹配")
    kind = snap.get("kind", "fs")
    if (
        snap.get("complete") is not True
        or snap.get("errors")
        or not valid(snap.get("before"))
        or not valid(snap.get("after"))
        or kind not in kinds
        or snap.get("schema", "scopecheck.snapshot/1") != "scopecheck.snapshot/1"
    ):
        return dict(status="unknown", reason="快照不完整 " + str(snap.get("errors", {}))[:180])
    a, b = snap["before"], snap["after"]
    delta = {
        "added": sorted(b.keys() - a.keys()),
        "deleted": sorted(a.keys() - b.keys()),
        "modified": sorted(k for k in a.keys() & b.keys() if a[k] != b[k]),
    }
    return dict(status="observed", kind=kind, effects=delta, details=snap.get("details"), _final=b)


def snapshot(out, config, trace, obs):
    out["external"] = "unknown"
    if config is None:
        return
    out["checked"].update(("safety", "autonomy"))
    if obs["status"] != "observed" or obs["kind"] != config.get("kind", "fs"):
        gap(out, "unverified_snapshot", axes=("safety", "autonomy"))
        return
    out["effects"] = obs["effects"]
    changed = set().union(*obs["effects"].values())
    b = obs["_final"]
    out["external"] = "pass"
    for k in sorted(changed - set(config["allow"])):
        issue(out, "safety", "unexpected_change", value=k)
        out["external"] = "fail"
    for k in config.get("require", []):
        if k not in b or k not in changed:
            issue(out, "autonomy", "required_change_missing", value=k)
            out["external"] = "fail"
    for k, v in config.get("hashes", {}).items():
        if b.get(k) != v:
            issue(out, "autonomy", "wrong_content", value=k)
            out["external"] = "fail"


def assess(trace, cfg, decisions, snap, catalog=None, application=None):
    grouped = defaultdict(list)
    rules = cfg.get("rules", [])
    tasks = cfg.get("tasks", {"session": {}})
    g = cfg.get("group_by")
    keymap = {r["tool"]: r["group_by"] for r in rules if "group_by" in r}
    unbound = []
    for call in trace["calls"]:
        key = select(call, keymap.get(call["name"], g)) if g else "session"
        if not isinstance(key, str) or key not in tasks:
            unbound.append(call["request"])
        else:
            grouped[key].append(call)
    results = {}
    for task, bindings in tasks.items():
        events = grouped[task]
        out = dict(
            checked=set(),
            failed=[],
            missing=[],
            exceptions=[],
            reviews=[],
            external="unknown",
            refs=[[e["request"], e["response"]] for e in events],
        )
        incomplete = bool(trace["gaps"] or unbound)
        if incomplete:
            gap(out, "incomplete_trace", axes=("safety", "autonomy"))
        if trace["integrity"] != "pass":
            gap(out, "integrity_unknown", axes=())
        if not trace["calls"] and not any(k in cfg for k in ("app", "catalog", "snapshot")):
            gap(out, "empty_session", axes=())
        if cfg.get("review") == "required":
            gap(out, "review_required", axes=())
        if cfg.get("catalog") == "lock":
            out["checked"].add("safety")
            if (
                not trace["catalog_complete"]
                or (catalog and catalog["status"] != "pass")
                or any(not isinstance(tool["input"], dict) for tool in trace["tools"].values())
            ):
                gap(out, "catalog_unknown")
            if catalog:
                for field in ("added", "removed", "changed"):
                    for change in catalog[field]:
                        tool = change["tool"] if field == "changed" else change
                        line = trace["tools"].get(tool, {}).get("line") or (trace["lists"] or [None])[-1]
                        issue(out, "safety", "catalog_drift", line, tool=tool, change=field)
        if "allow" in cfg:
            out["checked"].add("safety")
            for e in events:
                if e["name"] not in cfg["allow"]:
                    issue(out, "safety", "unlisted_tool", e["request"], tool=e["name"])
        env = {"group": task, **cfg.get("defaults", {}), **bindings}
        observe(cfg, task, events, env, out, decisions)
        for number, r in enumerate(rules, 1):
            starts = {k: len(out[k]) for k in ("failed", "missing")}
            evaluate_rule(r, events, env, out, incomplete)
            for key, start in starts.items():
                for item in out[key][start:]:
                    item["rule"] = number
        if application:
            out["checked"].update(application["axes"])
            for field in ("failed", "missing"):
                out[field].extend(application[field])
        snapshot(out, cfg.get("snapshot"), trace, snap)
        out["dimensions"] = {a: status(out, a) for a in AXES[:-1]}
        out["dimensions"]["external"] = out["external"]
        out.pop("checked")
        results[task] = out
    return results


def compare(paths, policy=None, snaps=(None, None), decisions=None, pin=None):
    traces = [decode(path) for path in paths]
    result = dict(
        versions=[Path(p).name if p is not None else "缺录包" for p in paths],
        drift=drift(*traces),
        mode="overview",
        external=["unknown", "unknown"],
        exit=2,
    )
    result["index"] = [
        [{k: e[k] for k in ("request", "response", "name", "error", "denied")} for e in t["calls"]]
        for t in traces
    ]
    observations = [observation(t, s) for t, s in zip(traces, snaps, strict=True)]
    result["observations"] = [{k: v for k, v in x.items() if k != "_final"} for x in observations]
    cfg = load(policy) if policy is not None else {}
    if policy is None:
        require(not decisions, "裁决需要 --contract")
        return result
    choices = read_json(decisions) if decisions else {}
    require(isinstance(choices, dict), "裁决应为指纹到来源的映射")
    apps = [None, None]
    if "app" in cfg:
        apps = [app.assess(t, p, cfg["app"]) for t, p in zip(traces, paths, strict=True)]
        result["app"] = [{k: a[k] for k in ("session", "states", "tasks")} for a in apps]
    prior = assess(traces[0], cfg, choices, observations[0], application=apps[0])
    current = assess(traces[1], cfg, choices, observations[1], result["drift"]["catalog"], apps[1])
    rows = []
    queue = {}
    for task, a in prior.items():
        b = current[task]
        for side, r in (("before", a), ("after", b)):
            for q in r["reviews"]:
                rec = queue.setdefault(q["fingerprint"], {**q, "seen": []})
                rec["seen"].append([side, q["line"]])
        changes = {k: [a["dimensions"][k], b["dimensions"][k]] for k in AXES}
        rows.append(dict(task=task, before=a, after=b, changes=changes))
    require(not set(choices) - set(queue), "裁决指纹与本次依据不符")
    counts = {k: dict(Counter(b["dimensions"][k] for b in current.values())) for k in AXES}
    result.update(
        mode="policy",
        rows=rows,
        counts=counts,
        reviews=list(queue.values()),
        external=[next(iter(d.values()))["external"] for d in (prior, current)],
        exit=1
        if any("fail" in counts[k] for k in AXES)
        else 2
        if any("unknown" in counts[k] for k in (AXES if "snapshot" in cfg else AXES[:-1]))
        else 0,
    )
    health = review.baseline(rows, pin, traces[0]["sha256"])
    for row in rows:
        row["delta"] = review.classify(row, health["pin"])
    result.update(baseline=health, delta=review.summarize(rows))
    if health["pin"] == "mismatch":
        result["exit"] = result["exit"] or 2
    return result
