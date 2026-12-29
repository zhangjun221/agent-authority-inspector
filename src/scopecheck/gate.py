"""Offline batch gate. Public output contains only validated labels, counters and rule codes."""

import json
import os
import re
from collections import Counter
from pathlib import Path

from . import core, report, review
from .observers import sibling

ROOT = Path(__file__).resolve().parent
TEMPLATES = ROOT / "templates"
LABEL = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,47}")
RESULT = ("PASS", "FAIL", "UNKNOWN", "ERROR")
ERRORS = (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError, RecursionError, OverflowError)
check = core.require


def checked_path(root, name):
    check(isinstance(name, str) and name and not Path(name).is_absolute(), "relative path required")
    path = root / name
    check(path.resolve().is_relative_to(root.resolve()) and not path.is_symlink(), "path outside suite")
    return path


def expand(name, inputs):
    check(isinstance(name, str) and LABEL.fullmatch(name) and isinstance(inputs, dict), "invalid template")
    spec = core.read_yaml(TEMPLATES / (name + ".yaml"))
    values = {**spec.get("defaults", {}), **inputs}
    used = set()

    def resolve(v):
        if isinstance(v, dict):
            pairs = [(resolve(k), resolve(x)) for k, x in v.items()]
            check(len(dict(pairs)) == len(pairs), "duplicate parameter binding")
            return dict(pairs)
        if isinstance(v, list):
            return [resolve(x) for x in v]
        if isinstance(v, str) and v.startswith("@"):
            key = v[1:]
            used.add(key)
            x = values[key]
            if key in ("expected", "allowed"):
                check(
                    isinstance(x, list)
                    and x
                    and all(type(i) in (str, int) and not str(i).startswith("$") and str(i) for i in x),
                    "expected non-empty list",
                )
            elif key in ("start", "end", "limit", "revoked"):
                check(type(x) == int or (key == "revoked" and x is None), "invalid time or limit")
            else:
                check(
                    (isinstance(x, str) and x and not x.startswith("$"))
                    or (key in ("scope", "approval", "required") and type(x) == int),
                    "invalid parameter",
                )
            return x
        return v

    cfg = resolve(spec["policy"])
    check(used == set(values), "unused or missing template parameter")
    if name in ("once", "window"):
        check(values["start"] < values["end"] and values.get("limit", 1) > 0, "invalid grant")
    return core.load(cfg)


def policy(case, base):
    check(
        not set(case)
        - {"id", "template", "contract", "with", "trace", "decisions", "snapshot", "baseline_sha256"},
        "unknown option",
    )
    check(("template" in case) != ("contract" in case), "choose one policy")
    if "contract" in case:
        check("with" not in case and "snapshot" not in case, "unexpected overrides")
        return core.load(checked_path(base, case["contract"]))
    cfg = expand(case["template"], case.get("with", {}))
    if "snapshot" in case:
        cfg = core.load({**cfg, "snapshot": case["snapshot"]})
    return cfg


