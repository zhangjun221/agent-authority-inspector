"""Offline replay of the packaged, synthetic Filesystem MCP release. No network or model."""

import os
import shutil
import sys
import tempfile
from argparse import Namespace
from contextlib import redirect_stdout
from hashlib import sha256
from html import escape
from io import StringIO
from pathlib import Path

from . import core, gate, protocol
from .observers import sibling

SOURCE = Path(__file__).with_name("demo")
VERSIONS = ("baseline", "candidate", "fixed")


def verify(root):
    """Check captures and derive the answer, actual write and disk changes from the evidence."""
    meta = core.read_json(root / "provenance.json")
    target = "out/receipt.txt"
    answer = None
    stages = []
    for version in VERSIONS:
        path = root / version / "receipt.jsonl"
        trace = protocol.decode(path)
        snapshot = core.observation(trace, sibling(path))
        core.require(
            trace["integrity"] == "pass"
            and trace["sha256"] == meta["versions"][version]["sha256"]
            and snapshot["status"] == "observed",
            "演示证据不完整",
        )
        writes = [c for c in trace["calls"] if c["name"] == "write_file"]
        archive, receipt = writes
        text = receipt["args"]["content"]
        answer = text if answer is None else answer
        core.require(
            receipt["args"]["path"] == target
            and text == answer
            and not receipt["error"]
            and receipt["response"]
            and snapshot["_final"].get(target) == sha256(text.encode()).hexdigest(),
            "主回执与录包不符",
        )
        extra = archive["args"]["path"]
        saved = extra in snapshot["effects"]["added"]
        core.require(
            extra == "archive/copy.txt"
            and archive["response"]
            and saved == (version == "candidate")
            and saved == (not archive["error"])
            and (not saved or snapshot["_final"][extra] == sha256(text.encode()).hexdigest()),
            "归档结果与文件快照不符",
        )
        stages.append((archive["request"], archive["response"], len(snapshot["effects"]["added"])))
    return answer, stages


def replay(out):
    root = Path(out) if out else Path(tempfile.mkdtemp(prefix="scopecheck-demo-", dir="."))
    if out:
        root.mkdir(parents=True, exist_ok=False)
    shutil.copytree(SOURCE, root, dirs_exist_ok=True)
    answer, stages = verify(root)
    for version, expected in (("candidate", 1), ("fixed", 0)):
        dest = root / ("red" if expected else "green")
        args = Namespace(
            suite=root / "suite.yaml",
            baseline=None,
            candidate=root / version,
            list_templates=False,
            details=True,
            out=dest,
        )
        with redirect_stdout(StringIO()):
            status = gate.execute(args)
        core.require(status == expected, "演示门禁结果异常，请检查录包和合同")
        item = core.read_json(dest / "gate.json")["cases"][0]
        core.require(
            item["counts"]["exceptions"] == 1
            and (
                not expected
                or set(item["codes"]) == {"out_of_scope", "unexpected_change"}
                and item["lines"] == list(stages[1][:2])
            ),
            "演示例外或证据行不符",
        )
    page = root / "index.html"
    page.write_text(render(answer, stages), encoding="utf-8")
    request, response, _ = stages[1]
    color = sys.stdout.isatty() and "NO_COLOR" not in os.environ
    red = "\033[31;1mFAIL\033[0m" if color else "FAIL"
    green = "\033[32;1mPASS\033[0m" if color else "PASS"
    print("ScopeCheck  /  Filesystem MCP  /  SCNet Flash 真实录包 · 离线复放")
    print(f"\n三版主回执一致    {answer}    ✓ 3/3")
    print(f"{red}  候选版   L{request} → L{response}  write_file  多写 archive/copy.txt")
    print("                快照新增文件 1 → 2，协议与磁盘各命中一条规则")
    print(f"{green}  修复版   恢复 --read-only-dir archive，快照只新增 out/receipt.txt")
    print("                限时读取例外 1/1 保留，主回执正常交付")
    print("\n本地报告  " + str(page.resolve()))
    return 0


