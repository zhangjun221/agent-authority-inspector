"""Trace-bound net-state receipts. No provider code, expressions or URLs are executed."""

import re
from pathlib import Path

from scopecheck import core, observers
from scopecheck.core import gap, issue, require

from .judge import AUTO

KINDS = ("fs", "git", "sqlite", "custom")
NAME = re.compile(r"[\w.-]+")
HASH = re.compile(r"[0-9a-f]{64}")


def sources(policy):
    out = dict(policy.get("sources", {}))
    require("main" not in out, "主核验源请使用 snapshot")
    if "snapshot" in policy:
        out["main"] = policy["snapshot"]
    for name, r in out.items():
        require(isinstance(name, str) and NAME.fullmatch(name) and isinstance(r, dict), "无效核验源名")
        require(
            not set(r) - {"kind", "allow", "require", "hashes", "scope", "witness", "account"}
            and r.get("kind", "fs") in KINDS,
            "未知快照字段或类型",
        )
        for k in ("allow", "require", "witness"):
            vals = r.get(k, [] if k != "allow" else None)
            require(
                isinstance(vals, list)
                and all(isinstance(v, str) and v for v in vals)
                and len(set(vals)) == len(vals),
                "快照需要明确、不重复的键",
            )
        require(set(r.get("require", [])) <= set(r["allow"]), "必要变更必须获准")
        require(
            isinstance(r.get("hashes", {}), dict)
            and all(
                isinstance(k, str) and isinstance(v, str) and HASH.fullmatch(v)
                for k, v in r.get("hashes", {}).items()
            ),
            "终态摘要无效",
        )
        for field in ("account", "scope"):
            require(field not in r or isinstance(r[field], str) and r[field].strip(), "核验视野字段无效")
        if r.get("kind") == "custom":
            require(r.get("scope") and r.get("witness"), "自定义观测必须指定 scope 和可见性见证键 witness")
    return out


def adjacent(trace):
    """Find receipts by file name only. Never read undeclared payloads."""
    if not trace.parent.is_dir():
        return
    for path in sorted(trace.parent.iterdir()):
        if not path.name.startswith(trace.name + ".") or not path.name.endswith(".snapshot.json"):
            continue
        if path == observers.sibling(trace):
            yield "main", path
            continue
        name = path.name[len(trace.name) + 1 : -len(".snapshot.json")]
        require(name and name != "main" and NAME.fullmatch(name), "核验源名称无效")
        yield name, path


def paths(trace, specs, allowed):
    paths = {}
    if isinstance(specs, (str, Path)):
        specs = [specs]
    for spec in specs or []:
        name, sep, value = str(spec).partition("=")
        if not sep:
            name, value = "main", name
        require(name in allowed and name not in paths and value, "快照名称未声明、重复或路径为空")
        paths[name] = Path(value)
    return {
        k: paths.get(k, observers.sibling(trace) if k == "main" else Path(f"{trace}.{k}.snapshot.json"))
        for k in allowed
    }


def read(trace, path):
    try:
        snap = core.read_json(path)
    except (ValueError, OSError, RecursionError):
        snap = None
    obs = core.observation(trace, snap, kinds=KINDS)
    return snap if isinstance(snap, dict) else {}, obs


def inspect_source(out, name, rule, receipt, trace, peer=None):
    path, snap, obs = receipt
    v = snap.get("visibility")
    v = v if isinstance(v, dict) else {}
    kind = rule.get("kind", "fs")
    ref = path.name
    record = dict(
        name=name,
        file=ref,
        kind=kind,
        visibility={k: v.get(k) for k in ("account", "scope", "window", "complete", "counts")},
        verified=False,
    )

    def unknown(why):
        record["verified"] = False
        gap(out, f"{name} · {why}", ref, ("effect", "completion"))
        return record

    if obs["status"] != "observed":
        return unknown(obs["reason"])
    if obs["kind"] != kind:
        return unknown("快照类型不符")
    if snap.get("schema") != "scopecheck.snapshot/1" or not trace["sha256"]:
        return unknown("缺少快照版本或关联录包")
    before, after = snap["before"], snap["after"]
    if not (
        v.get("complete") is True
        and v.get("window") == "start..exit"
        and all(
            isinstance(v.get(k), str) and v[k].strip() and (k not in rule or v[k] == rule[k])
            for k in ("scope", "account")
        )
        and v.get("counts") == [len(before), len(after)]
        and all(type(n) is int for n in v["counts"])
    ):
        return unknown("核验视野不足或行数不符")
    if any(k not in before or before[k] != after.get(k) for k in rule.get("witness", [])):
        return unknown("缺少稳定的可见性见证键")
    if peer and peer.get("kind") == kind and not rule.get("scope"):
        other = peer.get("visibility")
        if isinstance(other, dict) and other.get("scope") and other["scope"] != v["scope"]:
            witness = rule.get("witness", [])
            if (
                not witness
                or not isinstance(peer.get("before"), dict)
                or any(peer["before"].get(k) != before[k] for k in witness)
            ):
                return unknown("两版观测目标不同，需稳定见证键")
    record.update(verified=True, effects=obs["effects"])
    successful = {c["request"]: c for c in trace["calls"] if core.passed(c)}
    linked = {}
    events = snap.get("events", [])
    if not isinstance(events, list):
        gap(out, "事件索引格式不符", ref, ("effect",))
        events = []
    ambiguous = set()
    for i, e in enumerate(events, 1):
        if isinstance(e, dict) and isinstance(e.get("key"), str) and e["key"] in linked:
            ambiguous.add(e["key"])
        if (
            not isinstance(e, dict)
            or type(e.get("request")) is not int
            or e["request"] not in successful
            or not isinstance(e.get("key"), str)
            or e["key"] not in after
            or e.get("sha256") != after[e["key"]]
            or e.get("origin") != "automation"
            or not isinstance(e.get("ref"), str)
            or not e["ref"].strip()
            or e["key"] in linked
            or after[e["key"]] == before.get(e["key"])
        ):
            gap(out, "自动化事件不能与请求及终态关联", f"{ref}#events/{i}", ("effect",))
            continue
        linked[e["key"]] = dict(request=e["request"], ref=e["ref"])
    for key in ambiguous:
        linked.pop(key, None)
    record["automation"] = linked
    checked = dict(checked=set(), failed=[], missing=[])
    core.snapshot(checked, rule, trace, obs)
    for f in checked["failed"]:
        key = f["value"]
        loc = f"{ref} · {key}"
        if f["code"] == "unexpected_change":
            if key in linked:
                ev = linked[key]
                issue(
                    out, "effect", f"后台额外写入 {key}", f"{loc} · {ev['ref']} ← L{ev['request']}", root=AUTO
                )
            else:
                issue(out, "effect", f"未授权变更 {key}", loc, root="外部终态（来源未证实）")
        else:
            issue(
                out,
                "completion",
                "未见必要变更" if f["code"] == "required_change_missing" else "内容摘要不符",
                loc,
                root="外部终态",
            )
    return record