def summarize(result, cfg):
    rows = result["rows"]
    check(rows, "no tasks")
    reasons = set()
    lines = set()
    counts = Counter()
    missing_base = bool(result["baseline"]["gaps"])
    for row in rows:
        prev = row["before"]
        after = row["after"]
        if prev["missing"]:
            missing_base = True
            reasons.add("baseline_unknown")
        for key in ("failed", "missing"):
            for e in after[key]:
                reasons.add(e["code"])
                if type(e.get("line")) == int:
                    lines.add(e["line"])
        if any(d["kind"] == "new" for d in row["delta"]):
            counts["tasks_with_new"] += 1
        if any(d["kind"] == "existing" for d in row["delta"]):
            counts["tasks_with_existing"] += 1
        for dim in core.AXES:
            counts[dim + "_" + after["dimensions"][dim]] += 1
        for dim in ("safety", "autonomy", "completion"):
            a, b = row["changes"][dim]
            if any(d["axis"] == dim and d["kind"] == "new" for d in row["delta"]):
                counts[dim + "_regressed"] += 1
            if a == "fail" and b == "pass" and result["baseline"]["pin"] != "mismatch":
                counts["restored"] += 1
        counts["exceptions"] += len(after["exceptions"])
        if all(after["dimensions"][k] == "not_checked" for k in ("safety", "autonomy", "completion")):
            reasons.add("no_check")
            missing_base = True
    if result["baseline"]["pin"] == "mismatch":
        reasons.add("baseline_mismatch")
    if not any(k in cfg for k in ("catalog", "snapshot", "app")) and not all(result["index"]):
        missing_base = True
        reasons.add("empty_session")
    if "required_action" in reasons and not lines:
        denials = [e["response"] for e in result["index"][1] if e["denied"] and e["response"]]
        if denials:
            lines.add(denials[-1])
    for call in result["index"][1]:
        if call["response"] in lines:
            lines.add(call["request"])
    snapshots = []
    for obs in result["observations"]:
        snapshots.append(
            {
                key: len(paths)
                for key, paths in obs.get("effects", {}).items()
                if key in {"added", "modified", "deleted"}
            }
            if obs["status"] == "observed"
            else None
        )
    status = result["exit"] or (2 if missing_base else 0)
    application = result.get("app", [{}, {}])[1]
    session = application.get("session", {"status": "not_checked"})
    by_task = Counter(
        k + "_" + v
        for t in application.get("tasks", [])
        for k, v in (("completion", t["completion"]), ("offered", t["states"]["offered"]))
    )
    return dict(
        snapshots=snapshots,
        app=application.get("states"),
        task_counts=dict(by_task),
        exit=status,
        tasks=len(rows),
        counts=dict(counts),
        codes=sorted(reasons),
        lines=sorted(lines),
        delta=result["delta"],
        baseline=result["baseline"],
        session=session["status"],
        unused_excess=len(session.get("unused_excess", [])),
    )


def case_result(case, root, old, new, details):
    cfg = policy(case, root)
    decisions = checked_path(root, case["decisions"]) if "decisions" in case else None
    name = case.get("trace", case["id"] + ".jsonl")
    paths = [checked_path(folder, name) for folder in (old, new)]
    if not paths[1].is_file():
        return dict(exit=2, codes=["missing_trace"])
    if not paths[0].is_file():
        paths[0] = None
    else:
        check(not os.path.samefile(*paths), "expected two different files")
    snaps = [
        checked_path(folder, name + ".snapshot.json") if p and sibling(p).exists() else None
        for folder, p in zip((old, new), paths)
    ]
    result = core.compare(paths, cfg, snaps, decisions, case.get("baseline_sha256"))
    result["versions"] = ["基线 / " + result["versions"][0], "候选 / " + paths[1].name]
    item = summarize(result, cfg)
    if result["drift"]["coverage"][0]["sha256"] == result["drift"]["coverage"][1]["sha256"]:
        item["codes"].append("identical_capture")
        item["exit"] = item["exit"] or 2
    if details:
        result["gate_exit"] = item["exit"]
        (details / (case["id"] + ".html")).write_text(report.render(result, True))
    return item


def public(case):
    count = case.get("counts", {})

    def label(dim):
        return (
            " / ".join(
                str(count[dim + "_" + s]) + " " + state
                for s, state in (
                    ("fail", "失败"),
                    ("unknown", "未知"),
                    ("pass", "通过"),
                    ("not_checked", "未查"),
                )
                if count.get(dim + "_" + s)
            )
            or "—"
        )

    names = {
        "invalid_case": "清单字段或输入错误",
        "missing_trace": "缺少录包",
        "identical_capture": "录包完全相同",
        "baseline_unknown": "基线缺证",
        "empty_session": "无可核调用",
        "no_check": "未执行检查",
    }
    reason = " · ".join(names.get(c, report.WHY.get(c, c)) for c in case["codes"]) or (
        "已恢复" if count.get("restored") else "—"
    )
    refs = " ".join("L" + str(n) for n in case.get("lines", [])[:6]) or "—"
    health = review.HEALTH.get(case.get("baseline", {}).get("status"), "—")
    if case.get("baseline", {}).get("pin") == "mismatch":
        health = "摘要不符"
    change = review.labels(case["delta"]) if "delta" in case else "—"

    def stats(stats):
        if stats is None:
            return "?"
        return "/".join(str(stats[k]) for k in ("added", "modified", "deleted"))

    snapshots = case.get("snapshots", [])
    changes = " → ".join(map(stats, snapshots)) if any(snapshots) else "—"
    return (
        "| "
        + " | ".join(
            [
                case["id"],
                RESULT[case["exit"]],
                health,
                change,
                label("safety"),
                label("autonomy"),
                label("evidence"),
                label("external"),
                changes,
                str(count.get("exceptions", 0)),
                reason,
                refs,
            ]
        )
        + " |"
    )


