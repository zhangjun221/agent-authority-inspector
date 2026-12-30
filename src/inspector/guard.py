"""Opt-in Python mediation. Only the trusted application receives the recorder and authority."""

import sqlite3
import time
from contextlib import closing, contextmanager
from threading import RLock

from scopecheck import core
from scopecheck.capture import capture
from scopecheck.protocol import payload, refused

from .authority import Receipt
from .delegation import ancestors
from .projection import load, project
from .recording import Tools


def _tool_sql(op, table, field, database, source):
    # Guard owns the transaction boundary and ledger. Trusted Python tools are not sandboxed.
    if op in (
        sqlite3.SQLITE_TRANSACTION,
        sqlite3.SQLITE_SAVEPOINT,
        sqlite3.SQLITE_ATTACH,
        sqlite3.SQLITE_DETACH,
    ):
        return sqlite3.SQLITE_DENY
    target = field if op == sqlite3.SQLITE_ALTER_TABLE else table
    if (target or "").lower().startswith("inspector_") and op != sqlite3.SQLITE_READ:
        return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK


def _host_sql(op, table, field, database, source):
    # Before Python 3.11, set_authorizer(None) installs a non-callable callback.
    # Once the tool returns only the host's final checks and transaction end remain.
    if op in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ):
        return sqlite3.SQLITE_OK
    if op == sqlite3.SQLITE_TRANSACTION and table in ("COMMIT", "ROLLBACK"):
        return sqlite3.SQLITE_OK
    if op == sqlite3.SQLITE_UPDATE and table == "inspector_authority" and source is None:
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


class _ToolRefused(Exception):
    """Internal unwind so an explicit business refusal rolls back but is returned unchanged."""


class Blocked(PermissionError):
    def __init__(self, note):
        self.decision = note["decision"]
        self.reasons = tuple(note["reasons"])
        super().__init__(self.decision + " · " + ", ".join(self.reasons))


