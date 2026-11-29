"""ServiceFrame rules (hoofdstuk 16 DRG, and the FLEX equivalents)."""

from __future__ import annotations

import re
from collections import Counter

from ..context import (DRG, FLEX, G, N, FrameContext, as_bool, location_of, parse_duration_seconds,
                       parse_poslist, private_codes, ref, text)
from . import TIMETABLE, rule
from .resource import VEHICLE_SUBMODES, _submode

# Coordinates are compared with a small tolerance to absorb rounding of the exported values.
COORD_TOLERANCE_M = 1.0


def ordered_points(container) -> list:
    """Children of a pointsInSequence, ordered by @order when every point has one."""
    if container is None:
        return []
    pts = [p for p in container if isinstance(p.tag, str)]
    try:
        return sorted(pts, key=lambda p: int(p.get("order")))
    except (TypeError, ValueError):
        return pts


def _require(report, el, paths: list[str]) -> None:
    for p in paths:
        child = el.find("/".join(N + s if not s.startswith("gml:") else G + s[4:] for s in p.split("/")))
        if child is None:
            report(el, f"{p} is verplicht in {el.tag[len(N):]} {el.get('id') or ''}".rstrip())


def _required_rule(suffix: str, tag: str, paths: list[str], profiles=frozenset({DRG})):
    @rule(suffix, "Cardinaliteiten", profiles)
    def check(ctx: FrameContext, report):
        for el in ctx.all(tag):
            _require(report, el, paths)
    return check


_required_rule("ServiceFrame.RoutePoint", "RoutePoint", ["Location"])
_required_rule("ServiceFrame.RouteLink", "RouteLink", ["Distance", "gml:LineString", "FromPointRef", "ToPointRef"])
_required_rule("ServiceFrame.Route", "Route", ["LineRef", "DirectionType", "pointsInSequence"])
_required_rule("ServiceFrame.Line", "Line", ["Name", "TransportMode", "OperatorRef", "TypeOfServiceRef",
                                             "Monitored", "AccessibilityAssessment"])
_required_rule("ServiceFrame.DestinationDisplay", "DestinationDisplay", ["Name", "FrontText"])
_required_rule("ServiceFrame.ScheduledStopPoint", "ScheduledStopPoint", ["Name", "Location",
                                                                         "projections/PointProjection"])
_required_rule("ServiceFrame.StopArea", "StopArea", ["Name"])
_required_rule("ServiceFrame.PassengerStopAssignment", "PassengerStopAssignment", ["ScheduledStopPointRef"])
_required_rule("ServiceFrame.FlexibleStopAssignment", "FlexibleStopAssignment",
               ["ScheduledStopPointRef", "FlexibleStopPlaceRef"], TIMETABLE)
_required_rule("ServiceFrame.TimingPoint", "TimingPoint", ["Name", "Location", "projections/PointProjection"])
_required_rule("ServiceFrame.TimingLink", "TimingLink", ["Distance", "FromPointRef", "ToPointRef"])
_required_rule("ServiceFrame.ServiceJourneyPattern", "ServiceJourneyPattern",
               ["RouteRef", "DestinationDisplayRef", "pointsInSequence"])
_required_rule("ServiceFrame.Notice", "Notice", ["Text"])
_required_rule("ServiceFrame.NoticeAssignment", "NoticeAssignment", ["NoticeRef", "NoticedObjectRef"])
# Flex (TMI9 Flex hoofdstuk 11) has its own, lighter cardinalities.
_required_rule("ServiceFrame.ScheduledStopPoint", "ScheduledStopPoint", ["Name", "Location"], {FLEX})
_required_rule("ServiceFrame.PassengerStopAssignment", "PassengerStopAssignment", ["ScheduledStopPointRef"], {FLEX})
_required_rule("ServiceFrame.TimingLink", "TimingLink", ["FromPointRef", "ToPointRef"], {FLEX})
_required_rule("ServiceFrame.ServiceJourneyPattern", "ServiceJourneyPattern", ["pointsInSequence"], {FLEX})


