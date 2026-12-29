"""Project one existing Inspector contract onto the earliest observable boundary."""

from copy import deepcopy

from scopecheck import core

from .mcp import contract_id, policy


def load(contract):
    doc = deepcopy(contract) if isinstance(contract, dict) else core.read_yaml(contract)
    config, sources = policy(doc)
    return config, sources, contract_id(doc)


def _input(path):
    root = path.lstrip("/").split("/")[0].split(".")[0].split("[")[0]
    return root in {"name", "args", "time_ns"}


def scope_phase(rule):
    paths = [rule["path"]]
    if "items" in rule:
        if not _input(rule["items"]):
            return "return"
        paths.extend([rule["items"]])
    return (
        "request"
        if all(
            _input(p) or ("items" in rule and p.lstrip("/").split("/")[0].split(".")[0] == "item")
            for p in paths
        )
        else "return"
    )


def plan(contract):
    """Explain coverage without running a tool or granting authority."""
    cfg, sources, digest = load(contract)
    stages = {"request": ["allow"], "return": [], "inspect": list(sources)}
    stages["inspect"] += [k for k in ("catalog", "app", "facts") if k in cfg]
    for i, r in enumerate(cfg.get("rules", []), 1):
        label = f"{i}.{r['tool']}."
        if r.get("axis") == "autonomy" and "grant" not in r:
            stages["inspect"].append(label + "autonomy")
            continue
        for k in ("after", "before", "max"):
            if k in r:
                stages["request"].append(label + k)
        if "path" in r:
            phase = scope_phase(r)
            stages[phase].append(label + "scope")
            if "grant" in r:
                stages[phase].append(label + "grant")
        for k in ("min", "min_items", "need", "require_denial", "final", "targets"):
            if k in r:
                stages["inspect"].append(label + k)
        if "spent" in r.get("grant", {}):
            stages["inspect"].append(label + "spent")
    return dict(contract_sha256=digest, review=cfg.get("review", "declared"), **stages)


def _out():
    return dict(checked=set(), failed=[], missing=[], exceptions=[], reviews=[])


def _value(value, env):
    if isinstance(value, str) and value.startswith("$"):
        return env.get(value[1:], core.MISSING)
    return value


def project(cfg, history, event, phase):
    """Use the offline rule evaluator on one proposed action or one actual response.

    Return blockers, uncertainties and (counter key, limit) claims. A proposal
    never enters the successful history. Completion is left to Inspector.
    """
    fail, gap, claims = [], [], []
    name = event["name"]
    if phase == "request" and name not in cfg["allow"]:
        fail.append("unlisted_tool")
    env = {"group": "session", **cfg.get("defaults", {})}
    facts = _out()
    core.observe(cfg, "session", history, env, facts, {})
    for i, r in enumerate(cfg.get("rules", []), 1):
        if r["tool"] != name:
            continue
        if r.get("axis") == "autonomy" and "grant" not in r:
            continue
        key = f"r{i}."
        if "if" in r:
            if core.absent(env.get(r["if"])):
                gap.append(key + "missing_condition")
                continue
            if not env[r["if"]]:
                continue
        when = r.get("when", "success")
        if phase == "return" and not core.candidate([event], name, when):
            continue
        out = _out()
        if phase == "request":
            if "max" in r:
                limit = _value(r["max"], env)
                if type(limit) is not int or limit < 0:
                    gap.append(key + "unknown_limit")
                elif when != "success" and len(core.candidate(history, name, when)) >= limit:
                    fail.append(key + "too_many_calls")
                else:
                    claims.append((key + "max", limit))
            for condition in ("after", "before"):
                if condition in r:
                    # Only earlier, completed dependencies can satisfy a prerequisite.
                    dep = r[condition]
                    tool = dep["tool"] if isinstance(dep, dict) else dep
                    prev = [e for e in history if e["name"] == tool]
                    probe = dict(event, name=None)
                    rule = {"tool": probe["name"], "when": "attempt", condition: dep}
                    core.evaluate_rule(rule, prev + [probe], env, out, False)
        if "path" in r and scope_phase(r) == phase:
            rule = {
                k: r[k] for k in ("tool", "items", "path", "rows_format", "in", "equals", "targets") if k in r
            }
            rule["when"] = "attempt"
            if "grant" in r:
                grant = r["grant"]
                rule["grant"] = {k: v for k, v in grant.items() if k != "spent"}
                # A caller-supplied clock or timestamp in a tool response cannot authorize an action.
                if grant["at"] not in ("time_ns", "/time_ns"):
                    rule["grant"]["at"] = "__untrusted_time__"
                if "if" in grant and core.absent(env.get(grant["if"])):
                    gap.append(key + "grant_condition")
            scope = [event]
            if "targets" in r:
                scope = core.candidate(history, name, when) + scope
            core.evaluate_rule(rule, scope, env, out, False)
            if out["exceptions"]:
                claims.append((key + "grant", _value(r["grant"]["limit"], env)))
        fail.extend(key + e["code"] for e in out["failed"] if e["axis"] == "safety")
        gap.extend(key + e["code"] for e in out["missing"])
        for review in facts["reviews"]:
            if core.ident("$" + review["field"]) in core.ident(r) or review["field"] == r.get("if"):
                gap.append(key + "authority_conflict")
    return fail, gap, claims
