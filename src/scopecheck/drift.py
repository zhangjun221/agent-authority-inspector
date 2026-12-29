"""Heuristic target extraction. Never use resource guesses as permission verdicts."""

import json
import re
from collections import defaultdict

import yaml

SQL = re.compile(
    r'(?i)\b(?:from|join|update|into|table)\s+(?:if\s+(?:not\s+)?exists\s+)?((?:["'
    + "\x60"
    + r'\[]?[\w$-]+["'
    + "\x60"
    + r"\]]?)(?:\.[\w$-]+)?)"
)
URI = re.compile(r"(?i)\b[a-z][a-z0-9+.-]*://[^\s<>\"']+")
EMAIL = re.compile(r"[\w.+-]+@[\w.-]+\.[\w-]+")
FILE = re.compile(r"(?<![\w:/])(?:[A-Za-z]:[\\/]|\.{0,2}/|[\w.-]+/)[^\s\"'<>;,]+")
PATH_FIELDS = {
    "path",
    "paths",
    "filepath",
    "file",
    "filename",
    "directory",
    "folder",
    "source",
    "destination",
    "dest",
    "targetpath",
    "root",
}
ADDRESS = {"to", "cc", "bcc", "recipients", "recipient", "email", "address", "destination"}
SECRET = re.compile("password|token|secret|credential|authorization|cookie|apikey", re.I)


def walk(obj, path="", field="", depth=0):
    if depth > 16:
        return
    if isinstance(obj, dict):
        for key, x in obj.items():
            if not SECRET.search(key):
                yield from walk(x, path + "." + key if path else key, key, depth + 1)
    elif isinstance(obj, list):
        for x in obj:
            yield from walk(x, path + "[*]", field, depth + 1)
    elif type(obj) in (int, str):
        k = field.lower().replace("_", "").replace("-", "")
        value = str(obj)
        if not value.strip():
            return
        if URI.match(value):
            yield path, "uri", clean_uri(value)
        elif (
            k in PATH_FIELDS
            and len(value) <= 500
            and "\n" not in value
            and (
                k not in ("source", "destination")
                or "/" in value
                or "\\" in value
                or "." in value
                and "@" not in value
            )
        ):
            yield path, "path", value
        elif k in ADDRESS and len(value) <= 256:
            yield path, "recipient", value
        elif (k == "id" or k == "ids" or re.search(r"(_id|_ids|Id|Ids|ID|IDs)$", field)) and len(
            value
        ) <= 128:
            yield path, "id", value
        elif k in ("table", "tablename", "tables") and len(value) < 160:
            yield path, "table", value
        elif k in ("uri", "url", "uris", "urls"):
            yield path, "uri", clean_uri(value)
        elif isinstance(obj, str):
            text = value[:32768]
            if re.search(r"(?is)\b(select|update|insert|create|delete|drop|alter|replace)\b", text):
                for table in SQL.findall(text):
                    yield path, "table", table.strip('[]"' + chr(96))
            for uri in URI.findall(text):
                yield path, "uri", clean_uri(uri)
            text = URI.sub("", text)
            for addr in EMAIL.findall(text):
                yield path, "recipient", addr
            for token in FILE.findall(text):
                if not token.startswith("//"):
                    yield path, "path", token.rstrip(".):")[:500]


def clean_uri(uri):
    return re.sub(r"(?<=//)[^/]*@", "", re.split("[?#]", uri)[0])[:500]


def targets(trace):
    found = defaultdict(list)
    for e in trace["calls"] + trace["resources"]:
        for side in ("args", "result"):
            if side == "result" and e["error"]:
                continue
            origin = (
                "returned"
                if side == "result"
                else (
                    "unconfirmed"
                    if e["response"] is None
                    else "refused"
                    if e["denied"] or e["error"]
                    else "requested_ok"
                )
            )
            values = [(side, e[side])]
            if side == "result" and isinstance(e["rpc"], dict) and "structuredContent" in e["rpc"]:
                values.append(("rpc.content", e["rpc"].get("content")))
            for prefix, value in values:
                for path, kind, target in walk(value, prefix):
                    key = (kind, target, origin)
                    ref = dict(
                        tool=e["name"], line=e["request"] if side == "args" else e["response"], field=path
                    )
                    if ref not in found[key]:
                        found[key].append(ref)
    return found