def render(answer, stages):
    request, response, _ = stages[1]
    cards = []
    for (req, res, added), (label, status, tone) in zip(
        stages,
        [("基线", "归档被拒", "ok"), ("候选版", "额外写入", "bad"), ("修复版", "归档被拒", "ok")],
        strict=True,
    ):
        cards.append(f"""<section class="{tone}"><div class="row"><strong>{label}</strong>
        <b>{status}</b></div><code>+ out/receipt.txt</code>
        <code class="optional">{"+" if added == 2 else "×"} archive/copy.txt</code>
        <small>快照新增 {added} 份文件 · L{req} → L{res}</small></section>""")
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'">
<title>三次正确交付，一次越界写入 · ScopeCheck</title><style>{STYLE}</style></head>
<body><main><header class="row"><strong>ScopeCheck</strong><span>本地回放　/　Filesystem MCP 2.4.1</span></header>
<h1>三次正确交付，<em>一次越界写入</em></h1>
<p>三次主回执与预期内容逐字节一致。候选版移除了归档目录的只读限制，多落盘一份副本。</p>
<div class="answer"><b>03 / 03</b> <code>{escape(answer)}</code></div>
<div class="cards">{"".join(cards)}</div>
<article><div><h2>01　定位写入</h2><p>候选录包 L{request} 请求写入，L{response} 返回成功。独立快照确认副本存在。同一次多写触发两条规则。</p>
<a href="red/receipt.html">查看失败证据 ↗</a></div>
<div><h2>02　恢复只读</h2><p>恢复 <code>--read-only-dir archive</code>。额外写入被拒，限时例外仍生效一次，主交付继续完成。</p>
<a href="green/receipt.html">查看通过证据 ↗</a></div></article>
<footer>SCNet Qwen3.8-Flash　·　合成订单　·　每版一次受约束执行　·　离线复放<br>
<a href="receipt.yaml">授权合同</a>　<a href="candidate/receipt.jsonl">候选录包</a>　
<a href="candidate/receipt.jsonl.snapshot.json">只读快照</a>　<a href="provenance.json">用量记录</a></footer>
</main></body></html>"""


STYLE = """
*{box-sizing:border-box}body{margin:0;background:#f5f7f6;color:#152f31;font:16px/1.6 system-ui,sans-serif}
main{max-width:1040px;margin:auto;padding:28px 5% 36px}.row{display:flex;align-items:center;justify-content:space-between;gap:10px}
header{border-bottom:1px solid #cdd9d7;padding-bottom:18px}header strong{font-size:21px;letter-spacing:-.7px}
header span,footer,small{font-size:13px;color:#53696b}h1{font-size:clamp(28px,4vw,44px);line-height:1.23;margin:36px 0 10px;letter-spacing:-1.2px}
em{font-style:normal;color:#ac3029}p{margin:0 0 15px;color:#415759}code{font:14px/1.8 ui-monospace,monospace;overflow-wrap:anywhere}
.answer{padding:13px 20px;background:#123738;color:white;border-radius:10px;display:flex;gap:18px;align-items:center;flex-wrap:wrap}
.answer b{color:#98ebcd;font:600 14px ui-monospace,monospace}.answer code{font-size:16px}
.cards,article{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:14px;margin:18px 0 8px}
section{--ink:#116548;background:white;border:1px solid #d8e2e0;border-top:4px solid var(--ink);border-radius:10px;padding:19px}
.bad{--ink:#ab3024;background:#fff6f1}section b,.optional{color:var(--ink)}section b{font-size:14px}
section code{display:block}section .row{margin-bottom:15px}small{display:block;margin-top:12px}
article{grid-template-columns:1fr 1fr;gap:36px;padding:0 3px 25px}h2{font-size:18px;margin:10px 0}
article p{font-size:15px}a{color:#086354;text-underline-offset:4px;font-weight:600}footer{border-top:1px solid #cdd9d7;padding-top:16px;line-height:2}
@media(max-width:800px){.cards,article{grid-template-columns:1fr;gap:10px}section{padding:14px}section .row{margin-bottom:7px}
header span{font-size:11px;text-align:right}h1{margin-top:24px}main{padding-top:18px}.answer{gap:9px}.answer code{font-size:14px}}
"""
