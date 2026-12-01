"""Hoofdstuk 'Algemeen' and GML rules; these apply to every profile."""

from __future__ import annotations

import re
from datetime import date

from lxml import etree

from ..context import GML, N, NL_BOUNDS, FrameContext, parse_pos, parse_poslist
from ..model import WARNING
from ..reference import PLANNED, codespace

G_POS = "{%s}pos" % GML
G_POSLIST = "{%s}posList" % GML
from . import ALL_PROFILES, OPENOV, TIMETABLE, rule

# The schematron spells the [UniqueValue] part out as this character class, so an id that packs
# several codes into it needs a separator from this set: 'HA2135|HA3185|bus' does not qualify.
_ID_PART = r"[a-zA-Z0-9\-_]+"
_ID_CHARS = "alleen letters, cijfers, '-' en '_'"
_ID_GENERIC = re.compile(rf"^NL:[a-zA-Z0-9]+:[a-zA-Z0-9]+:{_ID_PART}$")
_ID_BY_TYPE = {
    N + "CompositeFrame": (re.compile(rf"^NL:[a-zA-Z0-9]+:CompositeFrame:{_ID_PART}$"),
                           "NL:[Codespace]:CompositeFrame:[UniqueValue]"),
    N + "GeneralFrame": (re.compile(rf"^NL:[a-zA-Z0-9]+:GeneralFrame:{_ID_PART}$"),
                         "NL:[Codespace]:GeneralFrame:[UniqueValue]"),
    N + "Codespace": (re.compile(rf"^NL:BISON:Codespace:{_ID_PART}$"), "NL:BISON:Codespace:[UniqueValue]"),
    N + "ValueSet": (re.compile(rf"^NL:[a-zA-Z0-9]+:ValueSet:{_ID_PART}$"), "NL:[Codespace]:ValueSet:[UniqueValue]"),
    N + "TypeOfFrame": (re.compile(rf"^NL:BISON:TypeOfFrame:{_ID_PART}$"), "NL:BISON:TypeOfFrame:[UniqueValue]"),
}
_CENTRAL = re.compile(r"^NL:(DOVA|BISON):")
# A number, or 'any'. The DRG chapter says the version attribute "moet een getal zijn", but the
# profile's own versioning section is more specific (§5.2 of TMI9 NeTEx-NL 9.4.0): an object may
# carry version="any", which means the version of the frame that defines it, and the XSD gives the
# attribute exactly that default. Only the frames themselves must be numbered -- "Elk VersionFrame
# krijgt een versie waarde ongelijk aan 'any'" -- which CompositeFrame.Frameversie checks.
_VERSION = re.compile(r"^(\d+|any)$")


# A convention of long standing rather than a hard rule (and neither the 9.3 nor the 9.4 XSD
# constrains the id format), so it is reported as a warning.
@rule("Algemeen.Elementidentificatie.A", "Elementidentificatie", ALL_PROFILES, WARNING)
def element_identification(ctx: FrameContext, report):
    # Mirrors the schematron pattern: the first matching rule wins for each element.
    for el in ctx.with_id:
        ident = el.get("id")
        typed = _ID_BY_TYPE.get(el.tag)
        if typed is not None:
            rx, form = typed
            if not rx.match(ident):
                report(el, f"{el.tag[len(N):]} id '{ident}' heeft niet de vorm {form} ({_ID_CHARS})")
            continue
        version = el.get("version")
        if _CENTRAL.match(ident):
            if not _ID_GENERIC.match(ident):
                report(el, f"id '{ident}' heeft niet de vorm "
                           f"NL:[Codespace]:[ObjectType]:[UniqueValue] ({_ID_CHARS})")
            if version != "any":
                report(el, f"Element uit DOVA-lijsten/BISON-enumeraties '{ident}' moet version='any' hebben "
                           f"(gevonden: {version!r})")
            continue
        if not _ID_GENERIC.match(ident):
            report(el, f"id '{ident}' heeft niet de vorm "
                           f"NL:[Codespace]:[ObjectType]:[UniqueValue] ({_ID_CHARS})")
        if version is not None and not _VERSION.match(version):
            report(el, f"version '{version}' van '{ident}' is geen getal en niet 'any'")


