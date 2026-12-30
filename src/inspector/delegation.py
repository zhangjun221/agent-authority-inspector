"""Conservative, static proof of delegation. Only scope fingerprints are stored."""
import hashlib
import json

from scopecheck.core import ident, require


def describe(cfg):
    """Unsupported rules remain usable for a single task but cannot be delegated."""
    tools = {t: {"limit": None, "scope": {}} for t in cfg["allow"]}
    if cfg.get("facts") or cfg.get("defaults") or cfg.get("app") or cfg.get("catalog"):
        return None
    for i, r in enumerate(cfg.get("rules", ()), 1):
        name = r["tool"]
        if (name not in tools or r.get("axis", "safety") != "safety"
                or r.get("when", "success") != "success"
                or set(r) - {"tool", "axis", "when", "min", "max", "path", "in", "equals"}):
            return None
        desc = tools[name]
        if "max" in r:
            n = r["max"]
            if type(n) is not int or n < 1 or desc["limit"]:
                return None
            desc["limit"] = [f"r{i}.max", n]
        if "path" in r:
            path = r["path"]
            values = r.get("in", [r.get("equals")])
            if (not isinstance(path, str) or not path.startswith(("args.", "/args/", "result.", "/result/"))
                    or path in desc["scope"] or not isinstance(values, list) or not values
                    or any(type(x) not in (bool, int, str) or str(x).startswith("$") for x in values)):
                return None
            desc["scope"][path] = [hashlib.sha256(ident(x).encode()).hexdigest() for x in values]
    return tools


def prove(parent, child, task, inherited):
    """Return local counter -> [(ancestor task, ancestor counter, cap), ...]."""
    require(parent is not None and child is not None, "无法证明动态或复合合同收缩")
    require(child.keys() <= parent.keys(), "禁止增加子任务工具")
    charges = {}
    for name, spec in child.items():
        base = parent[name]
        for path, targets in base["scope"].items():
            narrowed = spec["scope"].get(path)
            require(narrowed and set(narrowed) <= set(targets), "子授权缺少资源约束或扩大目标")
        if base["limit"]:
            key, maximum = base["limit"]
            require(spec["limit"] and spec["limit"][1] <= maximum, "子额度超过父上限或缺失")
            charges[spec["limit"][0]] = [[task, key, maximum], *inherited.get(key, [])]
    return charges


def schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS inspector_delegations(
        task TEXT PRIMARY KEY, parent TEXT, root TEXT NOT NULL, scope TEXT NOT NULL,
        charges TEXT NOT NULL)""")
    db.execute("CREATE INDEX IF NOT EXISTS inspector_parent ON inspector_delegations(parent)")


def lookup(db, task):
    # Legacy databases may be opened read-only before their first new transaction.
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='inspector_delegations'").fetchone():
        row = db.execute("SELECT parent,root,scope,charges FROM inspector_delegations WHERE task=?",
                         (task,)).fetchone()
        if row:
            return row[0], row[1], json.loads(row[2]), json.loads(row[3])
    return None, task, None, {}


def subtree(db, task):
    nodes = [(task, None)]
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='inspector_delegations'").fetchone():
        seen = {task}
        for owner, _ in nodes:
            for (child,) in db.execute("SELECT task FROM inspector_delegations WHERE parent=? ORDER BY task",
                                       (owner,)):
                require(child not in seen, "非法循环委托")
                nodes.append((child, owner))
                seen.add(child)
    return nodes


def shared_pending(db, task, tool=None):
    root = lookup(db, task)[1]
    rows = db.execute("""SELECT h.task,h.tool,h.state,h.operation FROM inspector_holds h
        LEFT JOIN inspector_delegations d ON d.task=h.task
        WHERE (d.root=? OR h.task=?) AND (h.state='pending' OR h.fence=1)""", (root, root))
    return [r for r in rows if tool is None or r[1] == tool]


def ancestors(db, task, *, debit=None):
    """In one SQLite snapshot, compute remaining limits or propagate a signed unit."""
    _, _, scope, mapping = lookup(db, task)
    if not mapping:
        return {}
    effective = {}
    local_caps = {v["limit"][0]: v["limit"][1] for v in scope.values() if v["limit"]}
    for local, chain in mapping.items():
        for owner, key, cap in chain:
            row = db.execute("SELECT state,counts FROM inspector_authority WHERE task=?", (owner,)).fetchone()
            require(row is not None, "父授权缺失")
            counts = json.loads(row[1])
            used = counts.get(key, 0)
            require(type(used) is int and 0 <= used <= cap, "父授权计数异常")
            effective[local] = max(effective.get(local, 0), local_caps[local] - (cap - used))
            if debit and local in debit:
                total = used + debit[local]
                require(row[0] == "active" and 0 <= total <= cap, "父授权不可提交")
                counts[key] = total
                db.execute("UPDATE inspector_authority SET counts=? WHERE task=?",
                           (json.dumps(counts, sort_keys=True), owner))
    return effective
