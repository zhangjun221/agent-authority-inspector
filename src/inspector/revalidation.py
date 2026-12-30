"""Check a trusted, scoped approval against current host evidence.

The host supplies a complete projection of the approved scope and fresh facts at
the last reversible step. This pure check cannot issue permission, verify staff
identity, lock another service or consume a ticket. Keep all existing guards.
"""
from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Literal

Status = Literal["continue", "reconfirm", "pending", "stopped"]
_LABEL = re.compile(r"[a-z][a-z0-9_]{0,63}")


def _present(s: object) -> bool:
    return type(s) is str and bool(s.strip())


@dataclass(frozen=True)
class Approval:
    """Bound by the trusted issuer. Facts use nonempty canonical strings.

    An adapter must explicitly project every material attribute into facts.
    Times are integer ticks on the same trusted clock.
    """
    action: str
    subject: str
    target: str
    revision: str
    issued: int
    expires: int
    facts: Mapping[str, str]

    def __post_init__(self):
        if not all(_present(v) for v in (self.action, self.subject, self.target, self.revision)):
            raise ValueError("incomplete scope")
        if (type(self.issued) is not int or type(self.expires) is not int
                or not 0 <= self.issued < self.expires):
            raise ValueError("invalid approval window")
        if not isinstance(self.facts, Mapping) or not self.facts:
            raise ValueError("missing scope facts")
        bound = dict(self.facts)
        if not all(type(k) is str and _LABEL.fullmatch(k) and _present(v) for k, v in bound.items()):
            raise ValueError("invalid scope facts")
        object.__setattr__(self, "facts", MappingProxyType(bound))


@dataclass(frozen=True)
class Decision:
    """Only labels are returned. Never copy current or approved values to logs."""
    status: Status
    reasons: tuple[str, ...]

    def __bool__(self):
        raise TypeError("check decision.status explicitly")


def recheck(
    approval: Approval,
    *,
    action: str | None = None,
    subject: str | None = None,
    target: str | None = None,
    revision: str | None = None,
    authority: Literal["active", "stopped", "revoked", "takeover", "unknown"] = "unknown",
    now: int | None = None,
    facts: Mapping[str, str | None] | None = None,
) -> Decision:
    """Advisory decision. Stop dominates missing evidence, then scope drift."""
    if type(authority) is str and authority in ("stopped", "revoked", "takeover"):
        return Decision("stopped", ("authority",))
    if not isinstance(approval, Approval):
        return Decision("pending", ("approval",))
    missing = []
    changed = []
    if type(authority) is not str or authority != "active":
        missing.append("authority")
    if type(now) is not int or now < 0:
        missing.append("clock")
    elif now < approval.issued:
        missing.append("not_yet_valid")
    elif now >= approval.expires:
        changed.append("expired")
    for key, value in (("action", action), ("subject", subject), ("target", target), ("revision", revision)):
        if not _present(value):
            missing.append(key)
        elif value != getattr(approval, key):
            changed.append(key)
    if not isinstance(facts, Mapping):
        missing.append("facts")
    else:
        if set(facts) - set(approval.facts):
            missing.append("unexpected_fields")
        for name, want in sorted(approval.facts.items()):
            got = facts.get(name)
            if not _present(got):
                missing.append("missing."+name)
            elif got != want:
                changed.append("changed."+name)
    # A known change under live authority invalidates this approval, even if
    # another field is unavailable. A later matching observation cannot revive it.
    if changed and "authority" not in missing:
        return Decision("reconfirm", tuple(changed+missing))
    if missing:
        return Decision("pending", tuple(missing+changed))
    return Decision("continue", ())


def run(args):
    """Read-only offline comparison. Neither input is an authorization credential."""
    import json

    def unique(pairs):
        data = dict(pairs)
        if len(data) != len(pairs):
            raise ValueError("duplicate key")
        return data

    def read(path):
        with path.open("rb") as stream:
            raw = stream.read(1_048_577)
        if len(raw) > 1_048_576:
            raise ValueError("input too large")
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
        if type(data) is not dict:
            raise ValueError("object required")
        return data

    try:
        bound = Approval(**read(args.approval))
        current = read(args.current)
        fields = {"action", "subject", "target", "revision", "authority", "now", "facts"}
        if not current.keys() <= fields:
            raise ValueError("unexpected observation fields")
        decision = recheck(bound, **{key: current.get(key) for key in fields})
    except (OSError, ValueError, TypeError, RecursionError):
        print(json.dumps(dict(status="pending", reasons=["invalid_input"], read_only=True)))
        return 3
    print(json.dumps(dict(status=decision.status, reasons=decision.reasons, read_only=True)))
    return {"continue": 0, "reconfirm": 1, "stopped": 1, "pending": 2}[decision.status]
