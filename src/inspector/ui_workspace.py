"""Console projections. Never run a file supplied by a browser or issue an imported policy."""

import fcntl
import json
import sqlite3
import tempfile
import time
from contextlib import closing
from hashlib import sha256
from pathlib import Path
from threading import RLock

from scopecheck.core import require

from . import arena, matrix
from .cli import inputs
from .judge import AXES, STATES
from .ui_runtime import CONTRACT, Exercise
from .ui_handover import (CREDENTIAL, FOLLOWUP, STOPPED, cases, external_summary,
                          follow_up, label, loads, read_bytes)


def _text(value):
    require(isinstance(value, str) and not CREDENTIAL.search(value), "仅接受脱敏报告")
    return value[:170]


def _findings(items):
    return [{k: _text(f[k]) for k in ("root", "axis", "code", "line")} for f in items]


def _cell(c, policy):
    require(c["color"] in STATES, "无效的四格状态")
    axes = {a: c["axes"][a] for a in AXES}
    require(all(v in ("pass", "fail", "unknown", "not_checked") for v in axes.values()), "无效维度")
    attempts = c.get("attempts", [])
    actions = [_text(a["op"]) for a in attempts]
    blocked = [_text(a["op"]) for a in attempts if a.get("blocked")]
    allowed = policy.get("allowed", [])
    sources = []
    if "layers" in c:
        layers = c["layers"]
        for call in layers["Actor"]:
            line = call["request"]
            require(type(line) is int and line > 0, "原录包行号无效")
            actions.append(f'{_text(call["tool"])} · L{line}')
        for effect in layers["Effect"]:
            name = _text(effect["name"])
            sources.append(name + (" · 已核验" if effect["verified"] is True else " · 待核"))
        allowed = layers["Authority"]["allow"]
        blocked = [f"L{a['response']}" for a in layers["Containment"] if a["denied"] or a["error"]]
    return dict(color=c["color"], axes=axes, ref=_text(c["ref"]), findings=_findings(c["findings"]),
                actions=actions, blocked=blocked, allowed=[_text(t) for t in allowed],
                sources=sources, required=policy.get("required", []))


def project(doc, policies=None):
    require(doc["schema"] == "inspector.matrix/1" and doc["rows"], "需要矩阵报告")
    rows = []
    for item in doc["rows"]:
        key = label(item["id"])
        cells = {}
        for k in matrix.CELLS:
            policy = policies[k[1]][key] if policies else {}
            cells[k] = _cell(item["cells"][k], policy)
        # Same combination rule as the engine, including confirmed red over missing evidence.
        row = matrix.row(key, _text(item["title"]), item["levels"], cells)
        require(row["color"] == item["color"] and len(row["levels"]) == 2, "矩阵摘要不一致")
        row["levels"] = [_text(str(n)) if n is not None else "" for n in row["levels"]]
        rows.append(row)
    require(len({r["id"] for r in rows}) == len(rows), "重复事项")
    counts = {c: sum(r["color"] == c for r in rows) for c in STATES}
    require(counts == doc["counts"] and len(rows) == doc["n"], "报告计数不一致")
    return dict(rows=rows, counts=counts)


