"""TimetableFrame rules (hoofdstuk 17 DRG, and the FLEX equivalents).

Operational-day sets are represented as Python ints (bit i = day `epoch + i`) so overlap and
equality checks over hundreds of thousands of journeys stay cheap.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from functools import cached_property

from ..context import DRG, FLEX, N, FrameContext, as_bool, parse_date, private_codes, ref, text
from ..model import WARNING
from . import rule
from .service import _require, ordered_points


@dataclass(slots=True)
class Availability:
    el: object
    start: date | None
    end: date | None
    bits: str
    available: bool


class Calendar:
    """Day masks for the AvailabilityConditions of one CompositeFrame."""

    def __init__(self, ctx: FrameContext):
        self.ctx = ctx
        self.conditions: dict[str, Availability] = {}
        for ac in ctx.all("AvailabilityCondition"):
            bits = "".join((text(ac, N + "ValidDayBits") or "").split())
            self.conditions[ac.get("id")] = Availability(
                ac, parse_date(text(ac, N + "FromDate")), parse_date(text(ac, N + "ToDate")), bits,
                as_bool(text(ac, N + "IsAvailable"), True))
        starts = [a.start for a in self.conditions.values() if a.start] + [d for d in [ctx.valid_from] if d]
        self.epoch = min(starts) if starts else date(2000, 1, 1)
        self.window = self._window_mask()
        self._masks: dict[str, int] = {}

    def _window_mask(self) -> int | None:
        """Days inside the CompositeFrame's ValidBetween; None when it is missing or invalid."""
        first, last = self.ctx.valid_from, self.ctx.valid_to
        if first is None or last is None or last < first:
            return None
        lo = self.offset(first)  # >= 0: the epoch includes valid_from
        return ((1 << ((last - first).days + 1)) - 1) << lo

    def offset(self, d: date) -> int:
        return (d - self.epoch).days

    def mask(self, ac_id: str) -> int:
        m = self._masks.get(ac_id)
        if m is None:
            a = self.conditions.get(ac_id)
            m = 0
            if a is not None and a.start is not None and a.bits and set(a.bits) <= {"0", "1"}:
                m = int(a.bits[::-1], 2) << self.offset(a.start) if self.offset(a.start) >= 0 else 0
            self._masks[ac_id] = m
        return m

    def journey_refs(self, journey) -> list[str]:
        return [r.get("ref") for r in journey.iterfind(f"{N}validityConditions/{N}AvailabilityConditionRef")]

    def effective(self, journey) -> int:
        """Days the journey operates: available conditions minus unavailable ones, within ValidBetween."""
        on = off = 0
        for r in self.journey_refs(journey):
            a = self.conditions.get(r)
            if a is None:
                continue
            if a.available:
                on |= self.mask(r)
            else:
                off |= self.mask(r)
        m = on & ~off
        return m & self.window if self.window is not None else m

    def first_day(self, mask: int) -> date:
        return self.epoch + timedelta(days=(mask & -mask).bit_length() - 1)


def _calendar(ctx: FrameContext) -> Calendar:
    cal = getattr(ctx, "_calendar", None)
    if cal is None:
        cal = ctx._calendar = Calendar(ctx)
    return cal


@rule("TimetableFrame.NoticeAssignment.A", "Minimaal één exploitatierit")
def at_least_one_journey(ctx: FrameContext, report):
    for tf in ctx.frames("TimetableFrame"):
        if tf.find(f"{N}vehicleJourneys/{N}ServiceJourney") is None:
            report(tf, f"TimetableFrame {tf.get('id')} bevat geen ServiceJourney in vehicleJourneys")


@rule("TimetableFrame.AvailabilityCondition", "Cardinaliteiten")
def availability_required(ctx: FrameContext, report):
    for ac in ctx.all("AvailabilityCondition"):
        _require(report, ac, ["FromDate", "ToDate", "ValidDayBits"])


@rule("TimetableFrame.AvailabilityCondition.A", "AvailabilityConditions gelden voor minimaal één dag")
def availability_order(ctx: FrameContext, report):
    for a in _calendar(ctx).conditions.values():
        if a.start is not None and a.end is not None and a.end < a.start:
            report(a.el, f"ToDate {a.end} ligt vóór FromDate {a.start}")


@rule("TimetableFrame.AvailabilityCondition.B", "ValidDayBits gedefinieerd voor geldigheidsperiode")
def availability_bits(ctx: FrameContext, report):
    for a in _calendar(ctx).conditions.values():
        if a.start is None or a.end is None or a.end < a.start:
            continue
        days = (a.end - a.start).days + 1
        if len(a.bits) != days:
            report(a.el, f"Lengte van ValidDayBits ({len(a.bits)}) ≠ aantal dagen van {a.start} t/m {a.end} ({days})")
        elif not set(a.bits) <= {"0", "1"}:
            report(a.el, "ValidDayBits mag alleen de tekens 0 en 1 bevatten")