@rule("ServiceFrame.AccessibilityAssessment", "Cardinaliteiten", {DRG})
def accessibility(ctx: FrameContext, report):
    for line in ctx.all("Line"):
        for aa in line.iterfind(N + "AccessibilityAssessment"):
            _require(report, aa, ["MobilityImpairedAccess"])
            lims = aa.find(N + "limitations")
            if lims is not None:
                if lims.find(N + "AccessibilityLimitation") is None:
                    report(lims, "limitations moet minimaal één AccessibilityLimitation bevatten")
                for lim in lims.iterfind(N + "AccessibilityLimitation"):
                    _require(report, lim, ["WheelchairAccess"])


# ---------------------------------------------------------------- routes / links (geometry)

def _route_link_endpoints(ctx: FrameContext):
    points = ctx.ids("RoutePoint")
    for rl in ctx.all("RouteLink"):
        fp = points.get(ref(rl, N + "FromPointRef"))
        tp = points.get(ref(rl, N + "ToPointRef"))
        yield rl, (location_of(fp) if fp is not None else None), (location_of(tp) if tp is not None else None)


@rule("ServiceFrame.RouteLink.A", "Minimale afstand", {DRG})
def route_link_distance(ctx: FrameContext, report):
    for rl, a, b in _route_link_endpoints(ctx):
        d = text(rl, N + "Distance")
        if a is None or b is None or d is None:
            continue
        try:
            dist = float(d)
        except ValueError:
            report(rl, f"Distance '{d}' is geen getal")
            continue
        crow = ctx.geo.dist(a, b)
        if dist + COORD_TOLERANCE_M < crow:
            report(rl, f"Distance {dist:.0f} m is kleiner dan de hemelsbrede afstand {crow:.0f} m tussen "
                       f"FromPoint en ToPoint")


@rule("ServiceFrame.RouteLink.B", "Geografisch pad", {DRG})
def route_link_path(ctx: FrameContext, report):
    for rl, a, b in _route_link_endpoints(ctx):
        coords = parse_poslist(rl.find(f"{G}LineString/{G}posList"))
        if not coords or a is None or b is None:
            continue
        ds, de = ctx.geo.dist(coords[0], a), ctx.geo.dist(coords[-1], b)
        if ds > COORD_TOLERANCE_M:
            report(rl, f"LineString begint {ds:.1f} m naast de coördinaat van FromPointRef")
        if de > COORD_TOLERANCE_M:
            report(rl, f"LineString eindigt {de:.1f} m naast de coördinaat van ToPointRef")


@rule("ServiceFrame.passingThrough.A", "Logische punten op het geografische pad", {DRG})
def passing_through(ctx: FrameContext, report):
    aps = ctx.ids("ActivationPoint")
    for rl in ctx.all("RouteLink"):
        pols = rl.findall(f"{N}passingThrough/{N}PointOnLink")
        if not pols:
            continue
        coords = parse_poslist(rl.find(f"{G}LineString/{G}posList"))
        for pol in pols:
            ap = aps.get(ref(pol, N + "ActivationPointRef"))
            loc = location_of(ap) if ap is not None else None
            if loc is None or not coords:
                continue
            nearest = min(ctx.geo.dist(loc, c) for c in coords)
            if nearest > COORD_TOLERANCE_M:
                report(pol, f"Coördinaat van {ap.get('id')} komt niet voor in de LineString van {rl.get('id')} "
                            f"(dichtstbijzijnde punt {nearest:.1f} m)")


@rule("ServiceFrame.PointOnLink.A", "DistanceFromStart < RouteLink.Distance", {DRG})
def point_on_link_distance(ctx: FrameContext, report):
    for rl in ctx.all("RouteLink"):
        try:
            total = float(text(rl, N + "Distance") or "nan")
        except ValueError:
            continue
        for pol in rl.iterfind(f"{N}passingThrough/{N}PointOnLink"):
            try:
                dfs = float(text(pol, N + "DistanceFromStart") or "nan")
            except ValueError:
                continue
            if not dfs < total:
                report(pol, f"DistanceFromStart {dfs:g} is niet kleiner dan RouteLink.Distance {total:g}")