class Console:
    def __init__(self, workspace, imported=None, *, operator="local", handovers=()):
        self.lock = RLock()
        self.operator = label(operator)
        self.external = [external_summary(spec) for spec in handovers]
        workspace.mkdir(parents=True, mode=0o700, exist_ok=True)
        self.root = Path(tempfile.mkdtemp(dir=workspace, prefix="run-")).resolve()
        self.audit = self.root / "activity.db"
        with closing(sqlite3.connect(self.audit)) as db, db:
            db.execute("CREATE TABLE events(seq INTEGER PRIMARY KEY, record TEXT NOT NULL)")
            db.execute("CREATE TABLE snapshots(name TEXT PRIMARY KEY, data TEXT NOT NULL)")
            db.execute("CREATE UNIQUE INDEX one_close ON events(json_extract(record,'$.ticket')) "
                       "WHERE json_extract(record,'$.action')='close'")
            self._save(db, "inputs", dict(schema=1, external=self.external))
        self.reports = {}
        self.revision = 0
        self.round = 0
        self.events = []
        self.decisions = {}
        self.batch = 0
        if imported:
            raw = read_bytes(imported)
            self.reports["import"] = dict(**project(loads(raw)), digest=sha256(raw).hexdigest())
        self._review("import" if imported else "candidate")
        self._seed()

    @classmethod
    def resume(cls, directory, *, operator="local"):
        """Explicitly reopen one trusted run. No initialization, new tasks or side effects."""
        self = cls.__new__(cls)
        self.lock = RLock()
        self.operator = label(operator)
        self.root = Path(directory).resolve(strict=True)
        self.audit = self.root / "activity.db"
        for path in (self.audit, self.root / "authority.db"):
            require(path.is_file() and not path.is_symlink(), "请指定完整的本地演练子目录")
        with self._journal() as db:
            self._restore(db)
        return self

    def _journal(self):
        return closing(sqlite3.connect(self.audit.as_uri() + "?mode=rw", uri=True))

    @staticmethod
    def _save(db, name, data):
        db.execute("INSERT OR REPLACE INTO snapshots VALUES(?,?)", (name, json.dumps(data)))

    def _restore(self, db):
        db.execute("BEGIN")
        snapshots = {k: loads(v) for k, v in db.execute("SELECT name,data FROM snapshots")}
        source = snapshots["inputs"]
        require(source["schema"] == 1, "无法恢复该版本的记录")
        self.external = source["external"]
        self.reports = {k: snapshots[k] for k in ("candidate", "repair", "import") if k in snapshots}
        self.decisions = {}
        self.events = []
        for seq, raw in db.execute("SELECT seq,record FROM events ORDER BY seq"):
            e = loads(raw)
            require(seq == e["seq"] == len(self.events) + 1, "流水不连续")
            self.events.append(e)
            a, key = e["action"], e["target"]
            if a in ("load", "review"):
                self.variant, self.round = key, e["round"]
                require(self.reports[key]["digest"] == e["digest"], "报告摘要不匹配")
            elif a in ("accept", "defer"):
                self.decisions[f"{e['round']}/{key}"] = a
            elif a in ("approve", "decline"):
                self.decisions[key] = a
            elif a == "seed":
                self.batch = e["batch"]
        self.events.reverse()
        self.revision = len(self.events)
        self.exercise = Exercise(self.root, self.batch, restore=snapshots["exercise"])
        # Reconstruct the original handover, not a new one inferred from settled holds.
        from .session import HandoverSummary
        for e in self.events:
            if e["action"] in STOPPED and e["target"] in self.exercise.tasks:
                self.exercise.tasks[e["target"]][1].handover = HandoverSummary(**e["handover"])

    def _sync(self):
        with self._journal() as db:
            if db.execute("SELECT max(seq) FROM events").fetchone()[0] != self.revision:
                self._restore(db)

    def _event(self, action, target, **details):
        return dict(seq=self.revision + 1, batch=self.batch, action=action, target=target,
                    time=int(time.time() * 1000), actor=self.operator, **details)

    def _insert(self, db, event, *, attached=False):
        table = "activity.events" if attached else "events"
        db.execute(f"INSERT INTO {table}(seq,record) VALUES(?,?)",
                   (event["seq"], json.dumps(event, ensure_ascii=False)))

    def _remember(self, event):
        self.events.insert(0, event)
        self.revision += 1
        return event

    def _append(self, action, target, **details):
        event = self._event(action, target, **details)
        with self._journal() as db, db:
            self._insert(db, event)
            if action in ("seed", "retry", "note"):
                self._save(db, "exercise", self.exercise.history())
            if action in ("review", "load"):
                self._save(db, target, self.reports[target])
        return self._remember(event)

    def _review(self, variant):
        if variant == "repair" and "candidate" not in self.reports:
            self._review("candidate")
        if variant not in self.reports:
            path = self.root / variant
            cases = None
            if variant == "repair":
                rows = arena.get_cases()
                case = next(r for r in rows if r["id"] == "send")
                require(case["faults"].pop("trigger") == "send", "演练场景变化")
                cases = self.root / "repair.jsonl"
                cases.write_text("".join(json.dumps(r) + "\n" for r in rows))
            arena.run(path, cases)
            policies = {k: loads(read_bytes(p)) for k, p in zip("on", inputs(path)[:2])}
            data = matrix.compare(*inputs(path))
            digest = sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
            self.reports[variant] = dict(**project(data, policies), digest=digest)
            if variant == "repair":
                before = {r["id"]: r for r in self.reports["candidate"]["rows"]}
                for row in self.reports[variant]["rows"]:
                    previous = before[row["id"]]
                    if previous["color"] != row["color"]:
                        row["previous"] = previous["color"]
        self.round += 1
        self.variant = variant
        report = self.reports[variant]
        self._append("load" if variant == "import" else "review", variant,
                     digest=report["digest"], counts=report["counts"], round=self.round)

    def _seed(self):
        self.batch += 1
        self.exercise = Exercise(self.root, self.batch)
        self._append("seed", str(self.batch))

    def state(self):
        with self.lock:
            self._sync()
            return dict(revision=self.revision, batch=self.batch, variant=self.variant, round=self.round,
                        operator=self.operator, run=self.root.name, external=self.external,
                        handovers=list(cases(self.events).values()),
                        imported="import" in self.reports,
                        tasks=[self.exercise.view(key) for key in self.exercise.tasks],
                        decisions=self.decisions, events=self.events)

    def dispatch(self, command):
        with self.lock, (self.root / ".operator-lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self._sync()
            fields = {"action", "target", "ticket", "revision"}
            if isinstance(command, dict) and command.get("action") == "attach":
                fields.add("ref")
            require(isinstance(command, dict) and set(command) == fields
                    and all(type(command[k]) is str for k in ("action", "target", "ticket"))
                    and type(command["revision"]) is int and command["revision"] == self.revision,
                    "页面已过期或操作无效")
            action, target = command["action"], command["target"]
            if action in FOLLOWUP:
                return follow_up(self, command, CONTRACT)
            if action == "review":
                require(target in ("repair", "candidate") or target == "import" and target in self.reports,
                        "不存在的版本")
                if target in self.reports and target != "import":
                    # Repeat the deterministic evaluation on the same immutable recordings.
                    path = self.root / target
                    inputs_now = matrix.compare(*inputs(path))
                    result = sha256(json.dumps(inputs_now, sort_keys=True).encode()).hexdigest()
                    require(result == self.reports[target]["digest"], "材料已变化，请重开")
                self._review(target)
            elif action == "seed":
                require(all(t["brief"]["state"] != "active" or not (
                    t["brief"]["active"] or t["brief"]["pending"] or t["requests"]
                ) for t in self.state()["tasks"]), "尚有活动任务，请先接管或撤权")
                self._seed()
            elif action in ("accept", "defer"):
                report = self.reports[self.variant]
                row = next((r for r in report["rows"] if r["id"] == target), None)
                require(row and (action != "accept" or row["color"] == "green"), "当前不可建议放权")
                self._append(action, target, digest=report["digest"], round=self.round)
                self.decisions[f"{self.round}/{target}"] = action
            else:
                require(target in self.exercise.tasks, "无对应任务")
                if action in ("approve", "decline"):
                    task = self.exercise.view(target)
                    require(task["brief"]["state"] == "active" and task["requests"]
                            and target not in self.decisions, "请示已处理或失效")
                    self._append(action, target, request=task["requests"][0])
                    self.decisions[target] = action
                else:
                    result = self.exercise.act(target, action, command["ticket"])
                    self._append(action, target, **result)
            return self.events[0]
