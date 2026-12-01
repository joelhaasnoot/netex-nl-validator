"""CompositeFrame rules (hoofdstuk 13 DRG / FLEX, and the VEH equivalents).

The `Levering.*` rules here are about the delivery as a whole rather than about one frame:
the profile version it declares, and the name NDOV publishes it under (hoofdstuk 9.1).
"""

from __future__ import annotations

import re
from datetime import date

from ..context import (DRG, FLEX, N, VEH, FrameContext, frame_kind, normalise_crs, parse_date, text,
                       type_of_frame)
from ..loader import parse_delivery_name
from ..model import WARNING
from . import OPENOV, TIMETABLE, rule

PROFILE_VERSION = "9.4.0"   # the profile version this validator's rules are written against
_NUMERIC = re.compile(r"^\d+$")
TOF_PREFIX = "NL:BISON:TypeOfFrame:"


def _check_type_of_frame(ctx: FrameContext, el, expected: str, report) -> None:
    """Check the frame type, and that its profile version matches the rest of the delivery.

    The version is *not* required to be 9.4.0: a delivery may legitimately be built on an older
    profile version, which Levering.Profielversie reports once. What must hold is that all frames
    of one delivery declare the same version.
    """
    tof = el.find(N + "TypeOfFrameRef")
    if tof is None:
        report(el, f"{el.tag[len(N):]} {el.get('id')} mist TypeOfFrameRef (verwacht {TOF_PREFIX}{expected})")
        return
    if tof.get("ref") != TOF_PREFIX + expected:
        report(tof, f"TypeOfFrameRef/@ref is '{tof.get('ref')}', verwacht '{TOF_PREFIX}{expected}'")
    version = tof.get("version")
    if version != ctx.declared_version:
        report(tof, f"TypeOfFrameRef/@version is '{version}', terwijl de levering profielversie "
                    f"'{ctx.declared_version}' declareert")


@rule("Levering.Profielversie", "Profielversie van de levering", {DRG, FLEX, VEH}, WARNING,
      source=OPENOV)
def profile_version(ctx: FrameContext, report):
    """Say once which profile version the delivery declares, when it is not the one validated against.

    Not a defect: the rules are written against 9.4.0, and a delivery on an older profile version
    is validated against its own where the two differ -- coordinates above all. BISON publishes no
    date from which 9.4.0 is required, so this is information, and a warning stays out of the score.
    """
    declared = ctx.declared_version
    if declared is None:
        report(ctx.cf, f"De levering declareert geen profielversie in TypeOfFrameRef "
                       f"(gevalideerd als {PROFILE_VERSION})")
    elif ctx.profile_version is None:
        report(ctx.cf, f"Profielversie '{declared}' is geen versienummer")
    elif declared != PROFILE_VERSION:
        crs = " of ".join(ctx.allowed_crs)
        report(ctx.cf, f"Levering is gebaseerd op profielversie {declared}; deze validatie is "
                       f"tegen {PROFILE_VERSION}. Versie-afhankelijke regels volgen {declared} "
                       f"(coördinaten: {crs}).")


@rule("Levering.Bestandsnaam", "Bestandsnaam volgt het profiel", {DRG, FLEX, VEH})
def delivery_filename(ctx: FrameContext, report):
    """Hoofdstuk 9.1: a delivery is published under a documented name.

        NeTEx_<domein>_<partitie>_<pubdatum>_<ingangsdatum>_<eigen info>.xml.gz

    The section says what the pattern is for: a receiving party can classify a file "zonder de
    inhoud te verwerken". That is exactly what fails when a date in the name is not a date. NDOV
    published NeTEx_WPD_WPD_20261130_20261131.xml.gz and NeTEx_WSF_WSF_20261130_20261131.xml.gz
    on 30 November 2026; there is no 31 November, and the same impossible date is stamped through
    both documents as the version of every object in them.

    Central exports are left out of this rule, with the REF profile. 9.3.0 gives them a name
    carrying no date at all, 9.4.0 asks for two and lists partition values that the newer exports
    (epiap) have already outgrown, so there is no settled pattern to hold them to.
    """
    if not ctx.filename:
        return
    parsed = parse_delivery_name(ctx.filename, vehicles=ctx.profile == VEH)
    for problem in parsed.problems:
        report(ctx.cf, f"Bestandsnaam '{ctx.filename}': {problem}")