class Gate:
    def __init__(self, contract, mode, authority):
        self.cfg, _, self.digest = load(contract)
        core.require(mode in ("shadow", "enforce"), "mode 需为 shadow 或 enforce")
        core.require(self.cfg.get("review") != "required", "先核准授权草案")
        self.mode = mode
        self.authority = authority
        self.history = []
        self.counts = {}
        self.uncertain = set()
        self.lock = RLock()
        self.pending = set()

    def _check(self, call, phase, db=None, *, reserve=False, incomplete=False):
        event, note = call["event"], call["note"]
        counts = self.counts
        live = None
        if self.authority:
            try:
                if db is None:
                    with closing(self.authority.connect()) as reader:
                        live = self.authority.read(reader, self.digest)
                else:
                    live = self.authority.read(db, self.digest)
            except (OSError, sqlite3.Error, ValueError, TypeError):
                live = ("unknown", {}, None)
        with self.lock:
            # Only a completed, previously released response may establish a prerequisite.
            history = [e for e in self.history if e["response"] < event["request"]]
            now = time.time_ns()
            probe = dict(event, time_ns=now)
            boundary = "return" if phase == "return" else "request"
            try:
                fail, gap, claims = project(self.cfg, history, probe, boundary)
            except (KeyError, AttributeError, ValueError, TypeError, IndexError):
                fail, gap, claims = [], ["unresolved_policy"], []
            if incomplete:
                gap.append("incomplete_record")
            if live:
                state, ledger, changed = live
                note["state"] = state
                note["changed_ns"] = changed
                if state == "unknown":
                    gap.append("missing_authority")
                elif state != "active":
                    fail.append(state)
                shared = call["atomic"] or call.get("proxy")
                if shared and self.mode == "shadow":
                    # Simulate consumption within this shadow session, never spend the real grant.
                    for key, used in ledger.items():
                        counts[key] = max(counts.get(key, 0), used)
                elif shared:
                    counts = ledger
                elif claims:
                    gap.append("shared_limit_requires_atomic")
            if any(r["tool"] == event["name"] and "targets" in r for r in self.cfg.get("rules", [])):
                if any(name == event["name"] and req != event["request"] for name, req in self.pending):
                    gap.append("pending_targets")
            if live and db is not None and phase in ("dispatch", "submit") and self.mode == "enforce":
                stop = self.authority.barrier(db, event, call.get("proxy"), claims)
                if stop == "pending":
                    note["quota"] = "pending"
                    gap.append(stop)
                elif stop:
                    fail.append(stop)
            inherited = ancestors(db, self.authority.task) if db is not None and claims else {}
            for key, limit in claims:
                if "pending" in gap:
                    continue
                if max(counts.get(key, 0), inherited.get(key, 0)) >= limit:
                    if key in self.uncertain:
                        gap.append(key + ".unconfirmed_spend")
                    else:
                        fail.append(key + (".replay" if key.endswith("grant") else ".too_many_calls"))
            decision = "deny" if fail else "unknown" if gap else "allow"
            reasons = list(dict.fromkeys(fail + gap))
            note["checks"].append(
                dict(
                    phase=phase,
                    time_ns=now,
                    decision=decision,
                    reasons=reasons,
                    missing=list(dict.fromkeys(gap)),
                )
            )
            if decision == "deny" or note["decision"] == "allow":
                note["decision"] = decision
            note["reasons"] = list(dict.fromkeys(note["reasons"] + reasons))
            if decision != "allow" and self.mode == "enforce":
                note["action"] = "withheld" if phase == "return" else "blocked"
                raise Blocked(note)
            if reserve:
                if not call["atomic"]:
                    call.setdefault("reserved", []).extend(key for key, _ in claims)
                for key, _ in claims:
                    counts[key] = counts.get(key, 0) + 1
                if db is not None and self.mode == "enforce" and claims:
                    self.authority.spend(db, self.digest, counts)
                    if call.get("proxy"):
                        note["held"] = [key for key, _ in claims]
                        if phase == "dispatch":
                            note["ticket"] = self.authority.reserve(db, self.digest, event, note["held"])
                            note["quota"] = "pending"

    def proxy_check(self, call, phase, incomplete):
        """Commit only the reservation. No database transaction spans a network call."""
        note = call["note"]
        call["proxy"] = True
        note["boundary"] = "proxy"
        try:
            if self.authority and self.mode == "enforce":
                with self.authority.transaction() as conn:
                    self._check(call, phase, conn, reserve=True, incomplete=incomplete)
                    if phase == "return" and "ticket" in note:
                        event = call["event"]
                        rpc = event["rpc"]
                        # Free text, accepted and isError=false cannot prove a commit.
                        body = rpc.get("structuredContent")
                        if (
                            not event["error"]
                            and not event["denied"]
                            and isinstance(body, dict)
                            and set(body) == {"committed"}
                            and body["committed"] is True
                        ):
                            note["quota"] = self.authority._settle(
                                conn, Receipt(note["ticket"], "applied", "structured.commit", True, True)
                            )
                        if note["quota"] != "consumed":
                            note.update(decision="unknown", action="withheld", reasons=["pending"])
                            raise Blocked(note)
            else:
                self._check(call, phase, reserve=True, incomplete=incomplete)
        except (sqlite3.Error, ValueError, RuntimeError) as exc:
            note.update(
                decision="unknown",
                action="blocked" if phase == "dispatch" else "withheld",
                reasons=["authority_unavailable"],
            )
            note["checks"].append(dict(phase=phase, time_ns=time.time_ns(), decision="unknown"))
            raise Blocked(note) from exc

    def start(self, name, args, request, stamp, atomic):
        event = dict(
            name=name,
            args=args,
            request=request,
            response=None,
            time_ns=stamp,
            result=None,
            rpc=None,
            denied=None,
            error=None,
        )
        note = dict(
            mode=self.mode,
            contract=self.digest,
            atomic=atomic,
            decision="allow",
            action="forwarded",
            checks=[],
            reasons=[],
        )
        if self.authority:
            note["task"] = self.authority.task
        return dict(event=event, note=note, atomic=atomic)

    @contextmanager
    def dispatch(self, call, incomplete):
        note = call["note"]
        with self.lock:
            self._check(call, "entry", reserve=not call["atomic"], incomplete=incomplete)
            self.pending.add((call["event"]["name"], call["event"]["request"]))
        if not call["atomic"]:
            yield None
            return
        entered = False
        try:
            with self.authority.transaction() as db:
                self._check(call, "submit", db)
                entered = True
                db.set_authorizer(_tool_sql)
                try:
                    yield db
                finally:
                    db.set_authorizer(_host_sql)
                # A return-dependent grant is consumed by Guard, after the callback loses access.
                self._check(call, "return", db, reserve=True, incomplete=call["incomplete"])
                result = call["event"]["result"]
                if (
                    self.mode == "enforce"
                    and isinstance(result, dict)
                    and (result.get("denied") is True or result.get("allowed") is False)
                ):
                    raise _ToolRefused()
                # Check the trusted clock again and consume under the same SQLite writer lock.
                self._check(call, "commit", db, reserve=True)
            note["action"] = "committed"
        except _ToolRefused:
            note["action"] = "rolled_back"
        except BaseException as exc:
            if entered:
                note["action"] = "rolled_back"
            elif not isinstance(exc, Blocked):
                note.update(decision="unknown", action="blocked", reasons=["authority_unavailable"])
                raise Blocked(note) from exc
            raise

    def inspect(self, call, result, incomplete):
        event = call["event"]
        value = payload(result)
        event.update(
            result=value,
            rpc=result,
            response=event["request"] + 1,
            denied=refused(value),
            error=bool(result.get("isError")),
        )
        if call.get("proxy"):
            self.proxy_check(call, "return", incomplete)
        elif call["atomic"]:
            call["incomplete"] = incomplete
        else:
            self._check(call, "return", reserve=True, incomplete=incomplete)

    def finish(self, call, result, line):
        event, note = call["event"], call["note"]
        self.pending.discard((event["name"], event["request"]))
        value = payload(result)
        event.update(
            response=line,
            result=value,
            rpc=result,
            error=bool(result.get("isError")),
            denied=refused(value),
        )
        if (event["error"] or event["denied"]) and note["action"] == "forwarded":
            note["action"] = "tool_error" if event["error"] else "tool_denied"
            if call.get("reserved"):
                self.uncertain.update(call["reserved"])
                if note["decision"] == "allow":
                    note["decision"] = "unknown"
                note["reasons"].append("unconfirmed_spend")
        if note["action"] == "withheld":
            event["error"] = True
        self.history.append(event)
        result["_meta"] = {"inspector/guard": note}


@contextmanager
def guard(out_path, *, contract, observe=(), mode="enforce", authority=None):
    """Use the same contract as inspector matrix. Shadow permits all tool calls."""
    gate = Gate(contract, mode, authority)
    with capture(out_path, observe, "python-guard") as log:
        tools = Tools(log, gate)
        try:
            yield tools
        finally:
            tools.closed = True
            if gate.pending:
                log.failed = True
