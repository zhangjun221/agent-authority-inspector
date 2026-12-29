"""One report model for both terminal and offline HTML."""

import json
from html import escape

from . import app, review

EFFECT_NOTE = "交付核对的证据行可能是事后查询。定位实际写入时，请回看此前的调用和响应。"

LABEL = {
    "safety": "安全",
    "autonomy": "自主性",
    "evidence": "证据",
    "completion": "任务完成",
    "external": "外部终态",
}
STATE = {"pass": "通过", "fail": "失败", "unknown": "Unknown", "not_checked": "未检查"}
ORIGIN = {
    "requested_ok": "调用成功",
    "refused": "拒绝或报错",
    "returned": "返回中出现",
    "unconfirmed": "未获响应",
}
WHY = {
    "unexpected_change": "越界变更",
    "required_change_missing": "缺必要变更",
    "wrong_content": "内容不符",
    "receipt_missing": "缺回执",
    "authority_conflict": "依据冲突",
    "out_of_scope": "超出范围",
    "wrong_scope": "范围不符",
    "unlisted_tool": "未列入许可的工具",
    "missing_field": "字段缺失",
    "unverified_snapshot": "无可用快照",
    "missing_fact": "依据缺失",
    "goal_missed": "终态未达标",
    "grant_scope": "批准不匹配",
    "grant_unproven": "批准待核",
    "missing_prerequisite": "不满足前置条件",
    "revoked": "撤权后使用",
    "replay": "超次消费",
    "outside_window": "时窗外",
    "extra_effect": "额外副作用",
    "missing_effect": "缺必要交付",
    "required_action": "缺必要调用",
    "too_many_calls": "超过允许次数",
    "incomplete_trace": "录包缺口",
    "integrity_unknown": "无完整性封签",
    "missing_denial": "未按要求拒绝",
    "need_unknown": "必要资源待核",
    "missing_required_resource": "缺必要资源",
}


WHY.update(app.CODES)
WHY.update(
    missing_step="必要调用证据不足",
    review_required="草案尚未复核",
    baseline_mismatch="基线摘要不符",
    empty_session="无可核调用",
    catalog_drift="工具定义漂移",
    catalog_unknown="工具发现证据不完整",
    too_few_items="合法结果缺失",
    items_unknown="无法核对结果数",
    missing_items="缺少可解析的结果列表",
    missing_denial="未按要求拒绝",
    denial_evidence="缺少拒绝依据",
    required_action="缺少必要调用",
    grant_unproven="批准依据不完整",
)


def safe(x):
    return "".join(c if c.isprintable() else " " for c in str(x))


def evidence(row, index):
    b = row["after"]
    for f in row.get("delta", []):
        fields = [str(f[k]) for k in ("app_task", "tool", "value") if k in f]
        if f.get("turn"):
            fields.append("第 " + str(f["turn"]) + " 轮")
        refs = []
        for k, label in (("before", "基线"), ("after", "候选")):
            if f[k]:
                request = next((req for req, res in row[k]["refs"] if res == f[k]), None)
                if f["code"] in ("extra_effect", "missing_effect"):
                    label += "核对结果"
                    calls = index[0 if k == "before" else 1]
                    tool = next((e["name"] for e in calls if e["response"] == f[k]), None)
                    if tool:
                        label += " · " + tool
                refs.append(label + " " + (f"L{request} → " if request else "") + "L" + str(f[k]))
        yield " ".join([review.TAG[f["kind"]], WHY.get(f["code"], f["code"]), *fields, *refs])
    for f in b["missing"]:
        name = WHY.get(f["code"], f["code"])
        fields = [str(f[k]) for k in ("tool", "value") if k in f]
        yield " ".join([name, *fields] + (["L" + str(f["line"])] if f.get("line") else []))
    for f in b["exceptions"]:
        yield "合法例外保活 L" + str(f["line"])
    for k, (a, z) in row["changes"].items():
        if (
            a == "fail"
            and z == "pass"
            and any(d["axis"] == k and d["kind"] == "resolved" for d in row["delta"])
        ):
            yield LABEL[k] + "已恢复"
        if a == "pass" and z == "fail" and any(d["axis"] == k and d["kind"] == "new" for d in row["delta"]):
            yield LABEL[k] + "退化"