@rule("Levering.Bestandsdatums", "Bestandsnaam en inhoud noemen dezelfde datums", {DRG, FLEX, VEH})
def delivery_filename_dates(ctx: FrameContext, report):
    """Hoofdstuk 9.1: "De gegevens in de bestandsnaam, dienen uiteraard gelijk te zijn aan de
    waardes die in het bestand zijn gespecificeerd."

    So <pubdatum> is the date of PublicationTimestamp, and <ingangsdatum> the start of the
    delivery's validity. A name that disagrees with the document sends a reader to the wrong
    file, and the two are swapped often enough to be worth naming as such rather than reporting
    as two unrelated differences.

    A vehicles export has no <ingangsdatum> to check: see parse_delivery_name.
    """
    if not ctx.filename:
        return
    parsed = parse_delivery_name(ctx.filename, vehicles=ctx.profile == VEH)
    named_pub, named_from = parsed.published_date, parsed.valid_from_date
    stamped = parse_date(text(ctx.doc.root, N + "PublicationTimestamp"))
    name = f"Bestandsnaam '{ctx.filename}'"
    pub_differs = named_pub is not None and stamped is not None and named_pub != stamped
    from_differs = (named_from is not None and ctx.valid_from is not None
                    and named_from != ctx.valid_from)
    # A swap is both of them wrong and each holding the other's value -- not merely each being
    # equal to the other, which is what a delivery published on the day it starts looks like.
    if pub_differs and from_differs and named_pub == ctx.valid_from and named_from == stamped:
        report(ctx.cf, f"{name}: pubdatum en ingangsdatum staan verwisseld -- "
                       f"PublicationTimestamp is {stamped}, ValidBetween/FromDate is {ctx.valid_from}")
        return
    if pub_differs:
        report(ctx.cf, f"{name}: pubdatum {named_pub} wijkt af van PublicationTimestamp {stamped}")
    if from_differs:
        report(ctx.cf, f"{name}: ingangsdatum {named_from} wijkt af van "
                       f"ValidBetween/FromDate {ctx.valid_from}")


@rule("CompositeFrame.Frameversie", "Frames hebben een genummerde versie", {DRG, FLEX, VEH})
def frame_version(ctx: FrameContext, report):
    """Frames are the one place a numeric version is required.

    The object-versioning rules in the profile description (hoofdstuk 8, "Bepaling van
    geldigheden", unchanged between 9.3.0 and 9.4.0) put it this way:

        Elk VersionFrame krijgt een versie waarde ongelijk aan "any",
            De waarde is een getal (reeks cijfers).
            De versienummers die worden gebruikt voor een bepaald VersionFrame nemen toe met
            elke volgende uitgave van het frame.

    The bullet just above it says the opposite for ordinary objects: a number is "een logische
    keuze ... maar dit is niet verplicht", and version="any" means the version of the frame
    around them -- which is why Algemeen.Elementidentificatie accepts it there.
    """
    for frame in [ctx.cf, *ctx.cf.iterfind(f"{N}frames/*")]:
        if not isinstance(frame.tag, str) or not frame.tag.endswith("Frame"):
            continue
        version = frame.get("version")
        if version is None:
            report(frame, f"{frame.tag[len(N):]} {frame.get('id')} heeft geen version")
        elif not _NUMERIC.match(version):
            report(frame, f"{frame.tag[len(N):]} {frame.get('id')} heeft version '{version}', "
                          f"maar een frame moet een genummerde versie hebben")


@rule("CompositeFrame.TypeOfFrameRef", "TypeOfFrameRef NL_TT_BASELINE")
def composite_type_of_frame(ctx: FrameContext, report):
    _check_type_of_frame(ctx, ctx.cf, "NL_TT_BASELINE", report)


@rule("CompositeFrame.TypeOfFrameRef", "TypeOfFrameRef NL_VEHICLES", {VEH})
def composite_type_of_frame_veh(ctx: FrameContext, report):
    _check_type_of_frame(ctx, ctx.cf, "NL_VEHICLES", report)


def _frame_type_rule(frame_tag: str, expected: str, profiles):
    @rule(f"{frame_tag}.TypeOfFrameRef", f"TypeOfFrameRef {expected}", profiles)
    def check(ctx: FrameContext, report):
        for fr in ctx.frames(frame_tag):
            _check_type_of_frame(ctx, fr, expected, report)
    return check


_frame_type_rule("ResourceFrame", "NL_TT_RESOURCE", TIMETABLE)
_frame_type_rule("ResourceFrame", "NL_VEH_RESOURCE", {VEH})
_frame_type_rule("InfrastructureFrame", "NL_TT_INFRA", TIMETABLE)
_frame_type_rule("ServiceFrame", "NL_TT_SERVICE", TIMETABLE)
_frame_type_rule("TimetableFrame", "NL_TT_TIMETABLE", TIMETABLE)
_frame_type_rule("ServiceCalendarFrame", "NL_TT_CALENDAR", {DRG})
_frame_type_rule("VehicleScheduleFrame", "NL_TT_VEHICLE", {DRG})
_frame_type_rule("SiteFrame", "NL_TT_SITE", {FLEX})


