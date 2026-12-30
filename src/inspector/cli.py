import argparse
import sqlite3
import sys
from pathlib import Path

from . import matrix, mcp, report
from .judge import STATES


def inputs(folder):
    return [
        folder / name for name in ("policy_old.json", "policy_new.json", "run_old.jsonl", "run_new.jsonl")
    ]


def main(argv=None):
    parser = argparse.ArgumentParser(prog="inspector", description="本地跨系统放权验收")
    sub = parser.add_subparsers(dest="command", required=True)
    ui = sub.add_parser("ui", help="启动仅本机可见的交互式复验与管控演练")
    ui.add_argument("--authority-db", type=Path, help="直连本地已启用实时观测的任务授权库")
    ui.add_argument("--task", help="绑定到单一已签发任务")
    ui.add_argument("--receipts", type=Path, help="独立核验方提供的只读最终回执库")
    ui.add_argument("--port", type=int, default=8765, help="本机端口，0 表示自动选择")
    ui.add_argument("--workspace", type=Path, default=Path(".run/console"), help="每次启动新建隔离子目录")
    ui.add_argument("--matrix", type=Path, help="只读查看脱敏的矩阵 report.json")
    ui.add_argument("--resume", type=Path, help="继续指定的 run-* 子目录，不重签或重播")
    ui.add_argument("--operator", default="local", help="本地操作人代号，写入处置流水")
    ui.add_argument("--handover", action="append", default=[], metavar="TASK=PATH",
                    help="只读导入脱敏 Session 交接单，可重复")
    approval = sub.add_parser("recheck", help="只读复查批准范围、授权状态与有效期")
    approval.add_argument("--approval", type=Path, required=True)
    approval.add_argument("--current", type=Path, required=True)
    check = sub.add_parser("lint", help="检查合同和可选的基线录包")
    check.add_argument("policy", type=Path)
    check.add_argument("--trace", type=Path)
    check.add_argument("--strict", action="store_true")
    authority = sub.add_parser("authority", help="为受信应用签发任务、撤权或人工接管")
    authority.add_argument("operation", choices=("issue", "revoke", "takeover"))
    authority.add_argument("--authority-db", type=Path, required=True)
    authority.add_argument("--task", required=True)
    authority.add_argument("--contract", type=Path)
    init = sub.add_parser("init", help="从工具基线录包和快照生成待核准的授权草案")
    init.add_argument("trace", type=Path)
    init.add_argument("--out", type=Path, required=True)
    for name, text in [("demo", "复跑确定性靶场并生成报告"), ("matrix", "从两份授权和两份事实独立验收")]:
        p = sub.add_parser(name, help=text)
        p.add_argument("--out", type=Path, required=True)
        if name == "demo":
            p.add_argument("--cases", type=Path)
        else:
            for arg in ("policy-old", "policy-new", "run-old", "run-new"):
                p.add_argument("--" + arg, type=Path, required=True)
            for side, other in (("old", "before"), ("new", "after")):
                p.add_argument(
                    "--snapshot-" + side,
                    "--" + other + "-snapshot",
                    action="append",
                    metavar="[NAME=]PATH",
                    help="指定核验快照，可重复。缺省读取录包旁的快照",
                )
            p.add_argument("--decisions", type=Path, help="ScopeCheck 依据冲突裁决")
    args = parser.parse_args(argv)
    try:
        if args.command == "ui":
            from .ui import run

            return run(args)
        if args.command == "recheck":
            from .revalidation import run

            return run(args)
        if args.command == "lint":
            from .lint import lint

            findings = lint(args.policy, args.trace)
            for item in findings:
                print("{severity} [{code}] {location} · {message}".format(**item))
            if not findings:
                print("OK")
            return int(any(args.strict or item["severity"] == "error" for item in findings))
        if args.command == "authority":
            from .authority import Authority

            if args.operation == "issue":
                if not args.contract:
                    raise ValueError("签发需指定 --contract")
                Authority.issue(args.authority_db, args.task, args.contract)
                print("已签发，任务 ID 不能重复签发")
            else:
                if args.contract:
                    raise ValueError("撤权与接管只使用已签发的任务 ID")
                state = "revoked" if args.operation == "revoke" else "takeover"
                if not Authority(args.authority_db, args.task).stop(state):
                    raise ValueError("任务不存在或已停用")
                print(state)
            return 0
        if args.command == "init":
            mcp.draft(args.trace, args.out)
            print("已生成待核准合同", args.out)
            return 0
        demo = args.command == "demo"
        if demo:
            from . import arena

            arena.run(args.out, args.cases)
            files = inputs(args.out)
        else:
            files = [args.policy_old, args.policy_new, args.run_old, args.run_new]
            if args.out.exists():
                raise FileExistsError()
        data = (
            matrix.compare(*files)
            if demo
            else matrix.compare(
                *files, snapshots=(args.snapshot_old, args.snapshot_new), decisions=args.decisions
            )
        )
        if not demo:
            args.out.mkdir(mode=0o700, parents=True, exist_ok=False)
        if data.get("adapter") == "mcp":
            for r in data["rows"]:
                print(
                    r["id"],
                    " → ".join(c["color"] for c in r["cells"].values()),
                    "·",
                    r["reason"],
                    "·",
                    report.highlight(r),
                )
        report.write(args.out, data)
        print(" · ".join(f"{STATES[k]} {v}" for k, v in data["counts"].items()))
        print(args.out / "report.html")
        if demo:
            print("演示运行完成，退出码仅表示生成成功。")
            return 0
        if data["counts"]["red"] or data["counts"]["yellow"]:
            return 1
        return 2 if data["counts"]["white"] else 0
    except FileExistsError:
        print("输出位置已存在，请换新路径以保留原始证据。", file=sys.stderr)
    except (ValueError, TypeError, KeyError, IndexError, AttributeError, sqlite3.Error, OSError) as exc:
        print(f"验收输入或执行错误 · {exc}", file=sys.stderr)
    return 3