@rule("ServiceFrame.Route.A", "Minimaal twee PointOnRoute", {DRG})
def route_min_points(ctx: FrameContext, report):
    for route in ctx.all("Route"):
        n = len(route.findall(f"{N}pointsInSequence/{N}PointOnRoute"))
        if n < 2:
            report(route, f"Route {route.get('id')} heeft {n} PointOnRoute, minimaal 2 verwacht")


@rule("ServiceFrame.PointOnRoute.A", "OnwardRouteLink begint bij RoutePointRef", {DRG})
def point_on_route_links(ctx: FrameContext, report):
    links = ctx.ids("RouteLink")
    for route in ctx.all("Route"):
        pts = ordered_points(route.find(N + "pointsInSequence"))
        for i, por in enumerate(pts):
            rp = ref(por, N + "RoutePointRef")
            link_ref = ref(por, N + "OnwardRouteLinkRef")
            if link_ref is None:
                if i < len(pts) - 1:
                    report(por, f"PointOnRoute {por.get('id')} mist OnwardRouteLinkRef (niet het laatste punt)")
                continue
            rl = links.get(link_ref)
            if rl is None:
                continue  # dangling reference: reported by Algemeen.Referenties
            if ref(rl, N + "FromPointRef") != rp:
                report(por, f"FromPointRef van {link_ref} ({ref(rl, N + 'FromPointRef')}) ≠ RoutePointRef {rp}")
            if i + 1 < len(pts):
                nxt = ref(pts[i + 1], N + "RoutePointRef")
                if ref(rl, N + "ToPointRef") != nxt:
                    report(por, f"ToPointRef van {link_ref} ({ref(rl, N + 'ToPointRef')}) ≠ RoutePointRef van het "
                                f"volgende punt ({nxt})")


# ---------------------------------------------------------------- lines

@rule("ServiceFrame.Line.A", "VehicleMode")
def line_mode(ctx: FrameContext, report):
    for line in ctx.all("Line") + ctx.all("FlexibleLine"):
        mode = text(line, N + "TransportMode")
        if mode is not None and mode not in VEHICLE_SUBMODES:
            report(line, f"TransportMode '{mode}' wordt niet ondersteund in het NL-profiel "
                         f"({' | '.join(VEHICLE_SUBMODES)})")


@rule("ServiceFrame.Line.B", "TransportSubmode")
def line_submode(ctx: FrameContext, report):
    for line in ctx.all("Line") + ctx.all("FlexibleLine"):
        mode, sub = text(line, N + "TransportMode"), _submode(line)
        if sub is None or mode not in VEHICLE_SUBMODES:
            continue
        allowed = VEHICLE_SUBMODES[mode]
        tag, value = sub
        if allowed is None or value not in allowed or tag.lower() != f"{mode}submode":
            report(line, f"TransportSubmode {tag}='{value}' past niet bij TransportMode '{mode}'")


@rule("ServiceFrame.Line.C", "LinePlanningNumber")
def line_planning_number(ctx: FrameContext, report):
    for line in ctx.all("Line") + ctx.all("FlexibleLine"):
        codes = private_codes(line, "LinePlanningNumber")
        if not codes or not all(codes):
            report(line, f"Line {line.get('id')} mist een niet-lege PrivateCode van type 'LinePlanningNumber'")


_VETAG = re.compile(r"vetag", re.I)


@rule("ServiceFrame.Line.D", "ExternalLineRef")
def line_external_ref(ctx: FrameContext, report):
    for line in ctx.all("Line") + ctx.all("FlexibleLine"):
        for ext in line.iterfind(N + "ExternalLineRef"):
            if _VETAG.search(ext.get("type") or "") and not (ext.get("ref") or "").strip():
                report(ext, f"ExternalLineRef van type '{ext.get('type')}' heeft een lege ref")


