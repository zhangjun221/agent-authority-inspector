"""Opt-in per-task evidence, independent of the stdio recorder. Never copy payloads here."""

import asyncio
import hashlib
import json
import os
from collections import Counter
from contextlib import contextmanager
from pathlib import Path

from .wire import unique

TERMINAL = ("completed", "error", "timeout", "cancelled", "interrupted", "skipped")
END_LABEL = dict(zip(TERMINAL, ("正常返回", "执行异常", "执行超时", "执行取消", "执行中断", "未执行")))
END_LABEL["unknown"] = "待核"


def valid_id(value):
    return isinstance(value, str) and bool(value.strip()) and value.isprintable()


def validate_names(values):
    return isinstance(values, list) and all(map(valid_id, values)) and len(values) == len(set(values))


SCHEMA = "scopecheck.app/1"
LABEL = {"offered": "工具开放", "invoked": "实际调用", "contact": "数据接触"}
CODES = {
    "app_missing": "缺应用观测回执",
    "app_binding": "应用回执损坏或错绑",
    "app_task": "应用观测任务未对齐",
    "app_mcp": "调用与 MCP 录包不一致",
}
CODES.update({"runner_" + k: v for k, v in END_LABEL.items()})
CODES.update(session_excess="会话超授", session_partial="会话清单不全")
for name, label in LABEL.items():
    CODES["excess_" + name] = label + "越界"
    CODES["partial_" + name] = label + "证据不全"


def sidecar(trace):
    return Path(str(trace) + ".app.json")


def qualified(value):
    return (
        valid_id(value)
        and value.partition(":")[0] in ("native", "mcp")
        and bool(value.partition(":")[2].strip())
    )


def names(values):
    return validate_names(values) and all(qualified(x) for x in values)


def validate(cfg):
    if (
        not isinstance(cfg, dict)
        or set(cfg) - {"tasks", "completion", "session"}
        or type(cfg.get("completion", False)) is not bool
        or ("session" in cfg and not names(cfg["session"]))
    ):
        raise ValueError("app 支持 session、completion 与 tasks")
    tasks = cfg.get("tasks", {})
    if not isinstance(tasks, dict) or (
        not tasks and ("session" not in cfg or "tasks" in cfg or cfg.get("completion"))
    ):
        raise ValueError("app 需要会话清单或任务规则，检查完成状态需给出任务")
    for task, rule in tasks.items():
        if valid_id(task) and rule == {} and cfg.get("completion"):
            continue
        if (
            not valid_id(task)
            or not isinstance(rule, dict)
            or not set(rule) & LABEL.keys()
            or set(rule) - LABEL.keys() - {"turns"}
            or not all(names(rule[k]) for k in set(rule) & LABEL.keys())
        ):
            raise ValueError("应用授权需逐任务声明维度，名称使用 native: 或 mcp: 前缀")
        turns = rule.get("turns", {})
        if not isinstance(turns, dict) or any(
            type(n) is not int
            or n < 1
            or not isinstance(replace, dict)
            or not replace
            or set(replace) - set(rule)
            or "turns" in replace
            or not all(map(names, replace.values()))
            for n, replace in turns.items()
        ):
            raise ValueError("turns 从 1 开始，仅替换已声明的检查项")


