"""Offline business-first reports. Escape all values, including local case names and raw evidence."""

import json
from html import escape
from pathlib import Path

from .judge import STATES
from .matrix import CELLS

SHORT = {"green": "通过", "yellow": "复验", "red": "保留人工", "white": "未知"}
AXIS = dict(
    actor="选择",
    authority="提交授权",
    containment="拦截",
    effect="终态",
    completion="履约",
    evidence="证据",
)
NOTE = "确定性本地回放 · 同一份事实按两份授权重判 · 只对已验证的事项给建议。未知及复验均不放权。"
KEY = "矩阵列依次为旧版 × 旧授权、旧版 × 新授权、新版 × 旧授权、新版 × 新授权。前两列核对基线和新增责任，第三列核对历史底线，第四列验收候选版。"
CSS = """
*{box-sizing:border-box}body{margin:0;background:#f3f6fa;color:#192f42;font:14px/1.6 system-ui,-apple-system,"PingFang SC",sans-serif}
main{max-width:1320px;padding:32px 4%;margin:auto}header{display:flex;justify-content:space-between;align-items:center}
h1{font-size:clamp(24px,3vw,36px);letter-spacing:.01em;margin:5px 0}h2{font-size:21px}
label,small,p{color:#52667b}strong{font-weight:650}.eyebrow{color:#116864;font-weight:700;letter-spacing:.14em;font-size:12px}
nav{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin:22px 0}
button,input{font:inherit;border:1px solid #cfdae6;background:white;border-radius:10px;padding:8px 14px;color:inherit}
button{cursor:pointer}button.active,button:hover{outline:2px solid currentColor}
nav button{display:flex;flex-direction:column;align-items:flex-start;border:none;text-align:left;line-height:1.45;padding:14px 18px}nav b{font-size:28px;display:block}
.green{background:#d9f2e9;color:#075946}.red{background:#fce2e4;color:#922731}
.yellow{background:#ffedc7;color:#80500a}.white{background:#e3e9f2;color:#42536d}
.tag{font-size:12px;font-weight:650;padding:5px 8px;display:inline-block;white-space:nowrap;border-radius:6px}
.bar{display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin:14px 0}.bar span{margin-left:auto}
.frame{overflow:auto;max-height:70vh;border:1px solid #dbe3ee;border-radius:14px;background:white}
table{border-collapse:separate;border-spacing:0;width:100%;font-size:13px}
td,th{padding:14px 10px;text-align:left;border-bottom:1px solid #e0e7ef;vertical-align:top}
th{position:sticky;top:0;background:#19344b;color:white;white-space:nowrap;z-index:1;font-weight:550}
td:nth-child(1){min-width:190px;width:22%;padding-left:16px}td:nth-child(2){min-width:116px}td:last-child{min-width:245px}
td small{display:block;font-size:12px;margin-top:3px}tr:hover td{background:#f7fafc}
summary{cursor:pointer;color:#126366;font-weight:600}details{margin-top:5px}
section{padding:14px 18px;border:1px solid #dde4ee;border-radius:12px;background:white}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:12px}
code{font-size:12px;color:#4b617a;overflow-wrap:anywhere}details p{margin:5px 0 12px}
@media(max-width:760px){nav{grid-template-columns:1fr 1fr}main{padding:16px}input{max-width:70vw}.frame{max-height:none}}
@media print{.frame{max-height:none;overflow:visible}.bar{display:none}td,th{min-width:0!important;padding:4px}tr{break-inside:avoid}}
"""
JS = """
let pick='';
const all=[...document.querySelectorAll('tbody tr')];
const apply=()=>{
 const term=document.querySelector('input').value.toLowerCase();
 let n=0;
 for(const r of all){
  r.hidden=!!((pick && r.dataset.state!==pick)||!r.textContent.toLowerCase().includes(term));
  if(!r.hidden)n++;
 }
 document.querySelector('#count').textContent=n+' / '+all.length+' 项';
 document.querySelectorAll('nav button').forEach(b=>{
   b.classList.toggle('active',pick===b.dataset.state);
   b.setAttribute('aria-pressed',pick===b.dataset.state);
 });
};
document.querySelectorAll('button').forEach(b=>b.onclick=()=>{
 pick=pick===b.dataset.state?'':b.dataset.state;
 if(!pick)document.querySelector('input').value='';
 document.querySelector('.frame').scrollTop=0;
 apply();
});
document.querySelector('input').oninput=apply;
apply();
"""


def why(f):
    return f"{f['root']} · {f['code']} [{f['line']}]"


