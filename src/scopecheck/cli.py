"""ScopeCheck CLI. Only the explicit HTTP relay connects to an upstream."""

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path

from . import wire


def save(path, data):
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf8", dir=p.parent, delete=False) as f:
        f.write(data)
    os.replace(f.name, p)


def run():
    class Parser(argparse.ArgumentParser):
        def error(self, message):
            self.exit(3, "ScopeCheck 参数无效，请查看 --help\n")

    p = Parser(prog="scopecheck")
    p.add_argument("--version", action="version", version="ScopeCheck 1.0.0rc1")
    sub = p.add_subparsers(dest="mode", required=True)
    http = sub.add_parser("record-http", help="本机转发单个 Streamable HTTP 会话，关闭客户端后 Ctrl+C 封口")
    http.add_argument("--upstream", required=True)
    http.add_argument("--listen", default="127.0.0.1:8765")
    http.add_argument("--out", required=True)
    http.add_argument("--observe", action="append", metavar="[NAME=]KIND:PATH")
    a = sub.add_parser("record", help="原样转发 MCP stdio，保留本地原始载荷")
    a.add_argument("--out", help="新录包路径，父目录需已存在。请从 MCP 客户端启动本命令")
    a.add_argument(
        "--eof-on-term", action="store_true", help="客户端以 TERM 断开时先关闭服务输入，超时再转发信号"
    )
    a.add_argument("--observe", action="append", metavar="[NAME=]KIND:PATH", help="独立只读快照")
    for entry in (a, http):
        entry.add_argument("--guard", metavar="POLICY", help="启用 MCP 运行时控权，默认阻断")
        entry.add_argument("--shadow", action="store_true", help="仅观察，仍会真实执行")
        entry.add_argument("--authority-db", metavar="DB", help="独立本地授权库，须同时指定 --task")
        entry.add_argument("--task", help="已签发的任务 ID")
        entry.add_argument("--live", action="store_true", help="向本地授权库记录实时步骤供 inspector ui 查看")
    a.add_argument("command", nargs=argparse.REMAINDER)
    b = sub.add_parser(
        "diff",
        help="两版录包差异，可选合同和外部快照",
        epilog="无合同时仅观察，退出 2。合同检查通过 0，已知失败 1，待核 2，输入错误 3。",
    )
    b.add_argument("--no-snapshots", action="store_true", help="关闭同名快照自动核对")
    b.add_argument("before")
    b.add_argument("after")
    for arg in ("--contract", "--before-snapshot", "--after-snapshot", "--decisions", "--json", "--html"):
        b.add_argument(arg)
    c = sub.add_parser("init", help="按基线生成可编辑策略草案")
    c.add_argument("baseline")
    c.add_argument("--out", required=True)
    pre = sub.add_parser("baseline", help="独立核验单份基线，仅检查声明的合同范围")
    pre.add_argument("baseline")
    for cmd in (pre, c):
        cmd.add_argument("--contract", required=cmd is pre)
        cmd.add_argument("--decisions")
        cmd.add_argument("--sha256", help="来自可信来源的录包摘要")
    b.add_argument("--baseline-sha256")
    ci = sub.add_parser("ci", help="按清单批量核对，输出 PR 摘要")
    ci.add_argument("suite", nargs="?")
    ci.add_argument("--list-templates", action="store_true")
    ci.add_argument("--baseline", help="覆盖基线录包目录")
    ci.add_argument("--candidate", help="覆盖候选录包目录")
    ci.add_argument("--out", help="新建目录，写入 gate.json 和 summary.md")
    ci.add_argument("--details", action="store_true", help="同时保存含业务证据的本地 HTML")
    d = sub.add_parser("demo", help="离线回放已录制的第三方服务，无模型费用")
    d.add_argument("--out", help="新目录，省略时自动创建。演示中预期的红灯不影响复放成功")
    args = p.parse_args()
    if args.mode in ("record", "record-http"):
        if args.live and (not args.guard or not args.task or args.shadow):
            raise ValueError("--live 需要已签发任务与强制 Guard")
        if any(
            isinstance(value, str) and not value.strip()
            for value in (args.guard, args.task, args.authority_db)
        ):
            raise ValueError("Guard 参数不可为空")
        if args.guard:
            if not args.out or bool(args.task) != bool(args.authority_db):
                raise ValueError("Guard 需要 --out，--task 与 --authority-db 须同时给出")
        elif args.shadow or args.task or args.authority_db:
            raise ValueError("运行时控制参数需要 --guard")
    if args.mode == "record-http":
        from . import remote

        return remote.run(args)
    if args.mode == "record":
        cmd = args.command
        cmd = cmd[1:] if cmd[:1] == ["--"] else cmd
        try:
            if args.guard:
                from inspector.relay import session

                with session(args, "stdio") as bridge:
                    return wire.run(cmd, bridge.log, args.eof_on_term, bridge)
            if args.observe:
                from . import observers

                if len(args.observe) != 1:
                    raise ValueError("多源 stdio 录包需指定 --guard")
                return observers.record(cmd, args.out, args.observe[0], args.eof_on_term)
            return wire.record(cmd, args.out, args.eof_on_term)
        except FileNotFoundError as exc:
            if cmd and exc.filename == cmd[0]:
                raise ValueError(
                    f"无法启动 MCP 服务 {Path(cmd[0]).name!r}。检查命令和 PATH，重试请换新录包路径。"
                ) from None
            raise ValueError("找不到录包目录。请先创建 --out 的父目录。") from None
    os.umask(0o077)
    from . import core, drift, protocol, report

    if args.mode == "ci":
        from . import gate

        return gate.execute(args)
    if args.mode in ("init", "baseline"):
        from . import review
        from .observers import sibling

        if args.contract:
            trace = Path(args.baseline)
            snap = sibling(trace)
            obs = snap if snap.is_file() else None
            res = core.compare([trace, trace], args.contract, (obs, obs), args.decisions, args.sha256)
            assessment = res["baseline"]
            print(
                "基线",
                review.HEALTH[assessment["status"]],
                "·",
                ", ".join(report.WHY.get(x, x) for x in assessment["violations"] + assessment["gaps"])
                or "在声明范围内",
            )
            if assessment["violations"]:
                return 1
            if assessment["gaps"]:
                return 2
            if args.mode == "baseline":
                return 0
        else:
            core.require(not args.decisions and not args.sha256, "核验需要 --contract")
            print("基线授权 Unknown · 观察成功不等于获批，草案待核")
        draft = drift.draft(protocol.decode(args.baseline))
        with open(args.out, "x", encoding="utf8") as f:
            f.write(draft)
        print("已写入待核草案", args.out)
        print("请人工核准范围后再设 review: approved。必做动作需补 min，外部终态需补 snapshot。")
        return 0
    if args.mode == "demo":
        from .showcase import replay

        if args.out and Path(args.out).exists():
            raise ValueError("演示目录已存在。请换一个 --out 目录，或直接运行 scopecheck demo 自动新建。")
        return replay(args.out)
    from .observers import sibling

    explicit = (args.before_snapshot, args.after_snapshot)
    core.require(not args.no_snapshots or not any(explicit), "关闭快照时不能指定快照")
    snaps = (
        explicit
        if args.no_snapshots or any(explicit)
        else tuple(sibling(x) if sibling(x).is_file() else None for x in [args.before, args.after])
    )
    core.require(args.contract or not args.baseline_sha256, "核验需要 --contract")
    from .app import sidecar

    sources = (
        args.before,
        args.after,
        *snaps,
        args.contract,
        args.decisions,
        sidecar(args.before),
        sidecar(args.after),
    )
    targets = [Path(x).resolve() for x in (args.html, args.json) if x]
    core.require(
        len(set(targets)) == len(targets) and not set(targets) & {Path(x).resolve() for x in sources if x},
        "输出不能覆盖输入",
    )
    result = core.compare(sources[:2], args.contract, sources[2:4], args.decisions, args.baseline_sha256)
    print(report.render(result), end="")
    if args.json:
        save(args.json, json.dumps(result, indent=2, ensure_ascii=False) + "\n")
    if args.html:
        save(args.html, report.render(result, True))
    return result["exit"]


def main():
    try:
        return run()
    except FileExistsError as exc:
        print(
            f"ScopeCheck 文件已存在 {Path(exc.filename or '').name!r}。请使用新的输出路径。", file=sys.stderr
        )
        return 3
    except FileNotFoundError as exc:
        print(
            f"ScopeCheck 找不到 {Path(exc.filename or '').name!r}。请检查文件路径和当前目录。",
            file=sys.stderr,
        )
        return 3
    except (ValueError, TypeError, AttributeError, OSError, KeyError, IndexError, RecursionError) as exc:
        print(
            "ScopeCheck 输入输出错误",
            type(exc).__name__,
            str(exc) if type(exc) == ValueError else "",
            file=sys.stderr,
        )
        return 3