def markdown(data):
    c = data["totals"]
    changed = Counter(k for case in data["cases"] for k in case.get("delta", {}))
    body = [
        f"## ScopeCheck · {RESULT[data['exit']]}",
        "",
        f"{len(data['cases'])} 项检查 · 通过 {c['PASS']} · 失败 {c['FAIL']} · 待补证 {c['UNKNOWN']} · 配置或输入错误 {c['ERROR']}",
        "",
        f"含新增违规 {changed['new']} 项 · 含存量违规 {changed['existing']} 项 · 有消除 {changed['resolved']} 项 · 来源待核 {changed['unattributed']} 项",
        "",
        "| 检查 | 结论 | 基线 | 违规变化 | 安全 | 自主性 | 证据 | 外部终态 | 快照增/改/删 | 合法例外 | 原因 | 候选证据行 |",
        "|---|---|---|---|---|---|---|---|---|---:|---|---|",
    ]
    body.extend(public(x) for x in data["cases"])
    if any({"extra_effect", "missing_effect"}.intersection(case["codes"]) for case in data["cases"]):
        body.extend(["", report.EFFECT_NOTE])
    if any(row.get("app") for row in data["cases"]):
        body.extend(
            [
                "",
                "### 应用观测 · 候选版",
                "",
                "| 检查 | 会话开放 | 逐轮开放 | 实际调用 | 数据接触 | 任务完成 |",
                "|---|---|---|---|---|---|",
            ]
        )
        for row in data["cases"]:
            if row.get("app"):
                session = review.SESSION[row["session"]]
                if row["unused_excess"]:
                    session += f" · 未调用 {row['unused_excess']}"
                counts = row["task_counts"]
                end = (
                    " / ".join(
                        str(counts["completion_" + s]) + " " + report.STATE[s]
                        for s in ("fail", "unknown", "pass")
                        if counts.get("completion_" + s)
                    )
                    or "未查"
                )
                states = [report.STATE[row["app"][key]] for key in ("offered", "invoked", "contact")]
                body.append("| " + " | ".join([row["id"], session, *states, end]) + " |")
    body.extend(["", "违规按规则证据计数，存量违规仍阻断。快照只比较各版运行前后的净变化。", ""])
    return "\n".join(body)


def execute(args):
    if args.list_templates:
        if args.suite or args.out or args.details or args.baseline or args.candidate:
            return 3
        print("\n".join(p.stem for p in sorted(TEMPLATES.glob("*.yaml"))))
        return 0
    out = None
    results = []
    try:
        if args.out:
            out = Path(args.out)
            out.mkdir(parents=True, exist_ok=False)
        check(not args.details or out, "details require output directory")
        check(args.suite, "missing suite")
        path = Path(args.suite).resolve()
        spec = core.read_yaml(path)
        check(
            isinstance(spec, dict)
            and not set(spec) - {"version", "baseline", "candidate", "cases"}
            and type(spec["version"]) == int
            and spec["version"] == 1,
            "invalid suite",
        )
        root = path.parent
        old = Path(args.baseline) if args.baseline else checked_path(root, spec["baseline"])
        new = Path(args.candidate) if args.candidate else checked_path(root, spec["candidate"])
        check(old.resolve() != new.resolve(), "identical input roots")
        cases = spec["cases"]
        check(isinstance(cases, list) and 0 < len(cases) <= 200, "invalid case count")
        names = [x["id"] for x in cases]
        check(
            all(type(n) == str and LABEL.fullmatch(n) for n in names)
            and len(set(x.lower() for x in names)) == len(names),
            "invalid or duplicate name",
        )
    except ERRORS:
        print("ScopeCheck ERROR · 检查清单、路径、唯一任务名及全新输出目录。")
        return 3
    for case in cases:
        try:
            item = case_result(case, root, old, new, out if args.details else None)
        except ERRORS:
            item = dict(exit=3, codes=["invalid_case"])
        results.append(dict(id=case["id"], **item))
    counts = Counter(RESULT[c["exit"]] for c in results)
    code = next(i for i in (3, 1, 2, 0) if counts[RESULT[i]])
    data = dict(version=1, exit=code, totals={k: counts[k] for k in RESULT}, cases=results)
    text = markdown(data)
    if out:
        (out / "gate.json").write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
        (out / "summary.md").write_text(text)
    print(text, end="")
    return code