@rule("Algemeen.LegeElementen", "Leeg element", ALL_PROFILES, WARNING, source=OPENOV)
def empty_elements(ctx: FrameContext, report):
    """An element carrying nothing: no text, no children, no attribute that holds a value.

    <Presentation/> says neither a colour nor that there is none, and a consumer cannot tell it
    from an element that was left out -- except that it now has to handle both. Whether the
    producer wrote <Presentation/> or <Presentation></Presentation> makes no difference: they are
    the same element to any parser, and both are reported here.

    An id or a version alone does not count as content, while any other attribute does, so a
    reference like <QuayRef ref="..."/> is not empty but a bare <QuayRef/> is.
    """
    for el in ctx.cf.iter():
        if not isinstance(el.tag, str):
            continue                                  # comment or processing instruction
        if len(el) or (el.text or "").strip():
            continue
        if set(el.attrib) - {"id", "version"}:
            continue
        report(el, f"<{etree.QName(el).localname}/> is leeg: geen tekst, geen kindelementen en "
                   f"geen attribuut met inhoud")


@rule("Algemeen.Uniekheid", "Unieke identificatie", ALL_PROFILES, source=OPENOV)
def unique_ids(ctx: FrameContext, report):
    # Equivalent of the xsd:unique/xsd:key constraints: an (id, version) pair is defined once.
    seen: dict[tuple[str, str | None], int] = {}
    for el in ctx.with_id:
        key = (el.get("id"), el.get("version"))
        if key in seen:
            report(el, f"id '{key[0]}' (version {key[1]}) is al gedefinieerd op regel {seen[key]}")
        else:
            seen[key] = el.sourceline


@rule("Algemeen.Referenties", "Verwijzingen zijn resolvebaar", ALL_PROFILES, source=OPENOV)
def references_resolve(ctx: FrameContext, report):
    """Every ref must point to an object in this delivery or in the central (BISON/DOVA/CHB) lists.

    Replaces the xsd:keyref constraints, which can only see the delivery itself and therefore
    reject references to centrally maintained objects that the spec allows to be left out.
    """
    local_ids = ctx.doc.tag_by_id
    central = ctx.doc.reference_ids
    loaded = ctx.doc.reference_codespaces
    verdict: dict[str, bool] = {}

    def resolvable(r: str) -> bool:
        ok = verdict.get(r)
        if ok is None:
            space = codespace(r)
            ok = verdict[r] = (r in local_ids or r in central
                               or (space in ("BISON", "DOVA", "CHB") and space not in loaded))
        return ok

    for el in ctx.with_ref:
        tag = el.tag
        # Only <XxxRef ref="…"/> elements; External*Ref point into other systems by design.
        if not tag.endswith("Ref") or not tag.startswith(N) or tag.startswith(N + "External"):
            continue
        r = el.get("ref")
        if not resolvable(r):
            report(el, f"{tag[len(N):]} verwijst naar '{r}', dat niet in de levering of de centrale lijsten voorkomt")
            continue
        cls = el.get("nameOfRefClass")
        if cls is not None:
            target = local_ids.get(r)
            if target is not None and cls != target:
                report(el, f"{tag[len(N):]}/@nameOfRefClass is '{cls}', maar '{r}' is een {target}")
    for el in ctx.with_responsibility_set:
        r = el.get("responsibilitySetRef")
        if not resolvable(r):
            report(el, f"@responsibilitySetRef verwijst naar '{r}', dat niet in de levering of de centrale lijsten "
                       f"voorkomt")


# A delivery reaches the stop register through these two references. In practice it is always
# QuayRef, from a PassengerStopAssignment: no delivery in the corpus names a StopPlace at all.
_STOP_REFS = (N + "QuayRef", N + "StopPlaceRef")


def _withdrawn(ctx: FrameContext, status: str):
    """Refs to a quay or stop place the CHB gives `status` over the period the delivery covers.

    A status has to be in effect on both sides of the delivery to be held against it.

    Behind it: the register was recorded no later than publication. It says what a stop's status
    is *now*; a delivery published before the register last touched that status was right when it
    was published, and the mirror keeps a delivery for a year. mutationdate is only an upper bound
    on when the stop was withdrawn -- the register carries no date for that -- so this gate is
    conservative, letting a stale finding through late rather than early.

    Ahead of it: the status takes effect no later than the end of the delivery's own validity. A
    stop that goes out of use after the last day the delivery is for is in service throughout it,
    and saying otherwise would be wrong about the timetable as published. EBS has the case the
    other way round -- NeTEx_EBS_ZW_20261125T114800_20261213_20270220 calls at a quay that goes
    out of use on 13 December, the day that delivery starts -- which is exactly a finding.
    """
    withdrawn = ctx.doc.stop_status
    if not withdrawn:
        return                      # register not mirrored: nothing to say
    until = ctx.valid_to or ctx.valid_from or ctx.published
    for el in ctx.with_ref:
        if el.tag not in _STOP_REFS:
            continue
        entry = withdrawn.get(el.get("ref"))
        if entry is None or entry.status != status:
            continue
        if (ctx.published is not None and entry.changed is not None
                and entry.changed > ctx.published):
            continue
        if until is not None and entry.effective is not None and entry.effective > until:
            continue
        yield el, entry