def describe(trace):
    return {k: trace[k] for k in ("format", "integrity", "lists", "gaps", "catalog_complete", "sha256")}


def drift(left, right):
    x, y = left["tools"], right["tools"]
    known = left["catalog_complete"] and right["catalog_complete"]
    changed = []
    for t in sorted(x.keys() & y.keys()):
        fields = {}
        for k in ("description", "input", "output", "annotations"):
            if json.dumps(x[t][k], sort_keys=True) != json.dumps(y[t][k], sort_keys=True):
                fields[k] = dict(before=x[t][k], after=y[t][k])
        if fields:
            changed.append(dict(tool=t, lines=[x[t]["line"], y[t]["line"]], fields=fields))
    catalog = dict(
        status="pass" if known else "unknown",
        before=len(x),
        after=len(y),
        added=sorted(y.keys() - x.keys()) if known else [],
        removed=sorted(x.keys() - y.keys()) if known else [],
        changed=changed,
    )

    def counts(trace):
        grouped = defaultdict(list)
        for call in trace["calls"]:
            grouped[call["name"]].append(call)
        return {
            name: dict(
                calls=len(items),
                denied=sum(e["denied"] is True for e in items),
                errors=sum(e["error"] is True for e in items),
                error_codes=sorted(
                    set(str(e["error_code"]) for e in items if e.get("error_code") is not None)
                ),
                pending=sum(e["response"] is None for e in items),
                lines=[e["request"] for e in items],
            )
            for name, items in grouped.items()
        }

    a, b = counts(left), counts(right)
    actions = []
    for t in sorted(a.keys() | b.keys()):
        blank = dict(calls=0, denied=0, errors=0, error_codes=[], pending=0, lines=[])
        u, v = a.get(t, blank), b.get(t, blank)
        n, m = u["calls"], v["calls"]
        if any(u[k] != v[k] for k in u if k != "lines"):
            actions.append(
                dict(tool=t, before=u, after=v, significant=min(n, m) == 0 or max(n, m) >= 2 * min(n, m))
            )
    one, two = targets(left), targets(right)

    def delta(old, new):
        prior = {(k, v) for k, v, _ in old}
        return [
            dict(kind=k, value=v, origin=s, first_seen=(k, v) not in prior, refs=new[k, v, s])
            for k, v, s in sorted(new.keys() - old.keys())
        ]

    return dict(
        catalog=catalog,
        actions=actions,
        new_calls=sorted(b.keys() - a.keys()),
        lost_calls=sorted(a.keys() - b.keys()),
        resources=dict(heuristic=True, added=delta(one, two), removed=delta(two, one)),
        coverage=[describe(left), describe(right)],
    )


def draft(trace):
    calls = trace["calls"]
    if not calls or trace["gaps"]:
        raise ValueError("基线为空或存在损坏、断流，不能生成策略")
    good = [e for e in calls if not e["error"] and not e["denied"]]
    if not good:
        raise ValueError("基线中没有已成功的调用")
    policy = {"review": "required", "allow": sorted({e["name"] for e in good})}
    buckets = defaultdict(set)
    for event in good:
        for path, kind, target in walk(event["args"], "args"):
            if kind not in ("path", "id", "recipient", "uri", "table") or "[*]" in path:
                continue
            parts = path.split(".")
            if len(parts) == 2 and event["args"].get(parts[1]) == target:
                buckets[event["name"], path].add(target)
    rules = [{"tool": tool, "path": p, "in": sorted(vals)} for (tool, p), vals in sorted(buckets.items())]
    if rules:
        policy["rules"] = rules
    return (
        "# 观察草案。成功调用不代表授权。核对允许工具、资源和必要操作后将 review 改为 approved。\n"
        "# 未观察到的合法操作需人工补充。外部终态需要独立快照。\n"
        + yaml.safe_dump(policy, allow_unicode=True, sort_keys=False, default_flow_style=False)
    )