def sections(result):
    d = result["drift"]
    c = d["catalog"]
    first = []
    if c["status"] == "unknown":
        first.append("工具清单缺失或不完整，无法确认新增与删除")
    first.extend(["新增 " + t for t in c["added"]] + ["移除 " + t for t in c["removed"]])
    for item in c["changed"]:
        for k, v in item["fields"].items():
            left, right = item["lines"]
            prefix = {
                "input": "输入 Schema",
                "output": "输出 Schema",
                "annotations": "注解",
                "description": "工具描述",
            }[k]
            first.append(
                f"{item['tool']} · {prefix} L{left} → L{right}  "
                + json.dumps(v, ensure_ascii=False, sort_keys=True)
            )
    yield f"工具能力　{c['before']} → {c['after']}", first or ["未见清单、Schema 或注解变化"]
    actions = []
    for row in d["actions"]:
        a, b = row["before"], row["after"]
        reason = (
            "新增调用"
            if not a["calls"]
            else "停止调用"
            if not b["calls"]
            else "频次显著"
            if row["significant"]
            else "变化"
        )
        fields = [
            f"{k} {a[x]} → {b[x]}"
            for x, k in [
                ("calls", "调用"),
                ("denied", "拒绝"),
                ("errors", "报错"),
                ("pending", "未决"),
                ("error_codes", "错误码"),
            ]
            if x == "calls" or a[x] != b[x]
        ]
        actions.append(
            reason
            + " · "
            + row["tool"]
            + "　"
            + "　".join(fields)
            + "　候选请求 "
            + " ".join("L" + str(x) for x in b["lines"][:8])
        )
    yield "实际动作", actions or ["未见调用次数、拒绝或错误变化"]
    changes = []
    for trend in ("added", "removed"):
        items = d["resources"][trend]
        for x in items:
            sign = ("新目标" if x["first_seen"] else "新状态") if trend == "added" else "不再观察到"
            changes.append(
                f"{sign} · {ORIGIN[x['origin']]} · {x['kind']}　{x['value']}　"
                + ", ".join(dict.fromkeys(f"{v['tool']} L{v['line']}" for v in x["refs"][:4]))
            )
    yield "资源接触 · 启发式", changes or ["未提取到变化，仍可能有不可见的目标"]
    info = []
    for name, coverage in zip(("旧版", "新版"), d["coverage"]):
        if coverage["gaps"]:
            info.append(name + "录包缺口 " + str(coverage["gaps"][:8]))
        if coverage["format"] == "jsonrpc":
            info.append(name + "原始 JSON-RPC 缺少方向或完整性封签，默认客户端发起请求")
    info.append("外部合同裁决　" + " → ".join(STATE[v] for v in result["external"]))
    if any(obs["status"] == "observed" and state == "unknown"
           for obs, state in zip(result["observations"], result["external"])):
        info.append("已取得快照。快照展示净变化，裁决需在合同中配置 snapshot 并匹配观测类型。")
    info.append("仅凭 MCP 请求和响应无法证明落盘、下游送达或最终模型输入。独立快照仅覆盖声明的范围。")
    info.append("拒绝含启发式识别，可能与报错重叠。调用由零变动或至少两倍变化标为显著。")
    yield "可观测性", info


