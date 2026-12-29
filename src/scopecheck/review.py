"""Trust is relative to a reviewed contract."""

import json
import re
from collections import Counter, defaultdict

TAG = {
    "new": "新增",
    "existing": "存量",
    "resolved": "已消除",
    "unattributed": "来源待核",
    "unconfirmed": "消除待核",
}
HEALTH = {"pass": "符合合同", "fail": "有违规", "unknown": "待核", "mixed": "有违规且缺证"}
SESSION = {"pass": "符合", "fail": "超授", "unknown": "待核", "not_checked": "未查", "observed": "仅观察"}


def baseline(rows, pin, digest):
    if pin is not None and (not isinstance(pin, str) or not re.fullmatch("[a-f0-9]{64}", pin)):
        raise ValueError("基线摘要格式错误")
    pinned = "none" if pin is None else ("match" if pin == digest else "mismatch")
    gaps = {f["code"] for r in rows for f in r["before"]["missing"]}
    failures = {f["code"] for r in rows for f in r["before"]["failed"]}
    if pinned == "mismatch":
        gaps.add("baseline_mismatch")
    return dict(
        status=("mixed" if gaps else "fail") if failures else ("unknown" if gaps else "pass"),
        pin=pinned,
        violations=sorted(failures),
        gaps=sorted(gaps),
    )


def comparable(item, other, pin):
    """Only a gap affecting this check should invalidate attribution."""
    if pin == "mismatch":
        return False
    code = item["code"]
    for gap in other["missing"]:
        reason = gap["code"]
        if reason in ("integrity_unknown", "incomplete_trace", "review_required", "empty_session"):
            return False
        if "app_axis" in gap or "app_axis" in item:
            if gap.get("app_axis") == item.get("app_axis") and gap.get("app_task") == item.get("app_task"):
                return False
            continue
        if reason == "unverified_snapshot" or code in (
            "wrong_content",
            "required_change_missing",
            "unexpected_change",
        ):
            if reason == "unverified_snapshot" and code in (
                "wrong_content",
                "required_change_missing",
                "unexpected_change",
            ):
                return False
            continue
        if reason == "catalog_unknown" or code == "catalog_drift":
            if reason == "catalog_unknown" and code == "catalog_drift":
                return False
            continue
        if item["axis"] in gap["axes"] and gap.get("rule") in (None, item.get("rule")):
            return False
    return True


def classify(row, pin):
    # A task can fix one breach and introduce another even if its overall state remains fail.
    def index(side):
        items = defaultdict(list)
        for f in side["failed"]:
            key = json.dumps(
                [f.get(k) for k in ("axis", "rule", "code", "tool", "value", "change", "app_task", "turn")],
                sort_keys=True,
                separators=(",", ":"),
            )
            items[key].extend([f] * f.get("count", 1))
        return items

    left, right = row["before"], row["after"]
    old, new = index(left), index(right)
    delta = []
    for key in sorted(old.keys() | new.keys()):
        for i in range(max(len(old[key]), len(new[key]))):
            a = old[key][i] if i < len(old[key]) else None
            b = new[key][i] if i < len(new[key]) else None
            if b is None:
                tag = "resolved" if comparable(a, right, pin) else "unconfirmed"
            elif pin == "mismatch" or any(
                g["code"] in ("integrity_unknown", "review_required") for g in left["missing"]
            ):
                tag = "unattributed"
            elif a is not None:
                tag = "existing"
            else:
                tag = "new" if comparable(b, left, pin) else "unattributed"
            finding = b or a
            delta.append(
                dict(
                    kind=tag,
                    axis=finding["axis"],
                    code=finding["code"],
                    before=a and a["line"],
                    after=b and b["line"],
                    **{k: finding[k] for k in ("tool", "value", "rule", "app_task", "turn") if k in finding},
                )
            )
    return delta


def summarize(rows):
    return dict(Counter(f["kind"] for r in rows for f in r["delta"]))


def labels(summary):
    return (
        " · ".join(f"{label} {summary[tag]}" for tag, label in TAG.items() if summary.get(tag))
        or "无违规变化"
    )