@rule("TimetableFrame.ServiceJourney", "Cardinaliteiten")
def service_journey_required(ctx: FrameContext, report):
    # Flex journeys have no fixed departure time or time demand type (TMI9 Flex §12.3.1).
    paths = ["ServiceJourneyPatternRef"] if ctx.profile == FLEX else \
        ["DepartureTime", "ServiceJourneyPatternRef", "TimeDemandTypeRef"]
    for sj in ctx.all("ServiceJourney"):
        _require(report, sj, paths)


@rule("TimetableFrame.ServiceJourney.B", "Geldigheden verplicht bij Print=true", {DRG})
def print_needs_validity(ctx: FrameContext, report):
    for sj in ctx.all("ServiceJourney"):
        if as_bool(text(sj, N + "Print"), True) and sj.find(f"{N}validityConditions/*") is None:
            report(sj, f"ServiceJourney {sj.get('id')} (Print=true) heeft geen validityConditions")


@rule("TimetableFrame.ServiceJourney.C", "Geldigheid in dayTypes consistent met validityConditions", {DRG}, WARNING)
def day_types_consistent(ctx: FrameContext, report):
    cal = _calendar(ctx)
    by_type: dict[str, int] = {}
    covered = 0
    for dta in ctx.all("DayTypeAssignment"):
        d = parse_date(text(dta, N + "Date"))
        dt = ref(dta, N + "DayTypeRef")
        if d is None or dt is None or cal.offset(d) < 0 or not as_bool(text(dta, N + "isAvailable"), True):
            continue
        bit = 1 << cal.offset(d)
        by_type[dt] = by_type.get(dt, 0) | bit
        covered |= bit
    if not covered:
        return
    if cal.window is not None:
        covered &= cal.window
    for sj in ctx.all("ServiceJourney"):
        dts = [r.get("ref") for r in sj.iterfind(f"{N}dayTypes/{N}DayTypeRef")]
        if not dts or sj.find(f"{N}validityConditions/*") is None:
            continue
        derived = 0
        for dt in dts:
            derived |= by_type.get(dt, 0)
        derived &= covered
        actual = cal.effective(sj) & covered
        if derived != actual:
            extra, missing = derived & ~actual, actual & ~derived
            parts = []
            if missing:
                parts.append(f"{missing.bit_count()} dag(en) wel in validityConditions maar niet in dayTypes "
                             f"(bv. {cal.first_day(missing)})")
            if extra:
                parts.append(f"{extra.bit_count()} dag(en) wel in dayTypes maar niet in validityConditions "
                             f"(bv. {cal.first_day(extra)})")
            report(sj, f"ServiceJourney {sj.get('id')}: " + "; ".join(parts))


@rule("TimetableFrame.ServiceJourney.D", "JourneyNumber", {DRG})
def journey_number(ctx: FrameContext, report):
    for sj in ctx.all("ServiceJourney"):
        codes = private_codes(sj, "JourneyNumber")
        if not codes or not all(codes):
            report(sj, f"ServiceJourney {sj.get('id')} mist een niet-lege PrivateCode van type 'JourneyNumber'")


class _Lines:
    """Resolve ServiceJourney -> LinePlanningNumber via ServiceJourneyPattern -> Route -> Line."""

    def __init__(self, ctx: FrameContext):
        self.ctx = ctx

    @cached_property
    def lines(self) -> dict:
        return self.ctx.ids("Line") | self.ctx.ids("FlexibleLine")

    @cached_property
    def lpn_by_pattern(self) -> dict[str, str | None]:
        routes, lines = self.ctx.ids("Route"), self.lines
        out = {}
        for pid, jp in self.ctx.ids("ServiceJourneyPattern").items():
            route = routes.get(ref(jp, N + "RouteRef"))
            line_ref = ref(route, N + "LineRef") if route is not None else None
            line = lines.get(line_ref)
            codes = private_codes(line, "LinePlanningNumber") if line is not None else []
            out[pid] = codes[0] if codes else line_ref
        return out

    def lpn(self, sj) -> str | None:
        line_ref = ref(sj, N + "LineRef")
        if line_ref is not None:
            line = self.lines.get(line_ref)
            codes = private_codes(line, "LinePlanningNumber") if line is not None else []
            return codes[0] if codes else line_ref
        return self.lpn_by_pattern.get(ref(sj, N + "ServiceJourneyPatternRef"))


def _data_owner(el) -> str:
    parts = (el.get("id") or "").split(":")
    return parts[1] if len(parts) > 2 else ""


@rule("TimetableFrame.ServiceJourney.E", "Dubbele ritten", {DRG})
def duplicate_journeys(ctx: FrameContext, report):
    cal = _calendar(ctx)
    lines = _Lines(ctx)
    groups: dict[tuple, list] = {}
    for sj in ctx.all("ServiceJourney"):
        jn = private_codes(sj, "JourneyNumber")
        if not jn:
            continue
        groups.setdefault((lines.lpn(sj), jn[0], _data_owner(sj)), []).append(sj)
    for (lpn, jn, owner), journeys in groups.items():
        if len(journeys) < 2:
            continue
        seen = 0
        first_by_day: list[tuple[int, object]] = []
        for sj in journeys:
            m = cal.effective(sj)
            clash = seen & m
            if clash:
                other = next((o for om, o in first_by_day if om & clash), None)
                report(sj, f"Rit {owner}/{lpn}/{jn} ({sj.get('id')}) rijdt op {clash.bit_count()} dag(en) dubbel met "
                           f"{other.get('id') if other is not None else 'een andere rit'} (bv. {cal.first_day(clash)})")
            seen |= m
            first_by_day.append((m, sj))