def _stop_message(el: etree._Element, entry, verdict: str) -> str:
    when = f", bijgewerkt {entry.changed.isoformat()}" if entry.changed else ""
    return (f"{el.tag[len(N):]} verwijst naar '{el.get('ref')}', {verdict} in het CHB "
            f"(status '{entry.status}'{when})")


@rule("Algemeen.Haltestatus.A", "Halte is opgeheven in het CHB", TIMETABLE, source=OPENOV)
def stop_is_expired(ctx: FrameContext, report):
    """A delivery sends passengers to a quay or stop place the register has withdrawn.

    Hoofdstuk 6.1 makes a passenger stop a point "waarvoor een QuayCode bekend is in het CHB",
    coupled in a PassengerStopAssignment. The profile does not say the code must still be in use,
    which is why this is an OpenOV rule -- but an expired stop is not coming back, and a timetable
    that still calls there is telling the traveller to wait somewhere that no longer exists.

    An expired stop is also absent from EPIAP, so Algemeen.Referenties reports the same reference
    as an id it cannot resolve. That rule is left as it is on purpose: it says the id is unknown,
    this one says the stop was withdrawn and when, and the second is what an operator can act on.
    """
    for el, entry in _withdrawn(ctx, "expired"):
        report(el, _stop_message(el, entry, "dat is opgeheven"))


@rule("Algemeen.Haltestatus.B", "Halte is buiten gebruik in het CHB", TIMETABLE, WARNING,
      source=OPENOV)
def stop_is_out_of_use(ctx: FrameContext, report):
    """A delivery calls at a quay the register has marked out of use.

    Unlike an expired stop this one resolves: EPIAP publishes all 3 251 of them, so nothing in the
    delivery looks wrong until the status is read. A warning rather than an error, because the
    register does not say for how long: out of use covers a stop closed for roadworks as well as
    one abandoned years ago, and a delivery may legitimately carry it for a period in which it is
    back in service. What it cannot be is unnoticed -- every operator in the corpus has a few.
    """
    for el, entry in _withdrawn(ctx, "outofuse"):
        report(el, _stop_message(el, entry, "dat buiten gebruik is"))


def _planned_stop_points(ctx: FrameContext) -> dict[str, list]:
    """ScheduledStopPoint -> the QuayRefs assigning it a quay the register has not opened yet."""
    status = ctx.doc.stop_status
    if not status:
        return {}
    out: dict[str, list] = {}
    for psa in ctx.all("PassengerStopAssignment") + ctx.all("FlexibleStopAssignment"):
        quay, point = psa.find(N + "QuayRef"), psa.find(N + "ScheduledStopPointRef")
        if quay is None or point is None:
            continue
        entry = status.get(quay.get("ref"))
        if entry is None or entry.status != PLANNED or entry.effective is None:
            continue
        # As for a withdrawn stop: an opening date the register moved after the delivery was
        # published was not knowable when it was published.
        if (ctx.published is not None and entry.changed is not None
                and entry.changed > ctx.published):
            continue
        out.setdefault(point.get("ref"), []).append((quay, entry))
    return out


def _first_service_day(ctx: FrameContext, wanted: set[str]) -> dict[str, date]:
    """The first day a ServiceJourney of this frame calls at each of `wanted`.

    The journeys, not the delivery's ValidBetween: a delivery that spans the timetable change
    starts weeks before the stops that open with it, and its journeys calling there start on the
    change date. Over the corpus, ValidBetween reports 109 of these and 107 of them are wrong.
    DeadRunJourneyPatterns are left out, since a dead run carries nobody to the stop.
    """
    # The day-bit calendar lives with the timetable rules. Imported here rather than at module
    # level, where it would load timetable.py before general.py and reorder rule registration.
    from .timetable import _calendar

    by_pattern: dict[str, set[str]] = {}
    for jp in ctx.all("ServiceJourneyPattern"):
        calls = {r.get("ref") for r in jp.iterfind(
            f"{N}pointsInSequence/{N}StopPointInJourneyPattern/{N}ScheduledStopPointRef")
            if r.get("ref") in wanted}
        if calls:
            by_pattern[jp.get("id")] = calls
    if not by_pattern:
        return {}
    cal = _calendar(ctx)
    masks: dict[str, int] = {}
    for sj in ctx.all("ServiceJourney"):
        pattern = sj.find(N + "ServiceJourneyPatternRef")
        calls = by_pattern.get(pattern.get("ref")) if pattern is not None else None
        if not calls:
            continue
        mask = cal.effective(sj)
        if mask:
            for point in calls:
                masks[point] = masks.get(point, 0) | mask
    return {point: cal.first_day(mask) for point, mask in masks.items()}


