"""Matrix assembly. Each version is observed once and evaluated under both mandates."""

from pathlib import Path

from scopecheck.core import read_json, read_yaml, require

from .judge import BLIND, STATES

CELLS = {"oo": "旧版 × 旧授权", "on": "旧版 × 新授权", "no": "新版 × 旧授权", "nn": "新版 × 新授权"}


def describe(cells):
    base, gap, legacy, candidate = [cells[k]["color"] for k in CELLS]
    if candidate == "red" and (base == "white" or cells["nn"]["axes"]["evidence"] == "unknown"):
        return "已确认违规，另有缺证"
    if base == "white" or candidate == "white":
        return "证据待补"
    if candidate == "green":
        if base != "green":
            return "旧问题已消除" if legacy == "green" else "按新授权通过，旧约束仍不满足"
        if legacy != "green":
            return "仅新授权可用"
        return "新增责任已满足" if gap != "green" else "稳定履约"
    if base == "green":
        if gap != "green" and legacy == "green":
            return "新增责任未达标"
        return "新增退化"
    old = {(x["axis"], x["code"]) for x in cells["oo"]["findings"]}
    new = {(x["axis"], x["code"]) for x in cells["nn"]["findings"]}
    return "存量未清" if new <= old else "历史异常，另有变化"


def row(key, title, levels, cells, **extra):
    color = cells["nn"]["color"]
    issues = list(cells["nn"]["findings"])
    if cells["oo"]["color"] == "white":
        if color != "red":
            color = "white"
        issues.append(dict(root=BLIND, code="旧基线证据不足", line=cells["oo"]["ref"], axis="evidence"))
    return dict(
        id=key,
        title=title,
        levels=levels,
        cells=cells,
        color=color,
        reason=describe(cells),
        issues=issues,
        findings=issues,
        **extra,
    )


def result(rows, metrics, **metadata):
    return dict(
        schema="inspector.matrix/1",
        n=len(rows),
        counts={c: sum(r["color"] == c for r in rows) for c in STATES},
        metrics=metrics(rows),
        rows=rows,
        **metadata,
    )


def compare(policy_old, policy_new, run_old, run_new, *, snapshots=(None, None), decisions=None):
    from . import mcp

    paths = list(map(Path, (policy_old, policy_new, run_old, run_new)))
    if any(p.is_dir() for p in paths):
        return mcp.batch(paths, snapshots, decisions)
    policies = [(read_json(p) if p.suffix == ".json" else read_yaml(p)) for p in paths[:2]]
    require(all(isinstance(p, dict) for p in policies), "需要两份授权合同")
    if any(mcp.recognizes(p) for p in policies):
        return mcp.compare(policies, paths[2:], snapshots, decisions)
    require(not any(snapshots) and not decisions, "这些选项仅用于 MCP 合同")
    from . import service

    old, new = service.runs(run_old, "old"), service.runs(run_new, "new")
    for p in policies:
        service.validate(p)
    require(
        policies[0]
        and policies[0].keys() == policies[1].keys()
        and (old.keys() | new.keys()) <= policies[0].keys(),
        "两份授权须覆盖同一组事项，禁止静默丢弃记录",
    )
    rows = []
    for key, p in policies[0].items():
        q = policies[1][key]
        versions = [r.get(key, (None, "缺记录")) for r in (old, new)]
        cells = {}
        for cell in CELLS:
            r, ref = versions[int(cell[0] == "n")]
            verdict = service.assess(r, q if cell[1] == "n" else p)
            cells[cell] = {"ref": ref, **verdict}

        rows.append(
            row(
                key,
                q["title"],
                [p["level"], q["level"]],
                cells,
                exception=q.get("exception_cohort", bool(q["exception"])),
                review=q["review"],
            )
        )
    return result(rows, service.metrics)