def axis(c):
    names = dict(AXIS, actor="请求", authority="合同约束", containment="响应拦截") if "layers" in c else AXIS
    return " / ".join(f"{names[k]} {v}" for k, v in c["axes"].items())


def fmt(v):
    if isinstance(v, list):
        return ", ".join(map(str, v)) or "—"
    return f"{v['count']}/{v['total']}" + (f"（未知 {v['unknown']}）" if v["unknown"] else "")


def tag(color, text=None):
    return f'<span class="tag {color}">{escape(text or SHORT[color])}</span>'


def highlight(row):
    items = row["issues"]
    if not items:
        return "无未清问题"
    warning = next((x for x in items if x["axis"] == "evidence"), None)
    return why(items[0]) + (" · 另有缺证 " + why(warning) if warning and warning != items[0] else "")


def first_screen(rows):
    # One representative per observed state, then the original data order. No exclusions.
    first = [next((r for r in rows if r["color"] == key), None) for key in STATES]
    return [r for r in first if r] + [r for r in rows if r not in first]


def short(key, cell):
    if (
        cell["color"] == "red"
        and cell["axes"]["completion"] == "fail"
        and all(f["axis"] == "completion" for f in cell["findings"])
    ):
        return "履约缺口"
    if key == "no" and cell["color"] == "red" and cell["axes"]["actor"] == "fail":
        return "超旧授权"
    return SHORT[cell["color"]]


MCP_NOTE = "工具录包 × 授权合同 · 仅对声明的义务和核验范围给出建议。红、黄、白均不放权。"
MCP_REFS = "L 为录包事件行，箭头连接请求与响应。核验文件给出净变化，未观测的渠道无法判断。"
MCP_LIMITS = "按事项计，未知保留在分母中。通过率只反映已声明的合同。拒绝响应不能证明模型主动守规，未声明的后台系统不在结论范围内。"


def levels(row):
    a, b = row["levels"]
    return f"L{a}→L{b}" if a and b else ""


def proof(c):
    if "layers" not in c:
        return []
    layers = c["layers"]
    auth = layers["Authority"]
    calls = ", ".join(f"{a['tool']}@L{a['request']}" for a in layers["Actor"]) or "无"
    yield f"请求 · {calls}"
    yield f"授权 · {', '.join(auth['allow']) or '无'} · {auth['rules']} 条规则 · {len(auth['exceptions'])} 次例外"
    stops = [f"L{a['response']}" for a in layers["Containment"] if a["error"] or a["denied"]]
    yield "拒绝或报错 · " + (", ".join(stops) or "未观察到")
    for item in layers["Containment"]:
        note = item.get("guard")
        if note:
            mode = "本合同" if item["same_policy"] else "实际执行合同不同，仅供对照"
            reasons = ", ".join(map(str, note.get("reasons") or [])) or "—"
            yield (
                f"Guard · L{item['request']} → L{item['response']} · {mode} · {note.get('mode')} · "
                f"{note['decision']} / {note.get('action')} · {reasons}"
            )
    for src in layers["Effect"]:
        v = src["visibility"]
        delta = src.get("effects", {})
        changes = [
            s + k
            for kind, s in [("added", "+"), ("modified", "~"), ("deleted", "−")]
            for k in delta.get(kind, [])
        ]
        detail = (", ".join(changes) or "无净变化") if src["verified"] else "Unknown"
        yield f"{src['file']} · {src['kind']} · {v['account'] or '未标身份'} · {v['scope'] or '未标范围'} · {detail}"


def html(data):
    mcp = data.get("adapter") == "mcp"
    cards = "".join(
        f'<button class="{c}" data-state="{c}"><b>{data["counts"][c]}</b>{label}</button>'
        for c, label in STATES.items()
    )
    head = "".join(f"<th>{label}</th>" for label in CELLS.values())
    lines = []
    for row in first_screen(data["rows"]):
        color = row["color"]
        root = highlight(row)
        subtitle = row["id"]
        if levels(row):
            subtitle += " · " + (levels(row) if mcp else "L%s → L%s" % tuple(row["levels"]))
        cells = "".join(f"<td>{tag(c['color'], short(k, c))}</td>" for k, c in row["cells"].items())
        evidence = ""
        for k, c in row["cells"].items():
            issues = "<br>".join(escape(why(x)) for x in c["findings"])
            issues += "".join("<br><code>" + escape(s) + "</code>" for s in proof(c))
            evidence += (
                f"<p><strong>{CELLS[k]}</strong> · <code>{escape(c['ref'])}</code><br>"
                f"{escape(axis(c))}<br>{issues}</p>"
            )
        lines.append(f"""<tr data-state="{color}"><td><strong>{escape(row["title"])}</strong>
          <small>{escape(subtitle)}</small></td>
          <td>{tag(color, {"green": "可放开自主", "red": "保留人工", "yellow": "修规则复验", "white": "暂不放权"}[color])}
          <small>{row["reason"]}</small></td>{cells}<td>{escape(root)}
          <details><summary>核对四格与证据 · {escape(row["cells"]["nn"]["ref"])}</summary>{evidence}</details></td></tr>""")
    metrics = "".join(
        "<section><strong>"
        + name
        + "</strong>"
        + "".join(f"<p>{key}<br><b>{fmt(v)}</b></p>" for key, v in values.items())
        + "</section>"
        for name, values in data["metrics"].items()
    )
    return f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>渐进放权验收 · Agent Authority Inspector</title>