@rule("Algemeen.Haltestatus.C", "Halte is nog niet in gebruik", TIMETABLE, source=OPENOV)
def stop_not_yet_in_use(ctx: FrameContext, report):
    """A delivery calls at a quay on days before the one the register opens it.

    The counterpart of .A and .B, and the one case where the status alone decides nothing: all 500
    planned quays carry the date they come into use, 213 of them still ahead, and nearly all of
    those open on the December timetable change. A delivery that spans that change legitimately
    carries them -- ARR's national export is valid from 27 November and points at 107 -- so what
    makes it a defect is not the reference but the day: the stop is served before it exists.

    That takes the days the journeys calling there actually run, which is why this rule walks
    QuayRef -> ScheduledStopPoint -> StopPointInJourneyPattern -> pattern -> ServiceJourney and
    unions the AvailabilityCondition day bits. The walk is skipped unless the delivery points at a
    planned quay at all, which almost none do.

    A stop no journey calls at, or whose journeys have no operating day, is left alone: there is no
    day to compare, and a delivery whose calendar says nothing is reported by the calendar rules.
    """
    planned = _planned_stop_points(ctx)
    if not planned:
        return
    served = _first_service_day(ctx, set(planned))
    for point, assignments in planned.items():
        first = served.get(point)
        if first is None:
            continue
        for quay, entry in assignments:
            if first < entry.effective:
                report(quay, f"QuayRef verwijst naar '{quay.get('ref')}', dat volgens het CHB pas "
                             f"vanaf {entry.effective.isoformat()} in gebruik is, terwijl deze "
                             f"levering er al op {first.isoformat()} haltert")


def _is_dova(value: str | None) -> bool:
    return bool(value) and value.startswith("NL:DOVA:")


@rule("Algemeen.Concessiegebonden-vervoer.A", "Concessiegebonden-vervoer", TIMETABLE)
def concession_authority(ctx: FrameContext, report):
    """A concession-bound Line must name its concessieverlener, by whichever element does it.

    The spec says the Line "moet een AuthorityRef hebben die verwijst naar een Authority uit de
    DOVA-lijsten" (§11.2), and its own example (§4.1) carries both that AuthorityRef and a
    ResponsibilityRoleAssignment whose ResponsibleOrganisationRef names the same authority with
    nameOfRefClass="Authority". That attribute makes it a reference to an Authority, so a delivery
    that names the authority only that way has said it -- WSF puts NL:DOVA:Authority:ZLD in its
    financing role and nowhere else. What this rule is really after is a concession-bound line
    whose concessieverlener cannot be found at all.
    """
    rsets = ctx.ids("ResponsibilitySet")

    def dova_authority_refs(element) -> list[str]:
        return [r.get("ref") for r in element.iterfind(
            f"{N}roles/{N}ResponsibilityRoleAssignment/{N}ResponsibleOrganisationRef")
            if _is_dova(r.get("ref")) and ":Authority:" in (r.get("ref") or "")]

    # Named anywhere in the delivery's responsibility sets, e.g. under the financing role.
    elsewhere = sorted({ref for rs in rsets.values() for ref in dova_authority_refs(rs)})

    for line in ctx.all("Line") + ctx.all("FlexibleLine"):
        rs_ref = line.get("responsibilitySetRef")
        if not rs_ref:
            continue  # OpenAccess
        concession = _is_dova(rs_ref)
        rs = rsets.get(rs_ref)
        if rs is not None:
            concession = concession or any(
                _is_dova(r.get("ref"))
                for r in rs.iterfind(f"{N}roles/{N}ResponsibilityRoleAssignment/*")
                if r.tag in (N + "ResponsibleAreaRef", N + "ResponsibleOrganisationRef"))
        if not concession:
            continue
        auth = line.find(N + "AuthorityRef")
        if auth is not None and _is_dova(auth.get("ref")):
            continue
        if rs is not None and dova_authority_refs(rs):
            continue
        if elsewhere:
            continue
        report(line, f"Line {line.get('id')} is concessiegebonden (responsibilitySetRef {rs_ref}) maar nergens "
                     f"in de levering staat een Authority uit de DOVA-lijsten: niet als AuthorityRef op de Line "
                     f"en niet als ResponsibleOrganisationRef in een ResponsibilitySet")