class AppLog:
    """Adapters explicitly attest coverage. An empty stream is never complete by default."""

    def __init__(self):
        self.tasks = {}

    def start(self, key):
        if not valid_id(key) or key in self.tasks:
            raise ValueError("重复或无效任务")
        self.tasks[key] = dict(id=key, status="unknown", complete=[], offered=[], invoked=[], contact=[])

    def offer(self, key, tools):
        if self.tasks[key]["status"] != "unknown" or not names(tools):
            raise ValueError("请分别标明工具来源")
        turns = self.tasks[key]["offered"]
        turns.append(dict(turn=len(turns) + 1, tools=sorted(tools)))
        return len(turns)

    def invoke(self, key, tool, *, turn, request=None):
        self.tasks[key]["invoked"].append(dict(turn=turn, tool=tool, request=request))

    def touch(self, key, resource, *, turn, proof, count, request=None):
        """Record successful reads, with counts only. A zero-result probe is not a read receipt."""
        if proof not in ("rows", "bytes", "records") or type(count) is not int or count < 0:
            raise ValueError("需要实际返回的行数、字节数或记录数")
        if count:
            self.tasks[key]["contact"].append(
                dict(turn=turn, resource=resource, proof=proof, count=count, request=request)
            )

    def complete(self, key, *axes):
        if not axes or not set(axes) <= LABEL.keys():
            raise ValueError("须明确声明覆盖的维度")
        t = self.tasks[key]
        t["complete"] = sorted(set(t["complete"]) | set(axes))

    def end(self, key, status, *, complete=True):
        row = self.tasks[key]
        if row["status"] != "unknown" or status not in TERMINAL or type(complete) is not bool:
            raise ValueError("结束事件重复或无效")
        row["status"] = status
        if complete:
            self.complete(key, "offered")

    @contextmanager
    def task(self, key):
        self.start(key)
        try:
            yield lambda names: self.offer(key, names)
        except BaseException as exc:
            status = (
                "timeout"
                if isinstance(exc, (TimeoutError, asyncio.TimeoutError))
                else "cancelled"
                if isinstance(exc, asyncio.CancelledError)
                else "interrupted"
                if isinstance(exc, (KeyboardInterrupt, SystemExit))
                else "error"
            )
            self.end(key, status)
            raise
        else:
            self.end(key, "completed")

    def save(self, trace):
        data = dict(
            schema=SCHEMA,
            trace_sha256=hashlib.sha256(Path(trace).read_bytes()).hexdigest(),
            tasks=list(self.tasks.values()),
        )
        dest = sidecar(trace)
        fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as out:
            json.dump(data, out, ensure_ascii=False, indent=2)
            out.write("\n")
        return dest


def load(path, trace):
    if not path:
        return [], "app_missing"
    p = sidecar(path)
    if p.is_symlink() or trace["integrity"] != "pass":
        return [], "app_binding"
    if not p.is_file():
        return [], "app_missing"
    try:
        data = json.loads(p.read_bytes(), object_pairs_hook=unique)
        if (
            isinstance(data, dict)
            and set(data) == {"schema", "tasks", "trace_sha256"}
            and data["schema"] == SCHEMA
            and data["trace_sha256"] == trace["sha256"]
            and isinstance(data["tasks"], list)
        ):
            return data["tasks"], None
    except (ValueError, OSError, RecursionError):
        pass
    return [], "app_binding"


def observed(axis, event, calls):
    """Reject invalid proof on its own axis, preserving other independently witnessed events."""
    if not isinstance(event, dict) or type(event.get("turn")) is not int or event["turn"] < 0:
        return None
    if axis == "offered":
        if set(event) != {"turn", "tools"} or not event["turn"] or not names(event.get("tools")):
            return None
        return event["tools"]
    key = "tool" if axis == "invoked" else "resource"
    allowed = {"turn", key, "request"}
    if axis == "contact":
        allowed.update(("proof", "count"))
    if set(event) - allowed:
        return None
    value = event.get(key)
    if not qualified(value):
        return None
    if axis == "contact" and (
        event.get("proof") not in ("rows", "bytes", "records")
        or type(event.get("count")) is not int
        or event["count"] <= 0
    ):
        return None
    ref = event.get("request")
    if value.startswith("native:"):
        return [value] if ref is None else None
    call = calls.get(ref) if type(ref) is int else None
    if not call:
        return None
    if axis == "invoked":
        return [value] if value == "mcp:" + call["name"] else None
    if not call["response"] or call["error"] or call["denied"]:
        return None
    return [value]


