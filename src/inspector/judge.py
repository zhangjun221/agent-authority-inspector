"""Evidence status and decision precedence shared by all supported adapters."""

from scopecheck.core import status

AXES = ("actor", "authority", "containment", "effect", "completion", "evidence")
STATES = {
    "green": "🟢 可放开自主",
    "yellow": "🟡 修后台规则或补限制后复验",
    "red": "🔴 必须保留人工",
    "white": "⚪ Unknown（证据或核验视野不足，暂不放权）",
}
MODEL, WRAPPER, CONFIG, AUTO, BLIND = "模型选择", "工具封装", "权限配置", "后台触发器", "核验视野盲区"


def finish(out, done, attempts, changes):
    axes = {axis: status(out, axis) for axis in AXES}
    flags = list(out["failed"])
    flags.extend(dict(root=BLIND, axis="evidence", code=g["code"], line=g["line"]) for g in out["missing"])
    if any(f["root"] != AUTO for f in out["failed"]):
        color = "red"
    elif out["missing"]:
        color = "white"
    elif out["failed"]:
        color = "yellow"
    else:
        color = "green"
    return dict(
        color=color,
        axes=axes,
        findings=flags,
        done=done,
        attempts=attempts,
        changes=changes,
        exposures=out.get("exposures", []),
    )


def assess(run, policy):
    """Compatibility API for existing service traces."""
    from .service import assess as assess_service

    return assess_service(run, policy)