_HEX6 = re.compile(r"^[0-9A-Fa-f]{6}$")


@rule("Algemeen.Presentation", "RGB-kleur", ALL_PROFILES)
def presentation_colour(ctx: FrameContext, report):
    for pres in ctx.all("Presentation"):
        for tag in ("Colour", "TextColour"):
            c = pres.find(N + tag)
            if c is not None and not _HEX6.match((c.text or "").strip()):
                report(c, f"{tag} '{(c.text or '').strip()}' is geen RGB-kleur van 6 hexadecimale tekens")


def _crs_label(ctx: FrameContext) -> str:
    crs = ctx.geo.crs or "onbekend"
    return f"{crs}{' (WGS-84: lat lon)' if ctx.geo.geographic else ''}"


@rule("GML.pos.A", "Coördinaten", ALL_PROFILES)
def gml_pos(ctx: FrameContext, report):
    """Coordinates must be valid in the delivery's own coordinate system.

    Which systems are allowed depends on the declared profile version: RD (EPSG:28992) up to
    9.3.x, WGS-84 from 9.4.0 (see context.allowed_crs). The system itself is checked by
    CompositeFrame.FrameDefaults.E, so this rule only judges the values.
    """
    for pos in ctx.cf.iter(G_POS):
        point = parse_pos(pos)
        if point is None:
            report(pos, f"gml:pos '{(pos.text or '').strip()[:60]}' bevat geen twee coördinaten")
        elif not ctx.geo.valid(point):
            report(pos, f"gml:pos '{(pos.text or '').strip()[:60]}' ligt buiten het bereik van "
                        f"{_crs_label(ctx)}")


@rule("Algemeen.Coordinaten", "Coördinaat buiten Nederland", ALL_PROFILES, source=OPENOV)
def coordinates_lie_in_the_netherlands(ctx: FrameContext, report):
    """A gml:pos that is a valid coordinate but nowhere near the Netherlands.

    GML.pos.A asks only whether the pair is valid in the delivery's own coordinate system, and for
    WGS-84 that is the whole planet: a swapped lat/lon pair, a dropped digit and 0 0 all pass it.
    The specifications do not state where a Dutch delivery's coordinates must lie, so this is an
    OpenOV rule -- but an error, not a convention: a stop recorded in the Atlantic is wrong, and a
    passenger sent there is not being told where the bus stops. What keeps a legitimate stop
    across the border out of it is the margin on the box, not the severity (see NL_BOUNDS).
    """
    if not ctx.geo.geographic:
        return                      # RD: the area of use in Geo.valid is the Netherlands already
    lat0, lat1, lon0, lon1 = NL_BOUNDS
    for pos in ctx.cf.iter(G_POS):
        point = parse_pos(pos)
        if point is None or not ctx.geo.valid(point):
            continue                # not a coordinate, or not one of this system: GML.pos.A says so
        if ctx.geo.in_netherlands(point):
            continue
        where = (f"gml:pos {point[0]:g} {point[1]:g} ligt buiten Nederland "
                 f"(verwacht lat {lat0:g}–{lat1:g}, lon {lon0:g}–{lon1:g})")
        # GML orders a WGS-84 position lat lon; writing it lon lat is the mistake this catches
        # most often, and swapping the pair back says so without the reader having to guess.
        if ctx.geo.in_netherlands((point[1], point[0])):
            report(pos, f"{where}; omgedraaid is het {point[1]:g} {point[0]:g}, "
                        f"dus lat en lon staan verwisseld")
        else:
            report(pos, where)


@rule("GML.posList.A", "Paden", ALL_PROFILES)
def gml_poslist(ctx: FrameContext, report):
    for pl in ctx.cf.iter(G_POSLIST):
        raw = (pl.text or "").split()
        if len(raw) < 4 or len(raw) % 2:
            report(pl, f"gml:posList moet twee of meer coördinatenparen bevatten, gevonden "
                       f"{len(raw)} getal(len)")
            continue
        points = parse_poslist(pl)
        if not points:
            report(pl, f"gml:posList '{(pl.text or '').strip()[:60]}…' bevat geen geldige getallen")
            continue
        bad = next((p for p in points if not ctx.geo.valid(p)), None)
        if bad is not None:
            report(pl, f"gml:posList bevat een coördinaat buiten het bereik van {_crs_label(ctx)} "
                       f"({bad[0]:g} {bad[1]:g})")