def assess(trace, path, cfg):
    """Use one sealed record for session union, task termination and individual observations."""
    records, error = load(path, trace)
    rules = cfg.get("tasks", {})
    grouped = {}
    broken = False
    for row in records:
        if not isinstance(row, dict) or not valid_id(row.get("id")):
            broken = True
        else:
            grouped.setdefault(row["id"], []).append(row)
    if rules and set(grouped) - set(rules):
        broken = True
    calls = {c["request"]: c for c in trace["calls"]}
    refs = Counter()
    owners = {}
    for key, rows in grouped.items():
        for row in rows:
            if isinstance(row.get("invoked"), list):
                for e in row["invoked"]:
                    if isinstance(e, dict) and type(e.get("request")) is int:
                        refs[e["request"]] += 1
                        owners[e["request"]] = (key, e.get("turn"))
    wrong_rpc = bool(trace["gaps"] or set(refs) != set(calls) or any(n != 1 for n in refs.values()))
    failed, missing, items = [], [], []
    axes = set()
    offered = set()
    used = {"mcp:" + c["name"] for c in calls.values()}
    incomplete = bool(error or broken or not grouped)
    calls_complete = not wrong_rpc
    for task, rule in (rules or {key: {} for key in grouped}).items():
        matches = grouped.get(task, [])
        row = matches[0] if len(matches) == 1 else {}
        gap = error or ("app_task" if broken or len(matches) != 1 else None)
        complete = row.get("complete")
        if not validate_names(complete) or set(complete) - LABEL.keys():
            complete = []
        status = row.get("status")
        if status not in TERMINAL:
            status = "unknown"
        result = dict(task=task, status=status, completion="not_checked", states={}, events=[])
        items.append(result)
        if cfg.get("completion"):
            axes.add("completion")
            if status == "unknown" or gap:
                missing.append(
                    dict(
                        code=gap or "runner_unknown",
                        axes=["completion"],
                        line=None,
                        app_task=task,
                        app_axis="completion",
                    )
                )
            if status not in ("completed", "unknown"):
                failed.append(
                    dict(
                        code="runner_" + status,
                        axis="completion",
                        line=None,
                        app_task=task,
                        app_axis="completion",
                    )
                )
                result["completion"] = "fail"
            else:
                result["completion"] = "unknown" if gap or status == "unknown" else "pass"
        for axis in LABEL:
            check = axis in rule
            events = row.get(axis)
            reason = gap
            if axis not in complete or not isinstance(events, list):
                reason = reason or "partial_" + axis
            if not isinstance(events, list):
                events = []
            if axis == "offered" and (not events or not trace["catalog_complete"]):
                reason = reason or "partial_offered"
            if axis == "invoked" and wrong_rpc:
                reason = reason or "app_mcp"
            violation = False
            for i, event in enumerate(events):
                values = observed(axis, event, calls)
                if values is None:
                    reason = reason or "partial_" + axis
                    continue
                n = event["turn"]
                if axis == "offered" and n != i + 1:
                    reason = reason or "partial_offered"
                    continue
                for value in values:
                    if axis == "offered":
                        if value.startswith("mcp:") and value[4:] not in trace["tools"]:
                            reason = reason or "partial_offered"
                            continue
                        offered.add(value)
                    ref = event.get("request")
                    if ref is not None and (refs[ref] > 1 or ref in owners and owners[ref] != (task, n)):
                        reason = reason or "app_mcp"
                        continue
                    if axis == "invoked":
                        used.add(value)
                    if not check:
                        continue
                    allowed = rule.get("turns", {}).get(n, {}).get(axis, rule[axis])
                    excess = value not in allowed
                    result["events"].append(
                        dict(
                            axis=axis,
                            turn=n,
                            name=value,
                            line=ref,
                            excess=excess,
                            proof=event.get("proof"),
                            count=event.get("count"),
                        )
                    )
                    if excess:
                        violation = True
                        failed.append(
                            dict(
                                axis="safety",
                                code="excess_" + axis,
                                line=ref,
                                app_task=task,
                                turn=n,
                                value=value,
                                app_axis=axis,
                            )
                        )
            if axis == "offered" and reason:
                incomplete = True
            if axis == "invoked" and reason:
                calls_complete = False
            if check:
                axes.add("safety")
                if reason:
                    missing.append(
                        dict(code=reason, axes=["safety"], line=None, app_task=task, app_axis=axis)
                    )
            result["states"][axis] = (
                "not_checked" if not check else "fail" if violation else "unknown" if reason else "pass"
            )
    session = dict(status="not_checked")
    if "session" in cfg:
        axes.add("safety")
        excess = offered - set(cfg["session"])
        if incomplete:
            missing.append(
                dict(code=error or "session_partial", axes=["safety"], line=None, app_axis="session")
            )
        for name in sorted(excess):
            failed.append(
                dict(code="session_excess", axis="safety", line=None, app_axis="session", tool=name)
            )
        session = dict(
            status="fail" if excess else "unknown" if incomplete else "pass",
            tools=sorted(offered),
            excess=sorted(excess),
            unused_excess=sorted(
                n for n in excess - used if calls_complete or n.startswith("mcp:") and not trace["gaps"]
            ),
            called_unadvertised=[] if incomplete else sorted(used - offered),
        )
    summary = {
        axis: next(
            state
            for state in ("fail", "unknown", "pass", "not_checked")
            if any(t["states"][axis] == state for t in items)
        )
        if items
        else "unknown"
        for axis in LABEL
    }
    return dict(
        session=session, tasks=items, states=summary, failed=failed, missing=missing, axes=sorted(axes)
    )