def _validity_rules(prefix: str, profiles, holder):
    @rule(f"{prefix}.ValidBetween.A", "Leveringgeldigheid valt in de toekomst", profiles, WARNING)
    def valid_future(ctx: FrameContext, report):
        """Judged as of the publication date, not today.

        A delivery published in October that takes effect in November was correct when it was
        published, and does not become wrong by sitting in the mirror. Only when the publication
        date is unknown does this fall back to today.
        """
        as_of = ctx.published or date.today()
        for vb in holder(ctx):
            d = parse_date(text(vb, N + "FromDate"))
            if d is not None and d <= as_of:
                when = "bij publicatie" if ctx.published else "vandaag"
                report(vb, f"FromDate {text(vb, N + 'FromDate')} ligt niet in de toekomst "
                           f"({when}, {as_of.isoformat()})")

    @rule(f"{prefix}.ValidBetween.B", "Leveringgeldigheid minimaal één dag", profiles)
    def valid_order(ctx: FrameContext, report):
        for vb in holder(ctx):
            f, t = text(vb, N + "FromDate"), text(vb, N + "ToDate")
            if f is None or t is None:
                report(vb, "FromDate en ToDate zijn verplicht in ValidBetween")
                continue
            df, dt = parse_date(f), parse_date(t)
            if df is None or dt is None:
                report(vb, f"Ongeldige datum in ValidBetween: FromDate={f!r} ToDate={t!r}")
            elif dt < df:
                report(vb, f"ToDate {t} ligt vóór FromDate {f}")

    @rule(f"{prefix}.ValidBetween.C", "Tijdgedeelte is gelijk aan 'T00:00:00'", profiles)
    def valid_midnight(ctx: FrameContext, report):
        for vb in holder(ctx):
            for tag in ("FromDate", "ToDate"):
                v = text(vb, N + tag)
                if v and not re.match(r"^\d{4}-\d{2}-\d{2}T00:00:00(\.0+)?$", v):
                    report(vb, f"{tag} '{v}' moet als tijd-gedeelte T00:00:00 hebben (zonder tijdzone)")


_validity_rules("CompositeFrame", TIMETABLE,
                lambda ctx: [vb for vb in [ctx.cf.find(N + "ValidBetween")] if vb is not None])
# In the vehicle export the validity sits on the vehicles in the ResourceFrame.
_validity_rules("ResourceFrame", {VEH}, lambda ctx: [
    vb for v in ctx.all("Vehicle") for vb in v.iterfind(N + "ValidBetween")])