@rule("ServiceFrame.Line.E", "GroupOfLines indeling")
def group_of_lines(ctx: FrameContext, report):
    groups = ctx.all("GroupOfLines")
    if not groups:
        return
    line_ids = set(ctx.ids("Line")) | set(ctx.ids("FlexibleLine"))
    grouped = set()
    for g in groups:
        for lr in g.iterfind(f"{N}members/*"):
            r = lr.get("ref")
            grouped.add(r)
            if r not in line_ids:
                report(lr, f"GroupOfLines {g.get('id')} noemt Line '{r}' die niet in de levering is gedefinieerd")
    for lid, line in (ctx.ids("Line") | ctx.ids("FlexibleLine")).items():
        if lid not in grouped:
            report(line, f"Line {lid} is niet opgenomen in een GroupOfLines")


# ---------------------------------------------------------------- destination displays

@rule("ServiceFrame.DestinationDisplay.A", "DestinationCode", {DRG})
def destination_code(ctx: FrameContext, report):
    for dd in ctx.all("DestinationDisplay"):
        codes = private_codes(dd, "DestinationCode")
        if not codes or not all(codes):
            report(dd, f"DestinationDisplay {dd.get('id')} mist een niet-lege PrivateCode van type 'DestinationCode'")


@rule("ServiceFrame.Via.A", "Name zonder 'via'", {DRG})
def via_name(ctx: FrameContext, report):
    for dd in ctx.all("DestinationDisplay"):
        for via in dd.iter(N + "Via"):
            name = via.find(N + "Name")
            if name is None:
                report(via, "Name is verplicht in Via")
            elif (name.text or "").strip().lower().startswith("via "):
                report(name, f"Via Name '{name.text.strip()}' mag niet beginnen met 'via '")


REQUIRED_LENGTHS = (16, 19, 21, 24)
_MAX_LENGTH = re.compile(r"^(?:NL:)?BISON:DisplayTextLength:(\d+)$")


def _variant_length(variant) -> int | None:
    ml = text(variant, f"{N}Extensions/{N}MaxLength")
    m = _MAX_LENGTH.match(ml or "")
    return int(m.group(1)) if m else None


@rule("ServiceFrame.DestinationDisplayVariant.A", "Lengtevarianten compleetheid", {DRG})
def variant_completeness(ctx: FrameContext, report):
    for dd in ctx.all("DestinationDisplay"):
        present = {_variant_length(v) for v in dd.iterfind(f"{N}variants/{N}DestinationDisplayVariant")}
        missing = [str(n) for n in REQUIRED_LENGTHS if n not in present]
        if missing:
            report(dd, f"DestinationDisplay {dd.get('id')} mist lengtevariant(en) {', '.join(missing)}")


@rule("ServiceFrame.DestinationDisplayVariant.B", "Lengtevarianten correctheid", {DRG})
def variant_lengths(ctx: FrameContext, report):
    for dd in ctx.all("DestinationDisplay"):
        for v in dd.iterfind(f"{N}variants/{N}DestinationDisplayVariant"):
            n = _variant_length(v)
            if n is None:
                continue
            for name in [v.find(N + "Name")] + v.findall(f"{N}vias/{N}Via/{N}Name"):
                if name is not None and len((name.text or "").strip()) > n:
                    report(name, f"Tekst '{name.text.strip()}' ({len(name.text.strip())} tekens) is langer dan "
                                 f"de lengtevariant {n}")


@rule("ServiceFrame.DestinationDisplayVariant.Extensions.A", "Lengtevariant referentie", {DRG})
def variant_reference(ctx: FrameContext, report):
    for dd in ctx.all("DestinationDisplay"):
        for v in dd.iterfind(f"{N}variants/{N}DestinationDisplayVariant"):
            ml = text(v, f"{N}Extensions/{N}MaxLength")
            if ml is None:
                report(v, f"DestinationDisplayVariant {v.get('id')} mist Extensions/MaxLength")
            elif not _MAX_LENGTH.match(ml):
                report(v, f"MaxLength '{ml}' is geen verwijzing naar de BISON-enumeratie DisplayTextLength")


# ---------------------------------------------------------------- stops