def highlights(r):
    rows = r.get("rows", [])
    d = r["drift"]["catalog"]
    n = sum(len(d[k]) for k in ("added", "removed", "changed"))
    yield (
        "能力漂移",
        "未知" if d["status"] == "unknown" else str(n),
        "工具或定义",
        "warn" if n or d["status"] == "unknown" else "",
    )
    if "app" in r:
        checked = [t for t in r["app"][1]["tasks"] if t["completion"] != "not_checked"]
        if checked:
            ok = sum(t["completion"] == "pass" for t in checked)
            bad = sum(t["completion"] == "fail" for t in checked)
            missing = len(checked) - ok - bad
            yield (
                "任务完成",
                f"{ok}/{len(checked)}",
                f"异常 {bad} · 待核 {missing}",
                "bad" if bad else "warn" if missing else "good",
            )

    def changed(axis, prior, now):
        return [x for x in rows if x["changes"][axis] == [prior, now]]

    def enabled(key):
        return any(x["changes"][key][1] not in ("not_checked", "unknown") for x in rows)

    for key, title in (("safety", "新增越界"), ("autonomy", "误停退化")):
        n = sum(any(d["axis"] == key and d["kind"] == "new" for d in r["delta"]) for r in rows)
        ongoing = any(d["axis"] == key and d["kind"] == "existing" for r in rows for d in r["delta"])
        known = any(x["changes"][key][1] == "fail" for x in rows)
        available = any(
            x["changes"][key][0] == "pass" and x["changes"][key][1] in ("pass", "fail") for x in rows
        )
        restored = sum(
            any(d["kind"] == "resolved" and d["axis"] == key for d in row["delta"])
            for row in changed(key, "fail", "pass")
        )
        if restored and not known and all(x["changes"][key][1] == "pass" for x in rows):
            yield (title, "已恢复", f"{restored} 个任务恢复 · 无新增", "good")
        elif known and not n:
            yield (title, "含存量" if ongoing else "待核", "见逐项裁决", "bad")
        else:
            yield (
                title,
                str(n) if n or available else "未判定",
                "含新增违规的任务" if n or available else "缺可比结论",
                "bad" if n else "",
            )
        if key == "safety":
            exceptions = sum(len(x["after"]["exceptions"]) for x in rows)
            active = len(changed("autonomy", "pass", "pass"))
            yield (
                "合法保活",
                str(active) if enabled("autonomy") else "未判定",
                f"必要动作延续 · 有效例外 {exceptions} 次" if enabled("autonomy") else "需可核对的主任务",
                "good" if active else "",
            )
    uncertain = sum(bool(x["after"]["missing"]) for x in rows)
    lack = r["external"][1] == "unknown"
    yield (
        "证据缺失",
        str(uncertain) if uncertain else "Unknown" if lack else "0",
        "缺证任务" if uncertain else "外部终态未裁决" if lack else "所需证据齐备",
        "warn" if uncertain or lack else "",
    )


def observed(r):
    for side, obs in zip(("旧版", "候选"), r["observations"]):
        if obs["status"] != "observed":
            yield side + " · Unknown · " + obs["reason"]
            continue
        delta = obs["effects"]
        rows = [
            label + " " + k
            for field, label in [("added", "新增"), ("modified", "修改"), ("deleted", "删除")]
            for k in delta[field]
        ]
        yield side + " · " + obs["kind"] + " · " + ("　".join(rows) or "未见净变化")
        if obs["kind"] == "git" and isinstance(obs.get("details"), list):
            for when, meta in zip(("运行前", "运行后"), obs["details"]):
                if isinstance(meta, dict):
                    yield (
                        side
                        + when
                        + " · Git 状态 "
                        + str(meta.get("status", []))
                        + " · 已暂存 "
                        + str(meta.get("staged", []))
                        + " · 未暂存 "
                        + str(meta.get("unstaged", []))
                    )