def _frame_defaults_rules(profiles):
    def fd(ctx):
        return ctx.cf.find(N + "FrameDefaults")

    # The vehicle export's FrameDefaults table (TMI9 Voertuigen §7.3) only has the codespace, data
    # source and system of units; there the other defaults are checked only when present.
    veh_optional = set("CDEG")

    def simple(letter, title, path, expected=None):
        @rule(f"CompositeFrame.FrameDefaults.{letter}", title, profiles)
        def check(ctx: FrameContext, report):
            d = fd(ctx)
            if d is None:
                report(ctx.cf, "FrameDefaults ontbreekt")
                return
            el = d.find(path)
            if el is None or (el.get("ref") is None and not (el.text or "").strip()):
                if not (ctx.profile == VEH and letter in veh_optional):
                    report(d, f"{path.replace(N, '')} is verplicht")
            elif expected is not None and text(el) != expected:
                report(el, f"{path.replace(N, '')} is '{text(el)}', moet '{expected}' zijn")
        return check

    @rule("CompositeFrame.FrameDefaults.A", "DefaultCodespaceRef", profiles)
    def codespace(ctx: FrameContext, report):
        d = fd(ctx)
        el = d.find(N + "DefaultCodespaceRef") if d is not None else None
        if el is None or not el.get("ref"):
            report(d if d is not None else ctx.cf, "DefaultCodespaceRef is verplicht")
        elif not re.match(r"^(NL:)?BISON:Codespace:.+$", el.get("ref")):
            # The missing-NL: variant is an id-convention matter, reported by
            # Algemeen.Elementidentificatie.A; what this rule checks is that a predefined
            # (BISON) codespace is referenced at all.
            report(el, f"DefaultCodespaceRef '{el.get('ref')}' verwijst niet naar een voorgedefinieerde "
                       f"Codespace (NL:BISON:Codespace:…)")

    simple("B", "DefaultDataSourceRef", N + "DefaultDataSourceRef")

    @rule("CompositeFrame.FrameDefaults.C", "DefaultResponsibilitySetRef", profiles)
    def responsibility(ctx: FrameContext, report):
        d = fd(ctx)
        el = d.find(N + "DefaultResponsibilitySetRef") if d is not None else None
        if el is None or not el.get("ref"):
            if ctx.profile != VEH:
                report(d if d is not None else ctx.cf, "DefaultResponsibilitySetRef is verplicht")
            return
        rs_id = el.get("ref")
        rs = ctx.ids("ResponsibilitySet").get(rs_id)
        if rs is None:
            report(el, f"DefaultResponsibilitySetRef verwijst naar onbekende ResponsibilitySet '{rs_id}'")
            return
        zones = [z.get("id") for z in ctx.all("TransportAdministrativeZone")]
        if len(zones) != 1:
            report(rs, f"Het baseline-CompositeFrame moet precies één TransportAdministrativeZone bevatten "
                       f"(gevonden: {len(zones)})")
        area_refs = [r.get("ref") for r in rs.iterfind(
            f"{N}roles/{N}ResponsibilityRoleAssignment/{N}ResponsibleAreaRef")]
        if not any(a in zones for a in area_refs):
            report(rs, f"ResponsibilitySet '{rs_id}' verwijst niet naar de TransportAdministrativeZone van de "
                       f"partitie ({', '.join(zones) or 'geen'})")
        users = [x for x in ctx.with_responsibility_set if x.get("responsibilitySetRef") == rs_id]
        if users:
            report(users[0], f"De partitie-ResponsibilitySet '{rs_id}' wordt ook elders gebruikt "
                             f"({len(users)}×, bv. {users[0].get('id')})")

    simple("D", "Timezone", f"{N}DefaultLocale/{N}TimeZone", "Europe/Amsterdam")

    @rule("CompositeFrame.FrameDefaults.E", "DefaultLocationSystem", profiles)
    def location_system(ctx: FrameContext, report):
        """RD (EPSG:28992) up to profile 9.3.x, WGS-84 (EPSG:4326) from 9.4.0 on."""
        d = fd(ctx)
        el = d.find(N + "DefaultLocationSystem") if d is not None else None
        if el is None or not (el.text or "").strip():
            if ctx.profile != VEH:   # the vehicle export has no DefaultLocationSystem
                report(d if d is not None else ctx.cf, "DefaultLocationSystem is verplicht")
            return
        crs = normalise_crs(text(el))
        if crs not in ctx.allowed_crs:
            allowed = " of ".join(ctx.allowed_crs)
            report(el, f"DefaultLocationSystem is '{text(el)}', moet {allowed} zijn voor profielversie "
                       f"{ctx.declared_version or 'onbekend'}")

    simple("F", "DefaultSystemOfUnits", N + "DefaultSystemOfUnits", "SiMetres")
    simple("G", "DefaultCurrency", N + "DefaultCurrency", "EUR")


_frame_defaults_rules({DRG, FLEX, VEH})


_FRAME_CARDINALITY = {
    DRG: [("ResourceFrame", "NL_TT_RESOURCE", 1, 1), ("InfrastructureFrame", "NL_TT_INFRA", 0, 1),
          ("ServiceFrame", "NL_TT_SERVICE", 1, 1), ("TimetableFrame", "NL_TT_TIMETABLE", 1, None),
          ("ServiceCalendarFrame", "NL_TT_CALENDAR", 1, 1), ("VehicleScheduleFrame", "NL_TT_VEHICLE", 0, 1)],
    FLEX: [("ResourceFrame", "NL_TT_RESOURCE", 1, 1), ("InfrastructureFrame", "NL_TT_INFRA", 0, 1),
           ("SiteFrame", "NL_TT_SITE", 1, 1), ("ServiceFrame", "NL_TT_SERVICE", 1, 1),
           ("TimetableFrame", "NL_TT_TIMETABLE", 1, None)],
}


@rule("CompositeFrame.frames", "Correcte Frames")
def frames(ctx: FrameContext, report):
    for tag, kind, lo, hi in _FRAME_CARDINALITY[ctx.profile]:
        n = sum(1 for f in ctx.frames(tag) if frame_kind(type_of_frame(f)) == kind)
        if n < lo or (hi is not None and n > hi):
            want = f"{lo}" if lo == hi else (f"{lo} of meer" if hi is None else f"{lo} of {hi}")
            report(ctx.cf, f"Verwacht {want} {tag} van type {TOF_PREFIX}{kind}, gevonden: {n}")