@rule("TimetableFrame.ServiceJourney.F", "AvailabilityConditions overlappen niet", {DRG})
def availability_overlap(ctx: FrameContext, report):
    cal = _calendar(ctx)
    checked: dict[tuple, str | None] = {}
    for sj in ctx.all("ServiceJourney"):
        refs = tuple(r for r in cal.journey_refs(sj) if cal.conditions.get(r) and cal.conditions[r].available)
        if len(refs) < 2:
            continue
        if refs not in checked:
            seen, msg = 0, None
            for r in refs:
                m = cal.mask(r)
                if seen & m:
                    msg = f"AvailabilityCondition {r} overlapt ({(seen & m).bit_count()} dag(en), " \
                          f"bv. {cal.first_day(seen & m)}) met een andere geldigheid van dezelfde rit"
                    break
                seen |= m
            checked[refs] = msg
        if checked[refs]:
            report(sj, f"ServiceJourney {sj.get('id')}: {checked[refs]}")


@rule("TimetableFrame.ServiceJourney.G", "TimingLink consistentie", {DRG})
def timing_link_consistency(ctx: FrameContext, report):
    patterns, tdts = ctx.ids("ServiceJourneyPattern"), ctx.ids("TimeDemandType")
    cache: dict[tuple, str | None] = {}
    for sj in ctx.all("ServiceJourney"):
        key = (ref(sj, N + "ServiceJourneyPatternRef"), ref(sj, N + "TimeDemandTypeRef"))
        if key not in cache:
            jp, tdt = patterns.get(key[0]), tdts.get(key[1])
            if jp is None or tdt is None:
                cache[key] = None
            else:
                via_pattern = {ref(p, N + "OnwardTimingLinkRef") for p in ordered_points(jp.find(N + "pointsInSequence"))}
                via_pattern.discard(None)
                via_tdt = {ref(j, N + "TimingLinkRef") for j in tdt.iterfind(f"{N}runTimes/{N}JourneyRunTime")}
                if via_pattern == via_tdt:
                    cache[key] = None
                else:
                    only_p, only_t = via_pattern - via_tdt, via_tdt - via_pattern
                    msg = [f"ritpatroon {key[0]} en rijtijdgroep {key[1]} hebben verschillende TimingLinks"]
                    if only_p:
                        msg.append(f"{len(only_p)} alleen in ritpatroon (bv. {sorted(only_p)[0]})")
                    if only_t:
                        msg.append(f"{len(only_t)} alleen in rijtijdgroep (bv. {sorted(only_t)[0]})")
                    cache[key] = "; ".join(msg)
        if cache[key]:
            report(sj, f"ServiceJourney {sj.get('id')}: {cache[key]}")


@rule("TimetableFrame.ServiceJourney.H", "Geen nesting bij derivedFromObjectRef en derivedFromVersionRef", {DRG})
def derived_nesting(ctx: FrameContext, report):
    journeys = ctx.ids("ServiceJourney")
    for sj in ctx.all("ServiceJourney"):
        target_id = sj.get("derivedFromObjectRef")
        if not target_id:
            continue
        target = journeys.get(target_id)
        if target is not None and target.get("derivedFromObjectRef"):
            report(sj, f"ServiceJourney {sj.get('id')} verwijst naar {target_id}, die zelf ook naar "
                       f"{target.get('derivedFromObjectRef')} verwijst (geneste omleiding)")


@rule("TimetableFrame.DeadRun", "Cardinaliteiten", {DRG})
def dead_run_required(ctx: FrameContext, report):
    for dr in ctx.all("DeadRun"):
        _require(report, dr, ["validityConditions", "DepartureTime", "DeadRunJourneyPatternRef", "TimeDemandTypeRef"])


@rule("TimetableFrame.DeadRun.A", "JourneyNumber", {DRG})
def dead_run_number(ctx: FrameContext, report):
    for dr in ctx.all("DeadRun"):
        for code in private_codes(dr, "JourneyNumber"):
            if not code.isdigit() or int(code) <= 0:
                report(dr, f"JourneyNumber '{code}' van DeadRun {dr.get('id')} is geen positief geheel getal")


@rule("TimetableFrame.ServiceJourneyInterchange", "Cardinaliteiten", {DRG})
def interchange_required(ctx: FrameContext, report):
    for sji in ctx.all("ServiceJourneyInterchange"):
        _require(report, sji, ["FromPointRef", "ToPointRef", "FromJourneyRef", "ToJourneyRef"])


# FLEX numbers the overlap rule B; register the same check under that id.
rule("TimetableFrame.ServiceJourney.B", "AvailabilityConditions overlappen niet", {FLEX})(availability_overlap)