@rule("ServiceFrame.ScheduledStopPoint.A", "UserStopCode")
def user_stop_code(ctx: FrameContext, report):
    for ssp in ctx.all("ScheduledStopPoint"):
        codes = private_codes(ssp, "UserStopCode")
        if not codes or not all(codes):
            report(ssp, f"ScheduledStopPoint {ssp.get('id')} mist een niet-lege PrivateCode van type 'UserStopCode'")


@rule("ServiceFrame.PointProjection.B", "Projecteer op een RoutePoint", {DRG})
def point_projection(ctx: FrameContext, report):
    route_points = ctx.ids("RoutePoint")
    for tag in ("ScheduledStopPoint", "TimingPoint"):
        for pt in ctx.all(tag):
            refs = pt.findall(f"{N}projections/{N}PointProjection/{N}ProjectToPointRef")
            to_rp = [r for r in refs if r.get("nameOfRefClass") == "RoutePoint"]
            if len(to_rp) != 1:
                report(pt, f"{tag} {pt.get('id')} heeft {len(to_rp)} ProjectToPointRef met "
                           f"nameOfRefClass='RoutePoint', precies 1 verwacht")
            for r in to_rp:
                if route_points and r.get("ref") not in route_points:
                    report(r, f"ProjectToPointRef '{r.get('ref')}' verwijst niet naar een RoutePoint")


@rule("ServiceFrame.StopArea.A", "UserStopAreaCode", {DRG})
def user_stop_area_code(ctx: FrameContext, report):
    for sa in ctx.all("StopArea"):
        if any(c == "" for c in private_codes(sa, "UserStopAreaCode")):
            report(sa, f"StopArea {sa.get('id')} heeft een lege PrivateCode van type 'UserStopAreaCode'")


@rule("ServiceFrame.PassengerStopAssignment.A", "QuayRef is verplicht")
def stop_assignment_quay(ctx: FrameContext, report):
    for psa in ctx.all("PassengerStopAssignment"):
        if psa.find(N + "QuayRef") is None or not ref(psa, N + "QuayRef"):
            report(psa, f"PassengerStopAssignment {psa.get('id')} mist QuayRef")


@rule("ServiceFrame.PassengerStopAssignment.B", "PassengerStopAssignment volledig")
def stop_assignment_complete(ctx: FrameContext, report):
    assignments = ctx.all("PassengerStopAssignment")
    if ctx.profile == FLEX:
        assignments = assignments + ctx.all("FlexibleStopAssignment")
    counts = Counter(ref(a, N + "ScheduledStopPointRef") for a in assignments)
    for sid, ssp in ctx.ids("ScheduledStopPoint").items():
        n = counts.get(sid, 0)
        if n != 1:
            report(ssp, f"ScheduledStopPoint {sid} komt {n}× voor in de stopAssignments (precies 1 verwacht)")


@rule("ServiceFrame.TimingPoint.A", "UserStopCode", {DRG})
def timing_point_code(ctx: FrameContext, report):
    for tp in ctx.all("TimingPoint"):
        if any(c == "" for c in private_codes(tp, "UserStopCode")):
            report(tp, f"TimingPoint {tp.get('id')} heeft een lege PrivateCode van type 'UserStopCode'")


@rule("ServiceFrame.TimingLink.A", "Gebruik altijd 'nameOfRefClass' bij FromPointRef en ToPointRef")
def timing_link_ref_class(ctx: FrameContext, report):
    ssps, tps = ctx.ids("ScheduledStopPoint"), ctx.ids("TimingPoint")
    for tl in ctx.all("TimingLink"):
        for tag in ("FromPointRef", "ToPointRef"):
            r = tl.find(N + tag)
            if r is None:
                continue
            cls = r.get("nameOfRefClass")
            actual = "ScheduledStopPoint" if r.get("ref") in ssps else "TimingPoint" if r.get("ref") in tps else None
            if not cls:
                report(r, f"{tag} van {tl.get('id')} mist nameOfRefClass")
            elif ctx.profile == FLEX and cls != "ScheduledStopPoint":
                report(r, f"{tag}/@nameOfRefClass is '{cls}', moet voor flex 'ScheduledStopPoint' zijn")
            elif cls not in ("ScheduledStopPoint", "TimingPoint"):
                report(r, f"{tag}/@nameOfRefClass '{cls}' is niet ScheduledStopPoint of TimingPoint")
            elif actual is not None and cls != actual:
                report(r, f"{tag}/@nameOfRefClass is '{cls}' maar '{r.get('ref')}' is een {actual}")