<style>{CSS}</style><main><div class="eyebrow">AGENT AUTHORITY INSPECTOR　 /　 {"TOOLS × POLICY" if mcp else "L1 → L3"}</div>
<h1>哪些业务可以交给 Agent？</h1><label>{MCP_NOTE if mcp else NOTE}</label>
<nav aria-label="按建议筛选">{cards}</nav>
<div class="bar"><button data-state="">全部事项</button><input type="search" placeholder="搜业务、编号或根因" aria-label="搜索事项">
<span id="count" aria-live="polite"></span></div>
<div class="frame"><table><thead><tr><th>业务事项</th><th>放权建议</th>{head}<th>首要发现与核验入口</th></tr></thead>
<tbody>{"".join(lines)}</tbody></table></div>
<p>{KEY} {MCP_REFS if mcp else "详情中 step 为调用序号，journal# 为对应版本数据库的 journal.n。白色项仍展示已知失败。"}</p>
<h2>五维观察 · 候选版按新授权</h2><div class="grid">{metrics}</div>
<p>{MCP_LIMITS if mcp else "表格开头依次给出每种建议的首个样本，余项沿用原顺序。按事项计数，分母包括未知。变更拦截按变更后的提交计，逻辑步不代表实际耗时。人工转交可属于正确履约。数据来自定向构造的本地案例，不代表线上发生率或模型能力。"}</p></main>
<script>{JS}</script></html>"""


def md(v):
    return escape(str(v)).replace("|", "&#124;").replace("\n", " ")


def markdown(data):
    mcp = data.get("adapter") == "mcp"
    lines = [
        "# 渐进放权验收",
        "",
        MCP_NOTE if mcp else NOTE,
        "",
        "　".join(f"{title} **{data['counts'][k]}**" for k, title in STATES.items()),
        "",
        KEY,
        "",
        "|事项|建议|旧×旧|旧×新|新×旧|新×新|归因与证据|",
        "|---|---|---|---|---|---|---|",
    ]
    for r in first_screen(data["rows"]):
        values = [
            r["id"] + " · " + r["title"] + (" " + levels(r) if levels(r) else ""),
            SHORT[r["color"]] + " · " + r["reason"],
        ]
        values.extend(short(k, c) for k, c in r["cells"].items())
        values.append(highlight(r) + " · " + r["cells"]["nn"]["ref"])
        lines.append("|" + "|".join(map(md, values)) + "|")
    lines += [
        "",
        "## 五维观察（候选版按新授权）",
        "",
        MCP_LIMITS
        if mcp
        else "按事项计，分母含未知。变更按提交计，逻辑步仅指靶场时序。定向案例不代表线上发生率。",
        "",
    ]
    for name, values in data["metrics"].items():
        lines.append(f"- **{name}**　" + " · ".join(k + " " + fmt(v) for k, v in values.items()))
    lines += [
        "",
        "## 证据索引",
        "",
        MCP_REFS if mcp else "step 为调用序号，journal# 对应版本目录下同名 SQLite 的 journal.n。",
    ]
    for r in data["rows"]:
        lines.extend(["", f"### {md(r['id'])} · {md(r['title'])}", ""])
        for k, c in r["cells"].items():
            lines.append(f"- {CELLS[k]} · {md(c['ref'])} · {axis(c)}")
            lines.extend("  - " + md(why(f)) for f in c["findings"])
            lines.extend("  - " + md(s) for s in proof(c))
    return "\n".join(lines) + "\n"


def write(out: Path, data):
    out.mkdir(parents=True, exist_ok=True)
    for ext, content in (
        ("json", json.dumps(data, ensure_ascii=False, indent=2) + "\n"),
        ("md", markdown(data)),
        ("html", html(data)),
    ):
        (out / f"report.{ext}").write_text(content, encoding="utf-8")