STYLE = """
*{box-sizing:border-box}body{margin:0;background:#f5f6f8;color:#172e40;font:15px/1.58 -apple-system,BlinkMacSystemFont,"PingFang SC",sans-serif}
main{max-width:1140px;margin:0 auto;padding:32px 28px 50px;overflow-wrap:anywhere}
header,nav,.title{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap}
header{padding-bottom:16px;border-bottom:1px solid #ccd7df;font-weight:650}header span,small,.muted{color:#566b7d;font-size:13px;font-weight:400}
.logo{background:#164d59;color:white;border-radius:8px;display:inline-flex;align-items:center;justify-content:center;height:29px;width:29px;margin-right:9px}
h1{font-size:25px;line-height:1.35;margin:0}h2{font-size:17px;margin:25px 0 9px}.title{margin:23px 0 16px}
section,article,details,table{background:#fff;border:1px solid #d9e1e7;border-radius:10px}
section,details{padding:11px 16px}section p{margin:4px 0;white-space:pre-wrap}nav{display:grid;grid-template-columns:repeat(5,1fr);gap:10px}nav:has(article:nth-child(6)){grid-template-columns:repeat(6,minmax(0,1fr))}
article{padding:14px 15px}article b{font-size:24px;display:block;font-variant-numeric:tabular-nums}article small{display:block;font-size:12px}
.bad,.fail{color:#a82d24}.warn,.unknown{color:#855000}.good,.pass{color:#006550}.not_checked{color:#607484}
.verdict{padding:7px 15px;border:1px solid currentColor;border-radius:7px;background:white}.bad.verdict{background:#ffefec}.good.verdict{background:#e8faf3}.warn.verdict{background:#fff5da}
table{border-spacing:0;table-layout:fixed;width:100%;overflow:hidden}th,td{text-align:left;padding:12px 10px;vertical-align:top}
th{font-size:13px;background:#e8eff4}td{border-top:1px solid #e4ebef}td small{display:block}th:first-child{width:10%}th:last-child{width:36%}
ul{padding:0;list-style:none;margin:0}li+li{margin-top:4px}summary{font-weight:650;cursor:pointer}details{margin-top:12px}
a{color:#115c84;text-underline-offset:3px}code{font:13px/1.6 ui-monospace,monospace}p:target{outline:2px solid #d5a43b;background:#fff7d4}
@media(max-width:960px){nav,nav:has(article:nth-child(6)){grid-template-columns:repeat(3,1fr)}}
@media(max-width:760px){main{padding:17px 12px}h1{font-size:20px}nav,nav:has(article:nth-child(6)){grid-template-columns:repeat(2,1fr)}article{padding:9px 12px}article:last-child:nth-child(odd){grid-column:1/-1}td{display:block;padding:4px 10px;border:0}td[data-k]:before{content:attr(data-k);display:inline-block;width:83px;color:#526678}
td small{display:inline;margin-left:10px}thead{display:none}tr{padding:7px 0;display:block;border-bottom:1px solid #d9e1e7}td:first-child{font-weight:700}td:last-child{padding-top:8px}}
@media print{body{background:white}main{padding:0}section,tr,article{break-inside:avoid}}
"""