# ---------------------------------------------------------------- journey patterns

@rule("ServiceFrame.ServiceJourneyPattern.A", "Minimaal twee punten", {DRG})
def sjp_min_points(ctx: FrameContext, report):
    for tag in ("ServiceJourneyPattern", "DeadRunJourneyPattern"):
        for jp in ctx.all(tag):
            n = len(ordered_points(jp.find(N + "pointsInSequence")))
            if n < 2:
                report(jp, f"{tag} {jp.get('id')} heeft {n} punt(en) in pointsInSequence, minimaal 2 verwacht")


@rule("ServiceFrame.ServiceJourneyPattern.A", "Altijd exact twee punten", {FLEX})
def sjp_flex_points(ctx: FrameContext, report):
    for jp in ctx.all("ServiceJourneyPattern"):
        n = len(ordered_points(jp.find(N + "pointsInSequence")))
        if n != 2:
            report(jp, f"ServiceJourneyPattern {jp.get('id')} heeft {n} punten, voor flexritten precies 2 verwacht")


def _is_wait(point) -> bool:
    return bool(as_bool(text(point, N + "IsWaitPoint"), False))


@rule("ServiceFrame.StopPointInJourneyPattern.A", "IsWaitPoint is true voor eerste halte", {DRG})
def first_is_wait(ctx: FrameContext, report):
    for jp in ctx.all("ServiceJourneyPattern"):
        pts = ordered_points(jp.find(N + "pointsInSequence"))
        if pts and pts[0].tag == N + "StopPointInJourneyPattern" and not _is_wait(pts[0]):
            report(pts[0], f"Eerste punt van {jp.get('id')} moet IsWaitPoint=true hebben")


def boarding_flags(ctx: FrameContext, jp) -> list[tuple[object, bool, bool]]:
    """(StopPointInJourneyPattern, ForBoarding, ForAlighting) in order, applying SSP fallback and defaults.

    Both flags default to true, as in NeTEx. (The NL spec table §16.14.3 lists 'false' as the default
    for ForAlighting, but 'true' for ForBoarding; read literally, every pattern that omits the flag
    would have no alighting stop at all, which is not how the profile is used in practice.)
    """
    ssps = ctx.ids("ScheduledStopPoint")
    out = []
    for p in ordered_points(jp.find(N + "pointsInSequence")):
        if p.tag != N + "StopPointInJourneyPattern":
            continue
        ssp = ssps.get(ref(p, N + "ScheduledStopPointRef"))
        b = as_bool(text(p, N + "ForBoarding"))
        a = as_bool(text(p, N + "ForAlighting"))
        if b is None:
            b = as_bool(text(ssp, N + "ForBoarding"), True) if ssp is not None else True
        if a is None:
            a = as_bool(text(ssp, N + "ForAlighting"), True) if ssp is not None else True
        out.append((p, b, a))
    return out


@rule("ServiceFrame.StopPointInJourneyPattern.B", "Boarding en Alighting", {DRG})
def boarding_and_alighting(ctx: FrameContext, report):
    for jp in ctx.all("ServiceJourneyPattern"):
        flags = boarding_flags(ctx, jp)
        if flags and not any(b for _, b, _ in flags):
            report(jp, f"{jp.get('id')} heeft geen enkele halte met ForBoarding=true")
        if flags and not any(a for _, _, a in flags):
            report(jp, f"{jp.get('id')} heeft geen enkele halte met ForAlighting=true")


# C and D are checked on the first/last stop *index* of each kind. A terminal stop that allows both
# boarding and alighting (the NeTEx default when the flags are omitted) is accepted; what is rejected
# is an alight-only stop before every boarding stop, or a board-only stop after every alighting stop.

