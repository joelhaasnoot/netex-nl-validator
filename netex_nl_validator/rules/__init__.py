"""Profile-rule registry.

Rule ids follow the specifications: `<PROFILE>.<Frame>.<Element>.<Letter>`, e.g.
`DRG.ServiceFrame.Line.C`. A rule is registered once with its profile-less suffix and the set of
profiles (DRG / FLEX / VEH / REF) it applies to; the reported id is prefixed with the profile of
the CompositeFrame being checked.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from lxml import etree

from ..context import DRG, FLEX, REF, VEH, FrameContext, element_id
from ..model import ERROR, Collector

ALL_PROFILES = frozenset({DRG, FLEX, VEH, REF})
TIMETABLE = frozenset({DRG, FLEX})

# Where a rule comes from. PROFILE rules are stated by the BISON specifications, as a numbered
# rule or in an element's definition table. OPENOV rules are this validator's own: checks that
# follow from how NeTEx works or from what the specifications leave implicit, so a reader can see
# which findings are the profile's judgement and which are ours. NETEX rules are the NeTEx
# standard's own judgement, taken from the documentation in its schema: what it deprecates.
PROFILE, OPENOV, NETEX = "profiel", "openov", "netex"


@dataclass(frozen=True)
class Rule:
    suffix: str
    title: str
    profiles: frozenset[str]
    severity: str
    fn: Callable[[FrameContext, "Reporter"], None]
    source: str = PROFILE


RULES: list[Rule] = []


def rule(suffix: str, title: str, profiles=TIMETABLE, severity: str = ERROR, source: str = PROFILE):
    def deco(fn):
        RULES.append(Rule(suffix, title, frozenset(profiles), severity, fn, source))
        return fn
    return deco


class Reporter:
    """Callable handed to a rule: report(element, message)."""

    __slots__ = ("out", "rule_id", "severity", "source", "title")

    def __init__(self, out: Collector, rule_id: str, severity: str, title: str,
                 source: str = PROFILE):
        self.out, self.rule_id, self.severity, self.title = out, rule_id, severity, title
        self.source = source

    def __call__(self, el: etree._Element | None, message: str) -> None:
        if el is None or not self.out.wants_sample(self.rule_id):
            self.out.add(self.rule_id, self.severity, self.title, message, source=self.source)
        else:
            self.out.add(self.rule_id, self.severity, self.title, message,
                         line=el.sourceline, element_id=element_id(el), source=self.source)


def run_rules(ctx: FrameContext, out: Collector, only: set[str] | None = None,
              skip: set[str] | None = None) -> None:
    for r in RULES:
        if ctx.profile not in r.profiles:
            continue
        rule_id = f"{ctx.profile}.{r.suffix}"
        if only and not any(rule_id.startswith(o) or r.suffix.startswith(o) for o in only):
            continue
        if skip and any(rule_id.startswith(s) or r.suffix.startswith(s) for s in skip):
            continue
        try:
            r.fn(ctx, Reporter(out, rule_id, r.severity, r.title, r.source))
        except Exception as e:  # noqa: BLE001 - a crashing rule must not hide the other results
            out.add(f"{rule_id}.internal-error", ERROR, "Validator internal error",
                    f"{type(e).__name__}: {e}")


# Importing the modules registers their rules.
from . import general, composite, resource, service, timetable, calendar_vehicle, deprecated  # noqa: E402,F401