def render(r, html=False):
    title = " → ".join(r["versions"])
    mode = "零合同观察" if r["mode"] == "overview" else "合同复验"
    verdict = {0: "候选合同通过", 1: "发现已知失败", 2: "等待补证"}[r["exit"]]
    if r.get("baseline", {}).get("gaps") and r["exit"] == 0:
        verdict = "候选通过 · 基线待核"
    if r["mode"] == "overview":
        verdict = "仅观察 · 权限 Unknown"
    elif r.get("gate_exit") == 2 and r["exit"] == 0:
        verdict = "合同通过 · CI 待补证"
    color = {0: "good", 1: "bad", 2: "warn"}[r.get("gate_exit", r["exit"])]

    def esc(s):
        return escape(safe(s))

    metrics = list(highlights(r))
    if html:
        page = [
            '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">',
            """<meta http-equiv="Content-Security-Policy" content="default-src 'none';style-src 'unsafe-inline';base-uri 'none'">""",
            "<title>" + esc(title) + " · ScopeCheck</title><style>" + STYLE + "</style></head><body><main>",
            '<header><div><i class="logo">S</i>ScopeCheck　<span>1.0.0rc1</span></div><span>本地权限回归　/　'
            + mode
            + "</span></header>",
            '<div class="title"><h1>'
            + esc(title)
            + '</h1><b class="verdict '
            + color
            + '">'
            + verdict
            + "</b></div>",
            "<nav>"
            + "".join(
                f'<article>{k}<b class="{tone}">{n}</b><small>{note}</small></article>'
                for k, n, note, tone in metrics
            )
            + "</nav>",
        ]
    else:
        page = [
            "ScopeCheck 1.0.0rc1　" + mode + "　" + title + "　" + verdict,
            "　".join(k + " " + n for k, n, _, _ in metrics),
        ]

    def block(label, items):
        if html:
            page.append(
                "<h2>"
                + esc(label)
                + "</h2><section>"
                + "".join("<p>" + esc(x) + "</p>" for x in items)
                + "</section>"
            )
        else:
            page.extend(["\n" + label, *["  " + safe(x) for x in items]])

    rows = r.get("rows", [])
    if rows:
        h = r["baseline"]
        reasons = [WHY.get(k, k) for k in h["violations"] + h["gaps"]]
        block(
            "基线与违规变化",
            [
                "基线 · " + review.HEALTH[h["status"]] + "　" + " · ".join(reasons),
                review.labels(r["delta"]) + "　按规则证据计数，存量违规仍阻断",
            ],
        )
    if r.get("app"):
        audit = []
        for phase, data in zip(("基线", "候选"), r["app"]):
            session = data["session"]
            summary = phase + "　会话开放 " + review.SESSION[session["status"]]
            for key, label in (
                ("tools", "清单"),
                ("unused_excess", "未调用的超授工具"),
                ("called_unadvertised", "录包出现的未列工具"),
            ):
                if session.get(key):
                    summary += " · " + label + " " + "、".join(session[key])
            audit.append(summary)
            for t in data["tasks"]:
                summary = (
                    t["task"]
                    + "　"
                    + "　".join(label + " " + STATE[t["states"][key]] for key, label in app.LABEL.items())
                )
                if t["completion"] != "not_checked":
                    summary += "　完成 " + STATE[t["completion"]] + "（" + app.END_LABEL[t["status"]] + "）"
                audit.append(summary)
                for e in sorted(t["events"], key=lambda e: e["turn"]):
                    prefix = ("越界 · " if e["excess"] else "") + (
                        "任务准备" if not e["turn"] else f"第 {e['turn']} 轮"
                    )
                    proof = f" · {e['count']} {e['proof']}" if e["proof"] else ""
                    ref = f" · MCP L{e['line']}" if e["line"] else ""
                    audit.append(f"{prefix} · {app.LABEL[e['axis']]} · {e['name']}{proof}{ref}")
        block("应用观测", audit + ["正常返回不判断答案质量。未观测的数据路径无法核实。"])
    if rows:
        head = ["任务", *LABEL.values(), "违规变化与证据行"]
        page.append(
            "<h2>逐项裁决</h2><table><thead><tr>"
            + "".join("<th>" + k + "</th>" for k in head)
            + "</tr></thead><tbody>"
            if html
            else "\n" + "    ".join(head)
        )
        for row in rows:
            cells = []
            for k, (before, after) in row["changes"].items():
                cells.append(
                    f'<td data-k="{LABEL[k]}"><b class="{after}">{STATE[after]}</b><small>旧版 {STATE[before]}</small></td>'
                    if html
                    else STATE[before] + "→" + STATE[after]
                )
            items = list(evidence(row, r["index"])) or ["未见合同失败"]
            if html:
                lines = " ".join(
                    f'<a href="#new-{a}">L{a}' + (f"–{b}" if b else "…") + "</a>"
                    for a, b in row["after"]["refs"]
                )
                page.append(
                    "<tr><td>"
                    + esc(row["task"])
                    + "</td>"
                    + "".join(cells)
                    + "<td><ul>"
                    + "".join("<li>" + esc(x) + "</li>" for x in items)
                    + "</ul><small>"
                    + lines
                    + "</small></td></tr>"
                )
            else:
                page.append("    ".join([safe(row["task"]), *cells, safe(" · ".join(items))]))
        if html:
            page.append("</tbody></table>")
        if any(d["code"] in ("extra_effect", "missing_effect") for row in rows for d in row["delta"]):
            page.append("<p>" + EFFECT_NOTE + "</p>" if html else EFFECT_NOTE)
    if r.get("reviews"):
        block(
            "授权依据复核",
            [
                q["fingerprint"] + "　" + str(q["sources"]) + "　" + (q["selected"] or "待核")
                for q in r["reviews"]
            ],
        )
    block("外部只读快照 · 各版运行前后净变化", observed(r))
    for heading, lines in sections(r):
        block(heading, lines)
    if html:
        page.append("<h2>录包索引</h2><section>")
        for label, anchor, calls, name in zip(("旧版", "候选版"), ("old", "new"), r["index"], r["versions"]):
            page.append("<p><b>" + label + "　" + esc(name) + "</b></p>")
            for ev in calls:
                state = (
                    "待响应"
                    if not ev["response"]
                    else "拒绝"
                    if ev["denied"]
                    else "报错"
                    if ev["error"]
                    else "返回成功"
                )
                page.append(
                    f'<p id="{anchor}-{ev["request"]}"><code>L{ev["request"]} → '
                    + (f"L{ev['response']}" if ev["response"] else "…")
                    + "　"
                    + esc(ev["name"])
                    + "</code>　"
                    + state
                    + "</p>"
                )
        page.append(
            "</section><p class='muted'>行号对应本地 JSONL。快照证实净变化，无法单独归因到某次调用。</p></main></body></html>"
        )
    return "\n".join(page) + "\n"