@rule("ServiceFrame.StopPointInJourneyPattern.C", "Altijd instappen vóór uitstappen", {DRG})
def board_before_alight(ctx: FrameContext, report):
    for jp in ctx.all("ServiceJourneyPattern"):
        flags = boarding_flags(ctx, jp)
        first_alight = next((i for i, (_, _, a) in enumerate(flags) if a), None)
        first_board = next((i for i, (_, b, _) in enumerate(flags) if b), None)
        if first_alight is not None and (first_board is None or first_alight < first_board):
            report(flags[first_alight][0], f"In {jp.get('id')} ligt de eerste uitstaphalte vóór de eerste instaphalte")


@rule("ServiceFrame.StopPointInJourneyPattern.D", "Altijd uitstappen ná instappen", {DRG})
def alight_after_board(ctx: FrameContext, report):
    for jp in ctx.all("ServiceJourneyPattern"):
        flags = boarding_flags(ctx, jp)
        last_board = max((i for i, (_, b, _) in enumerate(flags) if b), default=None)
        last_alight = max((i for i, (_, _, a) in enumerate(flags) if a), default=None)
        if last_board is not None and (last_alight is None or last_board > last_alight):
            report(flags[last_board][0], f"In {jp.get('id')} ligt de laatste instaphalte ná de laatste uitstaphalte")


@rule("ServiceFrame.StopPointInJourneyPattern.B", "Alleen instappen bij eerste halte", {FLEX})
def flex_first(ctx: FrameContext, report):
    for jp in ctx.all("ServiceJourneyPattern"):
        flags = boarding_flags(ctx, jp)
        if flags and not (flags[0][1] and not flags[0][2]):
            report(flags[0][0], f"Eerste halte van {jp.get('id')} moet ForBoarding=true en ForAlighting=false hebben")


@rule("ServiceFrame.StopPointInJourneyPattern.C", "Alleen uitstappen bij laatste halte", {FLEX})
def flex_last(ctx: FrameContext, report):
    for jp in ctx.all("ServiceJourneyPattern"):
        flags = boarding_flags(ctx, jp)
        if len(flags) > 1 and not (not flags[-1][1] and flags[-1][2]):
            report(flags[-1][0], f"Laatste halte van {jp.get('id')} moet ForBoarding=false en ForAlighting=true hebben")


def _onward_rules(point_tag: str, ref_tag: str, letter_link: str, letter_consistent: str):
    @rule(f"ServiceFrame.{point_tag}.{letter_link}", "OnwardTimingLink", {DRG})
    def onward_required(ctx: FrameContext, report):
        for tag in ("ServiceJourneyPattern", "DeadRunJourneyPattern"):
            for jp in ctx.all(tag):
                pts = ordered_points(jp.find(N + "pointsInSequence"))
                for p in pts[:-1]:
                    if p.tag == N + point_tag and p.find(N + "OnwardTimingLinkRef") is None:
                        report(p, f"{point_tag} {p.get('id')} mist OnwardTimingLinkRef (niet het laatste punt)")

    @rule(f"ServiceFrame.{point_tag}.{letter_consistent}", "Consistentie", {DRG})
    def consistent(ctx: FrameContext, report):
        links = ctx.ids("TimingLink")
        for tag in ("ServiceJourneyPattern", "DeadRunJourneyPattern"):
            for jp in ctx.all(tag):
                for p in jp.iterfind(f"{N}pointsInSequence/{N}{point_tag}"):
                    tl = links.get(ref(p, N + "OnwardTimingLinkRef"))
                    if tl is None:
                        continue
                    own, frm = ref(p, N + ref_tag), ref(tl, N + "FromPointRef")
                    if own != frm:
                        report(p, f"{ref_tag} {own} ≠ FromPointRef {frm} van OnwardTimingLink {tl.get('id')}")


_onward_rules("StopPointInJourneyPattern", "ScheduledStopPointRef", "E", "F")
_onward_rules("TimingPointInJourneyPattern", "TimingPointRef", "B", "C")


@rule("ServiceFrame.TimingPointInJourneyPattern.A", "IsWaitPoint is true voor eerste halte", {DRG})
def first_timing_point_wait(ctx: FrameContext, report):
    for jp in ctx.all("ServiceJourneyPattern"):
        pts = ordered_points(jp.find(N + "pointsInSequence"))
        if pts and pts[0].tag == N + "TimingPointInJourneyPattern" and not _is_wait(pts[0]):
            report(pts[0], f"Eerste punt van {jp.get('id')} moet IsWaitPoint=true hebben")


# ---------------------------------------------------------------- time demand types

DAY = 24 * 3600


def _realistic(value: str | None, what: str, el, report) -> None:
    secs = parse_duration_seconds(value)
    if secs is None:
        report(el, f"{what} '{value}' is geen geldige duur")
    elif not 0 < secs < DAY:
        report(el, f"{what} {value} moet groter zijn dan 0 seconden en kleiner dan 24 uur")


@rule("ServiceFrame.TimeDemandType", "Cardinaliteiten", {DRG})
def time_demand_type_required(ctx: FrameContext, report):
    for tdt in ctx.all("TimeDemandType"):
        rts = tdt.find(N + "runTimes")
        if rts is None or rts.find(N + "JourneyRunTime") is None:
            report(tdt, f"TimeDemandType {tdt.get('id')} moet minimaal één JourneyRunTime bevatten")
        for container, child in (("waitTimes", "JourneyWaitTime"), ("layovers", "JourneyLayover")):
            c = tdt.find(N + container)
            if c is not None and c.find(N + child) is None:
                report(c, f"Laat {container} weg of neem hierin minimaal één {child} op")
        for jrt in tdt.iterfind(f"{N}runTimes/{N}JourneyRunTime"):
            _require(report, jrt, ["TimingLinkRef", "RunTime"])
        for jwt in tdt.iterfind(f"{N}waitTimes/{N}JourneyWaitTime"):
            if jwt.find(N + "ScheduledStopPointRef") is None and jwt.find(N + "TimingPointRef") is None:
                report(jwt, "Neem een ScheduledStopPointRef óf TimingPointRef op")
            _require(report, jwt, ["WaitTime"])
        for jl in tdt.iterfind(f"{N}layovers/{N}JourneyLayover"):
            if jl.find(N + "ScheduledStopPointRef") is None and jl.find(N + "TimingPointRef") is None:
                report(jl, "Neem een ScheduledStopPointRef óf TimingPointRef op")
            _require(report, jl, ["Layover"])


@rule("ServiceFrame.JourneyRunTime.A", "Uniekheid", {DRG})
def run_time_unique(ctx: FrameContext, report):
    for tdt in ctx.all("TimeDemandType"):
        seen = Counter(ref(j, N + "TimingLinkRef") for j in tdt.iterfind(f"{N}runTimes/{N}JourneyRunTime"))
        for link, n in seen.items():
            if n > 1:
                report(tdt, f"TimingLinkRef {link} komt {n}× voor in de runTimes van {tdt.get('id')}")


@rule("ServiceFrame.JourneyRunTime.B", "Realistische waarde", {DRG})
def run_time_value(ctx: FrameContext, report):
    for tdt in ctx.all("TimeDemandType"):
        for j in tdt.iterfind(f"{N}runTimes/{N}JourneyRunTime"):
            if j.find(N + "RunTime") is not None:
                _realistic(text(j, N + "RunTime"), "RunTime", j, report)


@rule("ServiceFrame.JourneyWaitTime.A", "Realistische waarde", {DRG})
def wait_time_value(ctx: FrameContext, report):
    for tdt in ctx.all("TimeDemandType"):
        for j in tdt.iterfind(f"{N}waitTimes/{N}JourneyWaitTime"):
            if j.find(N + "WaitTime") is not None:
                _realistic(text(j, N + "WaitTime"), "WaitTime", j, report)


@rule("ServiceFrame.JourneyLayover.A", "Realistische waarde", {DRG})
def layover_value(ctx: FrameContext, report):
    for tdt in ctx.all("TimeDemandType"):
        for j in tdt.iterfind(f"{N}layovers/{N}JourneyLayover"):
            if j.find(N + "Layover") is not None:
                _realistic(text(j, N + "Layover"), "Layover", j, report)
