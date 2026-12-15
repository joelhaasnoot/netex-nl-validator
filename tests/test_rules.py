from __future__ import annotations

import gzip
import html
import io
import itertools
import os
import zipfile
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

from netex_nl_validator import reference
from netex_nl_validator.loader import delivery_key
from netex_nl_validator.rules import NETEX
from netex_nl_validator.validate import Options, validate_path

from .conftest import CENTRAL_IDS, FROM, TO, VALID_DRG, _d, run, variant

# hoofdstuk 9.1 applied to the fixture: NeTEx_<domein>_<partitie>_<pubdatum>_<ingangsdatum>,
# with the dates VALID_DRG actually carries (PublicationTimestamp 2026-01-01, validity FROM).
CONFORMING = f"NeTEx_TST_TST_20260101_{FROM:%Y%m%d}"


def named(tmp_path, stem: str, xml: str = VALID_DRG, suffix: str = ".xml.gz"):
    """Validate `xml` published under `stem`, the way NDOV would publish it."""
    path = tmp_path / f"{stem}{suffix}"
    path.write_bytes(gzip.compress(xml.encode()))
    (report,) = validate_path(str(path), Options(xsd=None))
    return report


def rules_hit(report) -> set[str]:
    """The profile and OpenOV rules a report fires, which is what "clean" means for a fixture.

    The NeTEx layer is left out: it reports what the NeTEx schema deprecates, and the fixture is
    a profile-conformant delivery that uses `FuelType` and `order` because the NL profile asks for
    them. `netex_hit` is for the tests that are about that layer.
    """
    return {k for k, r in report.results.items() if r.source != NETEX}


def netex_hit(report) -> set[str]:
    return {k for k, r in report.results.items() if r.source == NETEX}


def test_valid_document_passes_schema_and_business_rules():
    report = run(VALID_DRG, xsd="profile")
    assert report.profiles == ["DRG"]
    assert rules_hit(report) == set(), {k: r.samples for k, r in report.results.items()}


def test_valid_document_passes_the_constraints_schema():
    # 'constraints' additionally enforces the in-document key/keyref relations.
    report = run(VALID_DRG, xsd="profile", xsd_kind="constraints")
    # Every remaining complaint is a keyref to a centrally maintained object (BISON TypeOfFrame /
    # TypeOfService) that the spec allows to be left out of the delivery -- the reason the default
    # is the plain schema plus the Algemeen.Referenties rule.
    assert all("keyref" in k for k in rules_hit(report)), {k: r.count for k, r in report.results.items()}


@pytest.mark.parametrize(("old", "new", "rule"), [
    # Algemeen
    ('id="NL:TST:Line:1"', 'id="TST:Line:1"', "DRG.Algemeen.Elementidentificatie.A"),
    ('<RoutePoint id="NL:TST:RoutePoint:A" version="1">', '<RoutePoint id="NL:TST:RoutePoint:A" version="v1">',
     "DRG.Algemeen.Elementidentificatie.A"),
    ('ref="NL:TST:Operator:TST"', 'ref="NL:TST:Operator:Onbekend"', "DRG.Algemeen.Referenties"),
    ('nameOfRefClass="RoutePoint" version="1" ref="NL:TST:RoutePoint:A"',
     'nameOfRefClass="RoutePoint" version="1" ref="NL:TST:ScheduledStopPoint:A"', "DRG.Algemeen.Referenties"),
    ('<RoutePoint id="NL:TST:RoutePoint:B" version="1">', '<RoutePoint id="NL:TST:RoutePoint:A" version="1">',
     "DRG.Algemeen.Uniekheid"),
    ("<gml:pos>52.010000 5.000000</gml:pos></Location></RoutePoint>",
     "<gml:pos>155000 463000</gml:pos></Location></RoutePoint>", "DRG.GML.pos.A"),
    ('<Line id="NL:TST:Line:1" version="1">',
     '<Line id="NL:TST:Line:1" version="1" responsibilitySetRef="NL:DOVA:ResponsibilitySet:X">',
     "DRG.Algemeen.Concessiegebonden-vervoer.A"),
    # CompositeFrame
    # An older profile version is reported once, and makes the other frames inconsistent with it.
    ('ref="NL:BISON:TypeOfFrame:NL_TT_BASELINE" version="9.4.0"',
     'ref="NL:BISON:TypeOfFrame:NL_TT_BASELINE" version="9.3.0"', "DRG.Levering.Profielversie"),
    ('ref="NL:BISON:TypeOfFrame:NL_TT_RESOURCE" version="9.4.0"',
     'ref="NL:BISON:TypeOfFrame:NL_TT_RESOURCE" version="9.2.0"', "DRG.ResourceFrame.TypeOfFrameRef"),
    ('ref="NL:BISON:TypeOfFrame:NL_TT_SERVICE"', 'ref="NL:BISON:TypeOfFrame:NL_TT_INFRA"',
     "DRG.ServiceFrame.TypeOfFrameRef"),
    (f"<ToDate>{_d(TO)}</ToDate></ValidBetween>", f"<ToDate>{FROM.isoformat()}T12:00:00</ToDate></ValidBetween>",
     "DRG.CompositeFrame.ValidBetween.C"),
    ("<DefaultLocationSystem>EPSG:4326", "<DefaultLocationSystem>EPSG:28992", "DRG.CompositeFrame.FrameDefaults.E"),
    ('<DefaultCodespaceRef ref="NL:BISON:Codespace:TST"/>', '<DefaultCodespaceRef ref="TST"/>',
     "DRG.CompositeFrame.FrameDefaults.A"),
    ('<ServiceCalendarFrame id="NL:TST:ServiceCalendarFrame:1" version="1">',
     '<ServiceCalendarFrame id="NL:TST:ServiceCalendarFrame:1" version="1"><!-- -->', None),
    # ServiceFrame
    ("<Distance>1200</Distance>\n              <gml:LineString", "<Distance>200</Distance>\n              <gml:LineString",
     "DRG.ServiceFrame.RouteLink.A"),
    ("<gml:posList>52.000000 5.000000", "<gml:posList>52.100000 5.000000", "DRG.ServiceFrame.RouteLink.B"),
    ('<PrivateCode type="LinePlanningNumber">1</PrivateCode>', '<PrivateCode type="LinePlanningNumber"></PrivateCode>',
     "DRG.ServiceFrame.Line.C"),
    ("<TransportSubmode><BusSubmode>localBus", "<TransportSubmode><BusSubmode>cityTram",
     "DRG.ServiceFrame.Line.B"),
    (variant(16), "", "DRG.ServiceFrame.DestinationDisplayVariant.A"),
    (variant(16), variant(16, "Een veel te lange bestemming"), "DRG.ServiceFrame.DestinationDisplayVariant.B"),
    ("<MaxLength>NL:BISON:DisplayTextLength:24</MaxLength>", "<MaxLength>24</MaxLength>",
     "DRG.ServiceFrame.DestinationDisplayVariant.Extensions.A"),
    ('<PrivateCode type="UserStopCode">1001</PrivateCode>', "", "DRG.ServiceFrame.ScheduledStopPoint.A"),
    ('<QuayRef version="any" ref="NL:CHB:Quay:1002"/>', "", "DRG.ServiceFrame.PassengerStopAssignment.A"),
    ('<ScheduledStopPointRef version="1" ref="NL:TST:ScheduledStopPoint:B"/>\n              <QuayRef',
     '<ScheduledStopPointRef version="1" ref="NL:TST:ScheduledStopPoint:A"/>\n              <QuayRef',
     "DRG.ServiceFrame.PassengerStopAssignment.B"),
    ('<FromPointRef nameOfRefClass="ScheduledStopPoint" version="1"', '<FromPointRef version="1"',
     "DRG.ServiceFrame.TimingLink.A"),
    ("<IsWaitPoint>true</IsWaitPoint>", "", "DRG.ServiceFrame.StopPointInJourneyPattern.A"),
    ("<ForAlighting>false</ForAlighting>", "<ForAlighting>true</ForAlighting><ForBoarding>false</ForBoarding>",
     "DRG.ServiceFrame.StopPointInJourneyPattern.C"),
    ("<ForBoarding>false</ForBoarding>\n", "<ForBoarding>true</ForBoarding><ForAlighting>false</ForAlighting>\n",
     "DRG.ServiceFrame.StopPointInJourneyPattern.D"),
    ('<OnwardTimingLinkRef version="1" ref="NL:TST:TimingLink:AB"/>', "",
     "DRG.ServiceFrame.StopPointInJourneyPattern.E"),
    ("<RunTime>PT120S</RunTime>", "<RunTime>PT0S</RunTime>", "DRG.ServiceFrame.JourneyRunTime.B"),
    # TimetableFrame
    ("<ValidDayBits>1111100000</ValidDayBits>", "<ValidDayBits>11111</ValidDayBits>",
     "DRG.TimetableFrame.AvailabilityCondition.B"),
    ("<ValidDayBits>0000011111</ValidDayBits>", "<ValidDayBits>0000111111</ValidDayBits>",
     "DRG.TimetableFrame.ServiceJourney.E"),
    ('<PrivateCode type="JourneyNumber">1</PrivateCode>', "", "DRG.TimetableFrame.ServiceJourney.D"),
    ('<validityConditions><AvailabilityConditionRef version="1" ref="NL:TST:AvailabilityCondition:1"/>'
     '</validityConditions>', "", "DRG.TimetableFrame.ServiceJourney.B"),
])
def test_mutation_triggers_rule(old, new, rule):
    assert old in VALID_DRG, old
    report = run(VALID_DRG.replace(old, new, 1))
    if rule is None:
        assert rules_hit(report) == set()
    else:
        assert rule in rules_hit(report), rules_hit(report)


def test_overlapping_availability_on_one_journey():
    xml = VALID_DRG.replace(
        '<AvailabilityConditionRef version="1" ref="NL:TST:AvailabilityCondition:1"/>',
        '<AvailabilityConditionRef version="1" ref="NL:TST:AvailabilityCondition:1"/>'
        '<AvailabilityConditionRef version="1" ref="NL:TST:AvailabilityCondition:1b"/>', 1).replace(
        "</contentValidityConditions>",
        f"""<AvailabilityCondition id="NL:TST:AvailabilityCondition:1b" version="1">
              <FromDate>{_d(FROM)}</FromDate><ToDate>{_d(TO)}</ToDate><ValidDayBits>1000000000</ValidDayBits>
            </AvailabilityCondition></contentValidityConditions>""")
    assert "DRG.TimetableFrame.ServiceJourney.F" in rules_hit(run(xml))


def test_timing_links_of_pattern_and_run_times_must_match():
    xml = VALID_DRG.replace('<TimingLinkRef version="1" ref="NL:TST:TimingLink:AB"/>',
                            '<TimingLinkRef version="1" ref="NL:TST:TimingLink:XY"/>')
    assert "DRG.TimetableFrame.ServiceJourney.G" in rules_hit(run(xml))


def _rd(xml: str) -> str:
    """The same delivery expressed in Rijksdriehoek (EPSG:28992) metres."""
    return (xml.replace("EPSG:4326", "EPSG:28992")
            .replace("52.000000 5.000000", "155000 463000").replace("52.010000 5.000000", "155000 464100")
            .replace("52.005000 5.001000", "155050 463500"))


def test_rd_coordinates_are_valid_up_to_profile_9_3():
    # RD was the profile's coordinate system until 9.4.0 ("Gebruik van coordinaten gewijzigd naar
    # WGS-84"), so a 9.3 delivery in RD must pass both the CRS rule and the coordinate rules.
    hit = rules_hit(run(_rd(VALID_DRG).replace('version="9.4.0"', 'version="9.3.0"')))
    # Only the "this is a 9.3.0 delivery" note remains, as a warning.
    assert hit == {"DRG.Levering.Profielversie"}, hit
    assert rules_hit(run(VALID_DRG)) == set()  # a 9.4.0 delivery says nothing about its version


def test_rd_coordinates_are_rejected_from_profile_9_4():
    # Under 9.4 the coordinate system itself is the error; the values match what it declares,
    # so the per-coordinate rules stay quiet instead of repeating it thousands of times.
    hit = rules_hit(run(_rd(VALID_DRG)))
    assert "DRG.CompositeFrame.FrameDefaults.E" in hit
    assert "DRG.GML.pos.A" not in hit and "DRG.GML.posList.A" not in hit


def test_coordinates_must_match_the_declared_system():
    # Declares WGS-84 but carries RD values: that is a coordinate error, in any profile version.
    mixed = VALID_DRG.replace("52.000000 5.000000", "155000 463000")
    hit = rules_hit(run(mixed))
    assert "DRG.GML.pos.A" in hit and "DRG.GML.posList.A" in hit


def test_coordinates_outside_the_netherlands_are_an_error():
    """A swapped lat/lon pair is a valid WGS-84 coordinate -- off Somalia -- so GML.pos.A lets it
    through. Where a Dutch delivery's coordinates must lie is not in the specifications, so this
    is an OpenOV rule, but an error all the same: the stop is not where the delivery says it is.
    A stop genuinely across the border is kept out by the margin on the box, not by the severity."""
    rule = "DRG.Algemeen.Coordinaten"
    assert rule not in rules_hit(run(VALID_DRG))

    swapped = VALID_DRG.replace("<gml:pos>52.010000 5.000000</gml:pos>",
                                "<gml:pos>5.000000 52.010000</gml:pos>")
    assert swapped != VALID_DRG, "fixture gml:pos not found"
    report = run(swapped)
    assert rule in rules_hit(report)
    assert report.results[rule].severity == "error"
    assert "DRG.GML.pos.A" not in rules_hit(report)      # the pair itself is a valid coordinate
    # GML writes a WGS-84 position lat lon, so swapping the pair back names the mistake outright.
    assert "lat en lon staan verwisseld" in report.results[rule].samples[0].message

    # Liège is served from Maastricht, Leer from Groningen: just over the border stays quiet.
    for across in ("50.630000 5.570000", "53.230000 7.450000"):
        near = VALID_DRG.replace("<gml:pos>52.010000 5.000000</gml:pos>", f"<gml:pos>{across}</gml:pos>")
        assert rule not in rules_hit(run(near)), across

    # 0 0 is the other failure this catches: a coordinate that was never filled in.
    nowhere = VALID_DRG.replace("<gml:pos>52.010000 5.000000</gml:pos>", "<gml:pos>0 0</gml:pos>")
    out = run(nowhere)
    assert rule in rules_hit(out)
    # Swapping 0 0 changes nothing, so it is reported without that explanation.
    assert "verwisseld" not in out.results[rule].samples[0].message

    # RD values are bounded by the area of use in GML.pos.A instead, so the rule does not repeat it.
    rd = _rd(VALID_DRG).replace('version="9.4.0"', 'version="9.3.0"')
    assert rule not in rules_hit(run(rd))


def test_geometry_rules_measure_metres_in_projected_coordinates():
    rd = _rd(VALID_DRG).replace('version="9.4.0"', 'version="9.3.0"')
    assert "DRG.ServiceFrame.RouteLink.A" not in rules_hit(run(rd))
    short = rd.replace("<Distance>1200</Distance>\n              <gml:LineString",
                       "<Distance>900</Distance>\n              <gml:LineString")
    assert "DRG.ServiceFrame.RouteLink.A" in rules_hit(run(short))


def test_poslist_needs_pairs():
    odd = VALID_DRG.replace("<gml:posList>52.000000 5.000000 52.005000 5.001000 52.010000 5.000000</gml:posList>",
                            "<gml:posList>52.000000 5.000000 52.005000</gml:posList>")
    assert "DRG.GML.posList.A" in rules_hit(run(odd))


def test_references_resolve_against_central_lists():
    from netex_nl_validator import reference
    xml = VALID_DRG.replace('ref="NL:CHB:Quay:1002"', 'ref="NL:CHB:Quay:bestaat-niet"')
    reference.set_reference_ids(frozenset())        # this test is about what loading changes
    assert "DRG.Algemeen.Referenties" not in rules_hit(run(xml))  # CHB list not loaded: cannot judge
    central = {"NL:CHB:Quay:1001", "NL:BISON:TypeOfService:Standaard", "NL:BISON:Codespace:TST"} | {
        f"NL:BISON:TypeOfFrame:NL_TT_{k}" for k in ("BASELINE", "RESOURCE", "SERVICE", "TIMETABLE", "CALENDAR")}
    reference.set_reference_ids(frozenset(central))
    try:
        report = run(xml)
        assert report.results["DRG.Algemeen.Referenties"].count == 1
        assert "bestaat-niet" in report.results["DRG.Algemeen.Referenties"].samples[0].message
    finally:
        reference.set_reference_ids(frozenset())


def test_rule_filters():
    bad = VALID_DRG.replace('<PrivateCode type="UserStopCode">1001</PrivateCode>', "")
    assert rules_hit(run(bad, only={"DRG.ServiceFrame.Line"})) == set()
    # Removing the code leaves <privateCodes></privateCodes> behind, which LegeElementen reports.
    skip = {"DRG.ServiceFrame.ScheduledStopPoint", "DRG.Algemeen.LegeElementen"}
    assert rules_hit(run(bad, skip=skip)) == set()


def test_xsd_errors_are_aggregated():
    # One bucket per distinct schema complaint, with a count -- not one entry per element.
    report = run(VALID_DRG.replace("<Monitored>true</Monitored>", "<Monitored>soms</Monitored>"), xsd="netex")
    boolean = [r for r in report.results.values() if "boolean" in r.rule_id]
    assert len(boolean) == 1 and boolean[0].count == 1
    assert boolean[0].rule_id.startswith("NeTEx 2.0:")       # the layer is part of the bucket name


def test_an_older_delivery_is_checked_by_the_rules_not_by_an_older_schema():
    """There is one schema, and the version-dependent judgements live in the rules.

    BISON publishes the NL profile XSD as DEPRECATED and states the profile's restrictions as
    schematron rules, so a 9.3.0 delivery is validated against CEN NeTEx 2.0 like any other, and
    what differs by version -- RD coordinates, above all -- is decided by the rules.
    """
    rd93 = _rd(VALID_DRG).replace('version="9.4.0"', 'version="9.3.0"')
    report = run(rd93, xsd="netex")
    assert report.schemas == ["NeTEx 2.0"]
    assert not report.errors, {k: v.count for k, v in report.results.items() if v.severity == "error"}
    # RD is correct for 9.3.0, so the only thing to say is which profile version it is on.
    assert rules_hit(report) == {"DRG.Levering.Profielversie"}


def test_netex_layer_accepts_a_conforming_delivery():
    # The NL profile is a subset of NeTEx 2.0, so a delivery that satisfies the profile must also
    # satisfy the standard schema. (Against 1.1 it cannot: privateCodes and FuelType arrived in 2.0.)
    report = run(VALID_DRG, xsd="netex")
    assert report.schemas == ["NeTEx 2.0"]
    assert not report.errors, {k: v.samples[0].message for k, v in report.results.items()}


def test_netex_layer_still_catches_real_breakage():
    broken = VALID_DRG.replace("<ScheduledStopPointRef", "<NotAnElement/><ScheduledStopPointRef", 1)
    report = run(broken, xsd="netex")
    assert any(k.startswith("NeTEx 2.0") for k in report.results), sorted(report.results)


def test_reads_gzip_and_zip(tmp_path):
    # A name that follows hoofdstuk 9.1, so this stays a test about reading archives.
    gz = tmp_path / f"{CONFORMING}.xml.gz"
    gz.write_bytes(gzip.compress(VALID_DRG.encode()))
    zp = tmp_path / f"{CONFORMING}.zip"
    with zipfile.ZipFile(zp, "w") as zf:
        zf.writestr("a.xml", VALID_DRG)
        zf.writestr("b.xml", "<niet-well-formed>")
        zf.writestr("leesmij.txt", "genegeerd")
    (r_gz,) = validate_path(str(gz), Options(xsd=None))
    assert r_gz.fatal is None and not r_gz.errors and r_gz.size_bytes == len(VALID_DRG.encode())
    # A .zip is itself a departure from the profile, which asks for gzip per file; that is
    # Levering.Bestandsnaam's business, not this test's.
    r_a, r_b = validate_path(str(zp), Options(xsd=None, skip={"Levering.Bestandsnaam"}))
    assert r_a.member == "a.xml" and not r_a.errors
    assert r_b.member == "b.xml" and r_b.fatal


def test_vehicle_profile_detected():
    xml = VALID_DRG.replace("NL_TT_BASELINE", "NL_VEHICLES")
    assert run(xml).profiles == ["VEH"]


def test_flex_profile_rules():
    flex = VALID_DRG.replace("<ServiceCalendarFrame", """<SiteFrame id="NL:TST:SiteFrame:1" version="1">
          <TypeOfFrameRef ref="NL:BISON:TypeOfFrame:NL_TT_SITE" version="9.4.0"/></SiteFrame><ServiceCalendarFrame""")
    report = run(flex)
    assert report.profiles == ["FLEX"]
    # Two stops, first boarding-only, last alighting-only: valid flex pattern.
    assert not any(k.startswith("FLEX.ServiceFrame.StopPointInJourneyPattern") for k in report.results)
    three = flex.replace("</pointsInSequence>\n            </ServiceJourneyPattern>", """
                <StopPointInJourneyPattern id="NL:TST:StopPointInJourneyPattern:AB-3" version="1" order="3">
                  <ScheduledStopPointRef version="1" ref="NL:TST:ScheduledStopPoint:B"/>
                </StopPointInJourneyPattern></pointsInSequence>
            </ServiceJourneyPattern>""")
    hit = rules_hit(run(three))
    assert "FLEX.ServiceFrame.ServiceJourneyPattern.A" in hit
    assert "FLEX.ServiceFrame.StopPointInJourneyPattern.C" in hit


def test_global_id_uniqueness(tmp_path):
    from netex_nl_validator.globalids import GlobalIdIndex
    from netex_nl_validator.validate import Options, validate_path

    def write(name: str, notice3: str, mtime: int) -> Path:
        p = tmp_path / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(VALID_DRG.replace("</lines>", f"""</lines>
          <notices><Notice id="NL:TST:Notice:3" version="1"><Text>{notice3}</Text></Notice></notices>"""))
        os.utime(p, (mtime, mtime))
        return p

    # Two partitions of one operator, each with its own NL:TST:Notice:3, plus a newer publication
    # of the first partition in which the text changed.
    files = [write("a/NeTEx_TST_AAA_20260101.xml", "Rijdt niet op zondag", 1),
             write("a/NeTEx_TST_AAA_20260202.xml", "Rijdt niet op zondag en zaterdag", 2),
             write("a/NeTEx_TST_BBB_20260101.xml", "Reserveer vooraf", 1)]
    opts = Options(xsd="none", rules=False, collect_ids=True)
    with GlobalIdIndex(tmp_path / "idx") as index:
        for f in files:
            (report,) = validate_path(str(f), opts)
            key = "/".join(delivery_key(f)[1])
            index.add(report.name, key, "TST", f.stat().st_mtime, report.ids)
        conflicts = {c.element_id: c for c in index.conflicts()}
    # The two partitions disagree about Notice:3 -> reported once, naming both deliveries.
    assert "NL:TST:Notice:3" in conflicts, sorted(conflicts)
    assert conflicts["NL:TST:Notice:3"].objects == 2
    # Published by its own codespace, so it is id reuse rather than a copy of someone else's object.
    assert conflicts["NL:TST:Notice:3"].kind == "own"
    assert len(conflicts["NL:TST:Notice:3"].occurrences) == 2
    # Everything else is shared verbatim between the files, so nothing else conflicts; and the
    # changed text within partition AAA over time is versioning, not a clash.
    assert set(conflicts) == {"NL:TST:Notice:3"}


def test_same_object_with_partition_own_references(tmp_path):
    """One line delivered for two partitions: identical, but pointing at each partition's own
    OperationalContext. Not id reuse, so it is kept apart from the real clashes."""
    from netex_nl_validator.globalids import GlobalIdIndex
    from netex_nl_validator.validate import Options, validate_path

    link = ('<routeLinks><RouteLink id="NL:TST:RouteLink:1" version="1">'
            '<Distance>5561</Distance><OperationalContextRef ref="NL:TST:OperationalContext:{ctx}"/>'
            '</RouteLink></routeLinks>')

    def write(partition: str, ctx: str, distance: str = "5561") -> Path:
        p = tmp_path / f"a/NeTEx_TST_{partition}_20260101.xml"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(VALID_DRG.replace(
            "</lines>", "</lines>" + link.format(ctx=ctx).replace("5561", distance)))
        return p

    runs = itertools.count()

    def kinds(*written: Path) -> dict[str, str]:
        opts = Options(xsd="none", rules=False, collect_ids=True)
        with GlobalIdIndex(tmp_path / f"idx{next(runs)}") as index:
            for f in written:
                (report,) = validate_path(str(f), opts)
                index.add(report.name, "/".join(delivery_key(f)[1]), "TST", f.stat().st_mtime,
                          report.ids)
            return {c.element_id: c.kind for c in index.conflicts()}

    only_refs = kinds(write("AAA", "bus"), write("BBB", "bus-nightBus"))
    assert only_refs.get("NL:TST:RouteLink:1") == "refs", only_refs
    # A different distance is a different link, whatever it points at.
    other = kinds(write("AAA", "bus"), write("CCC", "bus-nightBus", distance="779"))
    assert other.get("NL:TST:RouteLink:1") == "own", other


def test_latest_per_delivery(tmp_path):
    from netex_nl_validator.loader import delivery_key, latest_per_delivery
    names = [
        "cxx/NeTEx_CXX_AML_20260918_2026-09-21_202600222_9.3.0.xml.gz",
        "cxx/NeTEx_CXX_AML_20260922_2026-09-25_202600225_9.3.0.xml.gz",
        "cxx/NeTEx_CXX_ANF_20260922_2026-09-23_202600119_9.3.0.xml.gz",
        "cxx/NeTEx_CXX_vehicles_20260920_2026028.xml.gz",
        "ebs/NeTEx_EBS_ZW_20260906T162600_20260920_20261212.xml.gz",
        "arr/NeTEx_ARR_NL_20260918_20260918_1407.xml.gz",
        "test/arr/NeTEx_ARR_NL_20251214_20251213_2205.xml.gz",
        "test/arr/NeTEx_ARR_NL_20260901_20260901_2200.xml.gz",
    ]
    files = []
    for i, n in enumerate(names):
        p = tmp_path / n
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"x")
        os.utime(p, (i, i))  # later in the list == more recent
        files.append(p)
    # The two AML deliveries share a key; vehicles, ANF and the two ARR directories do not.
    assert delivery_key(files[0]) == delivery_key(files[1])
    assert len({delivery_key(f) for f in files}) == 6
    latest = {f.name for f in latest_per_delivery(files)}
    assert "NeTEx_CXX_AML_20260922_2026-09-25_202600225_9.3.0.xml.gz" in latest
    assert "NeTEx_CXX_AML_20260918_2026-09-21_202600222_9.3.0.xml.gz" not in latest
    assert "NeTEx_ARR_NL_20260901_20260901_2200.xml.gz" in latest   # newest in test/arr
    assert "NeTEx_ARR_NL_20260918_20260918_1407.xml.gz" in latest   # arr/ is a separate delivery
    assert len(latest) == 6


def test_html_report_scores_and_links(tmp_path):
    from netex_nl_validator import htmlreport

    payload = {
        "elapsed_seconds": 12.0,
        "global_id_conflicts": {
            "total": 3, "by_codespace": {"EBS": 2},
            "conflicts": [
                {"id": "NL:EBS:Notice:3", "objects": 3, "kind": "own", "codespace": "EBS",
                 "owners": ["EBS"], "deliveries": ["ebs/ijv", "ebs/zw"], "documents": ["a", "b"]},
                {"id": "NL:DOVA:TariffZone:1011", "objects": 2, "kind": "copy", "codespace": "DOVA",
                 "owners": ["DOVA", "QBUZZ"], "deliveries": ["enum", "qbuzz/gd"],
                 "documents": ["c", "d"]}]},
        "documents": [
            {"file": "data/ebs/NeTEx_EBS_ZW_20261125T114800.xml.gz", "profiles": ["DRG"],
             "declared_versions": ["9.3.0"], "location_system": "EPSG:28992", "schemas": ["NeTEx 1.1"],
             "size_bytes": 2 * 1024 * 1024, "seconds": 1.0, "fatal": None, "errors": 20, "warnings": 3,
             "results": [{"rule": "DRG.ServiceFrame.Via.A", "severity": "error", "title": "t", "count": 20,
                          "samples": [{"line": 42, "id": "NL:EBS:X", "message": "Via Name 'via Y'"}]}]},
            {"file": "data/wsf/NeTEx_WSF_WSF_20260905.xml.gz", "profiles": ["DRG"],
             "declared_versions": ["9.3.0"], "location_system": "EPSG:28992", "schemas": ["NeTEx 1.1"],
             "size_bytes": 1024 * 1024, "seconds": 0.2, "fatal": None, "errors": 0, "warnings": 0,
             "results": []},
        ],
    }
    corpus = htmlreport.build([payload])
    scores = {o.code: o.score() for o in corpus.owners}
    assert scores["WSF"].value == 10.0                      # no errors, no clashes
    assert 0 < scores["EBS"].value < 10
    assert scores["EBS"].conflicts == 2 and scores["EBS"].identity_penalty > 0
    # A copy of another party's object is not counted against the copier.
    assert [c["id"] for c in corpus.own_conflicts] == ["NL:EBS:Notice:3"]
    assert [c["id"] for c in corpus.copy_conflicts] == ["NL:DOVA:TariffZone:1011"]
    assert "QBUZZ" not in {o.code for o in corpus.owners} or scores.get("QBUZZ") is None

    index = htmlreport.write_site(corpus, tmp_path / "site")
    page = index.read_text(encoding="utf-8")
    # The index links back to NDOV and through to one page per document.
    assert "https://data.ndovloket.nl/netex/ebs/NeTEx_EBS_ZW_20261125T114800.xml.gz" not in page
    assert "NL:EBS:Notice:3" in page and "NL:DOVA:TariffZone:1011" in page
    doc = next(d for d in corpus.documents if d.owner == "EBS")
    assert f'href="{doc.page}"' in page
    detail = (tmp_path / "site" / doc.page).read_text(encoding="utf-8")
    assert "https://data.ndovloket.nl/netex/ebs/NeTEx_EBS_ZW_20261125T114800.xml.gz" in detail
    assert "Via Name" in detail and "regel 42" in detail
    assert (tmp_path / "site" / "style.css").exists()


def test_a_finding_class_links_to_the_files_it_affects(tmp_path):
    """The aggregate per finding is a way into the documents, not a dead end."""
    from netex_nl_validator import htmlreport

    def delivery(path: str, count: int, line: int) -> dict:
        return {"file": path, "profiles": ["DRG"], "declared_versions": ["9.3.0"],
                "location_system": "EPSG:28992", "schemas": ["NeTEx 2.0"],
                "size_bytes": 1024 * 1024, "seconds": 0.5, "fatal": None,
                "results": [{"rule": "DRG.ServiceFrame.Via.A", "severity": "error", "count": count,
                             "samples": [{"line": line, "id": "NL:X:Y",
                                          "message": f"Via Name 'via {path[-5]}'"}]}]}

    payload = {"elapsed_seconds": 1.0, "documents": [
        delivery("data/ebs/NeTEx_EBS_ZW_20261125.xml.gz", 3, 42),
        delivery("data/wsf/NeTEx_WSF_WSF_20260905.xml.gz", 11, 7)]}
    corpus = htmlreport.build([payload])
    (finding,) = corpus.rules
    assert finding.files == 2 and finding.count == 14 and finding.owners == ["EBS", "WSF"]
    # Worst first, so the file to look at is the first row.
    assert [n for _, n in finding.worst] == [11, 3]

    index = htmlreport.write_site(corpus, tmp_path / "site")
    site = tmp_path / "site"
    # The documents count in the aggregate is the link to that finding's own page.
    assert f'href="{finding.page}"' in index.read_text(encoding="utf-8")
    page = (site / finding.page).read_text(encoding="utf-8")
    assert "2" in page and "14" in page
    for doc, _ in finding.documents:
        # Each file links to this very finding on its own page, where the samples are.
        assert f'href="../{doc.page}#{finding.anchor}"' in page
        detail = (site / doc.page).read_text(encoding="utf-8")
        assert f'id="{finding.anchor}"' in detail                  # the anchor exists
        assert f'href="../{finding.page}"' in detail               # and leads back
    assert "regel 7" in page and "Via Name" in page                # the first sample, per file


def test_a_finding_class_lists_every_example_it_kept(tmp_path):
    """A class's page is where you read all of its findings, not just one per file."""
    from netex_nl_validator import htmlreport

    def delivery(path: str, count: int, kept: int) -> dict:
        return {"file": path, "profiles": ["DRG"], "declared_versions": ["9.3.0"],
                "location_system": "EPSG:28992", "schemas": ["NeTEx 2.0"],
                "size_bytes": 1024 * 1024, "seconds": 0.5, "fatal": None,
                "results": [{"rule": "DRG.ServiceFrame.Via.A", "severity": "error", "count": count,
                             "samples": [{"line": 100 + i, "id": f"NL:X:Via:{i}",
                                          "message": f"Via Name 'via {i}'"} for i in range(kept)]}]}

    payload = {"elapsed_seconds": 1.0, "documents": [
        delivery("data/ebs/NeTEx_EBS_ZW_20261125.xml.gz", 2, 2),
        delivery("data/wsf/NeTEx_WSF_WSF_20260905.xml.gz", 4000, 50)]}
    corpus = htmlreport.build([payload])
    (finding,) = corpus.rules
    assert finding.count == 4002 and finding.kept == 52

    site = tmp_path / "site"
    htmlreport.write_site(corpus, site)
    page = (site / finding.page).read_text(encoding="utf-8")
    ebs = next(d for d in corpus.documents if d.owner == "EBS")
    wsf = next(d for d in corpus.documents if d.owner == "WSF")

    # Every kept example is on the page, with its line number and its element id.
    for i in range(50):
        assert html.escape(f"Via Name 'via {i}'") in page and f"NL:X:Via:{i}" in page
    assert page.count("NL:X:Via:0") == 2                       # one per document
    # Each document's examples are a group of their own, anchored and honest about the total.
    assert f'id="{ebs.anchor}"' in page and f'id="{wsf.anchor}"' in page
    num = htmlreport._num
    assert "alle 2 voorkomens" in page                       # EBS: the count fits in the examples
    assert f"de eerste 50 van {num(4000)} voorkomens" in page   # WSF: it does not
    assert num(4002) in page                                    # the class total stays complete

    # A document page prints the first few and links to the rest, anchored at its own group.
    detail = (site / wsf.page).read_text(encoding="utf-8")
    assert detail.count('<span class="msg">') == htmlreport.INLINE_SAMPLES
    assert f'href="../{finding.page}#{wsf.anchor}">alle 50 voorbeelden' in detail
    # Both of EBS's findings are already printed on its own page, so it links to no more.
    assert "voorbeelden</a>" not in (site / ebs.page).read_text(encoding="utf-8")


def test_nightly_pipeline_writes_a_site(tmp_path):
    from netex_nl_validator import pipeline

    data = tmp_path / "data" / "tst"
    data.mkdir(parents=True)
    (data / "NeTEx_TST_AAA_20260101.xml").write_text(VALID_DRG, encoding="utf-8")
    out = tmp_path / "reports"

    run_dir = pipeline.run(tmp_path / "data", out, jobs=1, netex_max_mb=10, fetch=False, quiet=True)

    # One pass leaves its payload, and the site built from it is what the report links point at.
    assert (run_dir / "findings.json").exists()
    index = (run_dir / "site" / "index.html").read_text(encoding="utf-8")
    assert "NeTEx-NL datakwaliteit" in index and "TST" in index
    pages = list((run_dir / "site" / "d").glob("*.html"))
    assert len(pages) == 1 and "netex-tst-aaa" in pages[0].name
    # latest/ points at this run, and old runs beyond --keep are removed.
    assert (out / "latest" / "site" / "index.html").exists()
    for old in ("2020-01-01", "2020-01-02"):
        (out / old).mkdir()
    pipeline._prune(out, keep=1)
    assert not (out / "2020-01-01").exists()


def test_worker_count_respects_a_container_memory_limit(tmp_path, monkeypatch):
    from netex_nl_validator import cli

    cgroup = tmp_path / "cgroup"
    cgroup.mkdir()
    (cgroup / "memory.max").write_text(str(16 * 2**30))     # 16 GiB limit
    (cgroup / "memory.current").write_text(str(2 * 2**30))  # 2 GiB already used
    real_open = open

    def fake_open(path, *a, **kw):
        name = str(path)
        if name == "/sys/fs/cgroup/memory.max":
            return real_open(cgroup / "memory.max", *a, **kw)
        if name == "/sys/fs/cgroup/memory.current":
            return real_open(cgroup / "memory.current", *a, **kw)
        if name == "/proc/meminfo":                          # a roomy host, as a container sees it
            return io.StringIO("MemTotal: 65000000 kB\nMemAvailable: 62000000 kB\n")
        return real_open(path, *a, **kw)

    monkeypatch.setattr("builtins.open", fake_open)
    monkeypatch.setattr(cli.os, "cpu_count", lambda: 8)
    # 14 GB free inside the container, not the host's 62 GB, at 4.5 GB per worker: 3, not 8.
    assert cli.cgroup_memory_gb() == pytest.approx(14.0, abs=0.1)
    assert cli.available_memory_gb() == pytest.approx(14.0, abs=0.1)
    assert cli.default_jobs() == int(14.0 // cli.GB_PER_WORKER) == 3

    (cgroup / "memory.max").write_text("max")                # unlimited: fall back to the host
    assert cli.cgroup_memory_gb() is None
    assert cli.default_jobs() == 8


def test_pages_declare_their_encoding(tmp_path):
    from netex_nl_validator import htmlreport
    payload = {"elapsed_seconds": 1.0, "global_id_conflicts": {}, "documents": [
        {"file": "data/wsf/NeTEx_WSF_WSF_20260905.xml.gz", "profiles": ["DRG"],
         "declared_versions": ["9.3.0"], "location_system": "EPSG:28992", "schemas": ["NeTEx 2.0"],
         "size_bytes": 1024, "seconds": 0.1, "fatal": None, "results": [
             {"rule": "DRG.ServiceFrame.Via.A", "severity": "error", "title": "Naam zonder 'via'",
              "count": 1, "samples": [{"line": 7, "id": None, "message": "één × −5 · ja"}]}]}]}
    index = htmlreport.write_site(htmlreport.build([payload]), tmp_path / "site")
    page = (tmp_path / "site" / htmlreport.build([payload]).documents[0].page)
    for f in (index, page):
        raw = f.read_bytes()
        head = raw[:512].lower()
        # A complete document: these pages are served as files, so a missing doctype would put
        # the browser in quirks mode.
        assert head.startswith(b"<!doctype html>"), raw[:40]
        assert b'<html lang="nl">' in head
        assert raw.rstrip().endswith(b"</html>")
        # The charset is declared in the first bytes and before the accented <title>, so a server
        # that sends bare text/html cannot mislead a browser into Latin-1.
        assert b'<meta charset="utf-8">' in head
        assert head.index(b'<meta charset="utf-8">') < head.index(b"<title>")
        assert "één × −5 · ja".encode() in raw or f is index
        # Every page says the tool is still being checked, so no page reads as a final verdict.
        assert "Deze tool wordt nog gevalideerd".encode() in raw


def test_test_material_and_stale_files_are_recognised(tmp_path):
    from netex_nl_validator.loader import is_test_material, parse_since, published_after

    def make(rel: str, age_days: int) -> Path:
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x")
        when = (datetime.now() - timedelta(days=age_days)).timestamp()
        os.utime(p, (when, when))
        return p

    current = make("cxx/NeTEx_CXX_AML_20261122.xml", 3)
    in_test_dir = make("test/arr/NeTEx_ARR_NL_20260901.xml", 3)
    test_named = make("qbuzz/TEST_NeTEx_QBUZZ_DeurHalte.xml", 3)
    stale = make("avv/AVV-NeTEx-from-AVVDINO_2018-04-09.zip", 1500)

    assert not is_test_material(current)
    assert is_test_material(in_test_dir) and is_test_material(test_named)

    cutoff = parse_since("365d")
    assert published_after(current, cutoff) and not published_after(stale, cutoff)
    # A date works as well as an age, and the comparison is on publication time, not download time.
    assert published_after(current, parse_since("2020-01-01"))
    assert not published_after(stale, parse_since(datetime.now().strftime("%Y-01-01")))


def test_rules_link_to_the_specification_of_the_declared_version():
    """Every rule resolves to documentation, and to the version the delivery declares."""
    from netex_nl_validator.rules import RULES
    from netex_nl_validator.specindex import lookup, version_for, versions

    assert versions() == ["9.3.0", "9.4.0"]
    # A delivery between documented versions reads against the newest one that is not newer.
    assert version_for("9.3.2") == "9.3.0"
    assert version_for("9.9.9") == "9.4.0"
    assert version_for(None) == "9.4.0"

    # The NeTEx layer deliberately resolves to nothing: those rules come from the NeTEx schema's
    # own documentation, not from a BISON paragraph, so there is nothing to link them to.
    every = sorted({f"{p}.{r.suffix}" for r in RULES for p in r.profiles if r.source != NETEX})
    for rule_id in every:
        for declared in ("9.3.0", "9.4.0"):
            link = lookup(rule_id, declared)
            assert link is not None, (rule_id, declared)
            assert link.version == declared, (rule_id, declared, link)
            assert link.url.startswith("https://bison.dova.nu/")
            assert (f"#page={link.page}" in link.url) == bool(link.page)

    # 9.4.0 prints the rule ids, so every rule lands on a section and page there.
    assert all(lookup(r, "9.4.0").page for r in every)
    exact = lookup("DRG.Algemeen.Elementidentificatie.A", "9.4.0")
    assert (exact.precision, exact.section, exact.page) == ("rule", "11.1", 49)
    # 9.3.0 states its rules as numbered prose, so it resolves to its own documents, never 9.4.0's.
    older = lookup("DRG.ServiceFrame.TimingLink.A", "9.3.0")
    assert older.precision == "document" and "v9.3.0" in older.url

    # A schema message is not a profile rule and gets no link.
    assert lookup("NeTEx 2.0: Element 'x': not expected", "9.4.0") is None


def test_report_separates_unchecked_ids_from_no_conflicts(tmp_path):
    """A run without the id check must not look like a run that found no clashes."""
    from netex_nl_validator import htmlreport

    doc = {"file": "data/tst/NeTEx_TST_A_20260101.xml", "profiles": ["DRG"],
           "declared_versions": ["9.4.0"], "location_system": "EPSG:4326", "schemas": [],
           "size_bytes": 1024, "seconds": 0.1, "fatal": None, "results": []}
    without = {"elapsed_seconds": 1.0, "documents": [doc]}
    with_ids = {**without, "global_id_conflicts": {"total": 0, "by_codespace": {}, "conflicts": []}}

    assert htmlreport.build([without]).track_ids is False
    assert htmlreport.build([with_ids]).track_ids is True

    page = htmlreport.render_index(htmlreport.build([without]))
    assert "id-botsingen" not in page and "id's voor meer dan één object" not in page
    # The score is explained by what it actually counts.
    assert "beide logaritmisch" in page and "alle drie logaritmisch" not in page

    page = htmlreport.render_index(htmlreport.build([with_ids]))
    assert "id-botsingen" in page and "alle drie logaritmisch" in page


def test_owner_card_is_clickable_as_a_whole():
    """The card is a click target, not just the operator code inside it."""
    from netex_nl_validator import htmlreport

    # A stretched link: the anchor stays real (keyboard, middle-click, copy link) and covers
    # the card, which is positioned for it.
    assert ".owner h3 a::after" in htmlreport.STYLE
    assert "position: relative" in htmlreport.STYLE.split(".owner {", 1)[1].split("}", 1)[0]


def test_schema_constraints_resolve_central_objects_against_reference_data(tmp_path):
    """With --xsd-kind constraints, a keyref to a centrally maintained object is not an error.

    The schema's key/keyref checks see one document, and the profile lets a delivery leave central
    objects out (§12.1), so a QuayRef into the CHB register fails the keyref while being correct.
    It counts as resolved when the central data knows it, and stays an error when it does not.
    """
    from netex_nl_validator import reference
    from netex_nl_validator.validate import Options, validate_path

    f = tmp_path / "NeTEx_TST_A_20260101.xml"
    f.write_text(VALID_DRG)
    opts = Options(xsd="netex", xsd_kind="constraints", rules=False)

    def quay_errors(known: set[str]) -> list[str]:
        reference.set_reference_ids(frozenset(known))
        try:
            (report,) = validate_path(str(f), opts)
        finally:
            reference.set_reference_ids(frozenset())
        return [r.rule_id for r in report.results.values() if "Quay" in r.rule_id]

    # Nothing loaded: the schema cannot find the quays and says so.
    assert quay_errors(set()), "expected the keyref to fail without reference data"
    # The CHB register knows them, so they resolve.
    assert quay_errors({"NL:CHB:Quay:1001", "NL:CHB:Quay:1002"}) == []
    # One of them is unknown, which is a real dangling reference and stays reported.
    assert quay_errors({"NL:CHB:Quay:1001"})


def test_validity_is_judged_as_of_publication(tmp_path):
    """A delivery that started in the past was still correct when it was published."""
    from datetime import UTC

    from netex_nl_validator.validate import Options, validate_path

    # Starts a week from now, as the fixture does; published two years ago, so by then its start
    # was in the future -- exactly the case that reading "today" got wrong.
    f = tmp_path / "NeTEx_TST_A_20240101.xml"
    f.write_text(VALID_DRG)
    long_ago = datetime.now(tz=UTC) - timedelta(days=730)
    os.utime(f, (long_ago.timestamp(), long_ago.timestamp()))

    (report,) = validate_path(str(f), Options(xsd="none", rules=True))
    assert report.published == long_ago.date().isoformat()
    assert not [r for r in report.results if "ValidBetween.A" in r], report.results

    # The report carries the delivery's own validity, for the timeline on the page.
    assert report.valid_from == (date.today() + timedelta(days=7)).isoformat()
    assert report.valid_to == (date.today() + timedelta(days=16)).isoformat()

    # Published after it took effect: that is what the rule is for.
    later = datetime.now(tz=UTC) + timedelta(days=30)
    os.utime(f, (later.timestamp(), later.timestamp()))
    (report,) = validate_path(str(f), Options(xsd="none", rules=True))
    assert [r for r in report.results if "ValidBetween.A" in r], report.results


def test_concession_authority_accepts_either_spelling():
    """The concessieverlener may be named as AuthorityRef or as ResponsibleOrganisationRef.

    nameOfRefClass="Authority" makes the latter a reference to an Authority, so a delivery that
    names it only there has still named it -- as four of the corpus's publishers do.
    """
    rs = ('<responsibilitySets><ResponsibilitySet id="NL:TST:ResponsibilitySet:Concessie" version="1">'
          '<roles><ResponsibilityRoleAssignment id="NL:TST:ResponsibilityRoleAssignment:C" version="1">'
          '<ResponsibleAreaRef nameOfRefClass="TransportAdministrativeZone" version="any"'
          ' ref="NL:DOVA:TransportAdministrativeZone:X"/>'
          '</ResponsibilityRoleAssignment></roles></ResponsibilitySet>{extra}</responsibilitySets>')
    financier = ('<ResponsibilitySet id="NL:TST:ResponsibilitySet:Financier" version="1"><roles>'
                 '<ResponsibilityRoleAssignment id="NL:TST:ResponsibilityRoleAssignment:F" version="1">'
                 '<TypeOfResponsibilityRoleRef version="any" ref="NL:BISON:TypeOfResponsibilityRole:financing"/>'
                 '<ResponsibleOrganisationRef nameOfRefClass="Authority" version="any"'
                 ' ref="NL:DOVA:Authority:ZLD"/>'
                 '</ResponsibilityRoleAssignment></roles></ResponsibilitySet>')
    base = VALID_DRG.replace('<Line id="NL:TST:Line:1" version="1"',
                             '<Line id="NL:TST:Line:1" version="1" '
                             'responsibilitySetRef="NL:TST:ResponsibilitySet:Concessie"')
    assert base != VALID_DRG, "fixture Line not found"
    base = base.replace("<lines>", rs + "<lines>", 1)

    rule = "DRG.Algemeen.Concessiegebonden-vervoer.A"
    # Concession-bound and the authority named nowhere: that is the finding.
    assert rule in rules_hit(run(base.format(extra="")))
    # Named in the financing role instead of on the Line: accepted.
    assert rule not in rules_hit(run(base.format(extra=financier)))


def test_facility_values_from_the_specs_own_sample_are_a_warning():
    """Rules A-D exclude 'none' and 'unknown'; the sample printed under them uses both.

    §14.7.5 restricts each facility list and then shows <SanitaryFacilityList>none</…> and
    <VehicleAccessFacilityList>unknown</…>. A delivery that followed the sample is not making the
    mistake the rule describes, so it is reported apart, as a warning. A value the profile neither
    allows nor demonstrates -- 'purchase', say -- is still an error.
    """
    sample = VALID_DRG.replace("<VehicleAccessFacilityList>manualRamp</VehicleAccessFacilityList>",
                               "<VehicleAccessFacilityList>unknown</VehicleAccessFacilityList>")
    hit = rules_hit(run(sample))
    assert "DRG.ResourceFrame.ServiceFacilitySet.Voorbeeldwaarde" in hit
    assert "DRG.ResourceFrame.ServiceFacilitySet.D" not in hit
    assert run(sample).results["DRG.ResourceFrame.ServiceFacilitySet.Voorbeeldwaarde"].severity == "warning"

    other = VALID_DRG.replace("<PassengerCommsFacilityList>freeWifi</PassengerCommsFacilityList>",
                              "<PassengerCommsFacilityList>freeWifi purchase</PassengerCommsFacilityList>")
    hit = rules_hit(run(other))
    assert "DRG.ResourceFrame.ServiceFacilitySet.A" in hit
    assert "DRG.ResourceFrame.ServiceFacilitySet.Voorbeeldwaarde" not in hit


def test_empty_elements_are_reported():
    """<Presentation/> carries nothing, and a parser cannot tell it from <Presentation></Presentation>."""
    rule = "DRG.Algemeen.LegeElementen"
    for spelling in ("<Presentation/>", "<Presentation></Presentation>"):
        xml = VALID_DRG.replace("<Name>A - B</Name>", "<Name>A - B</Name>" + spelling, 1)
        assert xml != VALID_DRG, "fixture Line name not found"
        assert rule in rules_hit(run(xml)), spelling

    # A reference carries its value in an attribute, so it is not empty; a bare one is.
    assert rule not in rules_hit(run(VALID_DRG))
    bare = VALID_DRG.replace('<QuayRef version="any" ref="NL:CHB:Quay:1001"/>', "<QuayRef/>", 1)
    assert bare != VALID_DRG
    assert rule in rules_hit(run(bare))


def test_openov_rules_are_labelled_as_such():
    """A finding says who stands behind the rule: the profile, or this validator."""
    from netex_nl_validator import htmlreport
    from netex_nl_validator.rules import OPENOV, RULES

    ours = {r.suffix for r in RULES if r.source == OPENOV}
    assert "Algemeen.LegeElementen" in ours and "Algemeen.Referenties" in ours
    # A numbered rule from the specification is not ours.
    assert "Algemeen.Elementidentificatie.A" not in ours

    report = run(VALID_DRG.replace("<Name>A - B</Name>", "<Name>A - B</Name><Presentation/>", 1))
    result = report.results["DRG.Algemeen.LegeElementen"]
    assert result.source == "openov"
    assert result.to_dict()["source"] == "openov"

    assert htmlreport._layer("DRG.Algemeen.LegeElementen", "openov") == "OpenOV-regel"
    assert htmlreport._layer("DRG.ServiceFrame.Line.C", "profiel") == "profielregel"
    assert htmlreport._layer("NeTEx 2.0: Element 'x'") == "NeTEx 2.0"


def test_oversized_documents_still_get_every_rule(tmp_path):
    """--xsd-max-mb bounds the schema, never the document.

    Schema validation is what gets slow on a broken delivery, because libxml2 backtracks through
    its content models on every error. The rules are linear, so a document over the bound is still
    checked by all of them; it simply carries no schema verdict, which the report shows as
    "niet tegen CEN gecontroleerd (te groot)".
    """
    from netex_nl_validator.validate import Options, validate_path

    f = tmp_path / "NeTEx_TST_A_20260101.xml"
    f.write_text(VALID_DRG.replace("<Name>A - B</Name>", "<Name>A - B</Name><Presentation/>", 1))

    # The fixture is a few KB, so anything smaller than that is "oversized" for this test.
    (bounded,) = validate_path(str(f), Options(xsd="netex", xsd_max_mb=0.000001))
    assert bounded.schemas == []                                  # no schema verdict
    assert "DRG.Algemeen.LegeElementen" in bounded.results        # every rule still ran
    assert not any(k.startswith("NeTEx ") for k in bounded.results)

    (unbounded,) = validate_path(str(f), Options(xsd="netex"))
    assert unbounded.schemas == ["NeTEx 2.0"]
    assert "DRG.Algemeen.LegeElementen" in unbounded.results


def test_prune_removes_only_what_is_no_longer_published(tmp_path):
    """The mirror only ever adds, so withdrawn deliveries need removing deliberately."""
    from netex_nl_validator import fetch

    for rel in ("arr/NeTEx_ARR_A.xml.gz", "ebs/NeTEx_EBS_B.xml.gz", "ebs/NeTEx_EBS_withdrawn.xml.gz"):
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"x")
    (tmp_path / "notes.txt").write_text("not a delivery")      # must survive

    published = ["arr/NeTEx_ARR_A.xml.gz", "ebs/NeTEx_EBS_B.xml.gz"]
    assert [p.name for p in fetch.stale(tmp_path, published)] == ["NeTEx_EBS_withdrawn.xml.gz"]

    # A dry run reports and removes nothing.
    assert fetch.prune(tmp_path, published, dry_run=True, quiet=True)
    assert (tmp_path / "ebs/NeTEx_EBS_withdrawn.xml.gz").exists()

    assert fetch.prune(tmp_path, published, dry_run=False, quiet=True)
    assert not (tmp_path / "ebs/NeTEx_EBS_withdrawn.xml.gz").exists()
    assert (tmp_path / "arr/NeTEx_ARR_A.xml.gz").exists()
    assert (tmp_path / "notes.txt").exists()                   # only NeTEx documents are pruned
    assert fetch.stale(tmp_path, published) == []


def test_an_impossible_date_in_the_filename_is_an_error(tmp_path):
    """NDOV published NeTEx_WPD_WPD_20261130_20261131.xml.gz: there is no 31 November."""
    report = named(tmp_path, "NeTEx_TST_TST_20260101_20261131")
    hit = report.results["DRG.Levering.Bestandsnaam"]
    assert hit.severity == "error"
    assert "ingangsdatum '20261131' is geen bestaande datum" in hit.samples[0].message
    # The date never parses, so there is nothing to compare it with: one finding, not two.
    assert "DRG.Levering.Bestandsdatums" not in report.results


def test_a_filename_following_the_profile_is_quiet(tmp_path):
    report = named(tmp_path, CONFORMING)
    assert not [k for k in report.results if k.startswith("DRG.Levering.Bestand")], report.results


def test_a_filename_date_that_contradicts_the_document_is_an_error(tmp_path):
    report = named(tmp_path, f"NeTEx_TST_TST_20260102_{FROM:%Y%m%d}")
    hit = report.results["DRG.Levering.Bestandsdatums"]
    assert hit.severity == "error"
    assert "pubdatum 2026-01-02 wijkt af van PublicationTimestamp 2026-01-01" in hit.samples[0].message


def test_swapped_filename_dates_are_reported_as_a_swap(tmp_path):
    """MLN and OVCN publish <ingangsdatum>_<pubdatum>; saying so beats two separate differences."""
    report = named(tmp_path, f"NeTEx_TST_TST_{FROM:%Y%m%d}_20260101")
    hit = report.results["DRG.Levering.Bestandsdatums"]
    assert hit.count == 1
    assert "pubdatum en ingangsdatum staan verwisseld" in hit.samples[0].message


def test_an_ingangsdatum_must_be_yyyymmdd(tmp_path):
    report = named(tmp_path, f"NeTEx_TST_TST_20260101_{FROM.isoformat()}")
    assert "volgt niet het patroon yyyyMMdd" in \
        report.results["DRG.Levering.Bestandsnaam"].samples[0].message


def test_a_vehicles_export_needs_no_ingangsdatum(tmp_path):
    """9.3.0 and 9.4.0 lay the vehicles export out differently, and neither names a validity."""
    veh = VALID_DRG.replace("NL_TT_BASELINE", "NL_VEHICLES")
    for stem in ("NeTEx_TST_TST_vehicles_20260101",        # 9.3.0
                 "NeTEx_TST_vehicles_20260101_26001"):     # 9.4.0
        report = named(tmp_path, stem, veh)
        assert report.profiles == ["VEH"]
        assert not [k for k in report.results if k.startswith("VEH.Levering.Bestand")], \
            (stem, report.results)


def test_central_exports_are_left_out_of_the_filename_rules(tmp_path):
    """BISON/DOVA exports are the REF profile and follow a convention of their own."""
    report = named(tmp_path, "NeTEx_DOVA_epiap_2026-11-24",
                   VALID_DRG.replace("NL_TT_BASELINE", "NL_IETS_ANDERS"))
    assert report.profiles == ["REF"]
    assert not [k for k in report.results if "Bestand" in k], report.results


def test_a_delivery_published_on_its_start_date_is_not_a_swap(tmp_path):
    """ARR publishes NeTEx_ARR_NL_20260918_20260918: both dates equal, nothing swapped."""
    same = VALID_DRG.replace("2026-01-01T00:00:00Z", f"{FROM.isoformat()}T00:00:00Z")
    report = named(tmp_path, f"NeTEx_TST_TST_{FROM:%Y%m%d}_{FROM:%Y%m%d}", same)
    assert "DRG.Levering.Bestandsdatums" not in report.results, report.results


# --- Algemeen.Haltestatus: a delivery that points at a stop the CHB has withdrawn -------------

CHB_EXPORT = """<?xml version='1.0' encoding='UTF-8'?>
<ns1:export xmlns:ns1="http://bison.connekt.nl/tmi8/chb/msg">
 <ns1:stopplaces>
  <ns1:stopplace placecode="NL:P:lwrsgv">
   <ns1:ID>NL:CHB:StopPlace:lwrsgv</ns1:ID>
   <ns1:stopplacecode>NL:S:lwrsgv</ns1:stopplacecode>
   <ns1:stopplacestatusdata>
    <ns1:stopplacestatus>expired</ns1:stopplacestatus>
    <ns1:mutationdate>2024-09-16T15:08:58Z</ns1:mutationdate>
   </ns1:stopplacestatusdata>
   <ns1:quays>
    <ns1:quay>
     <ns1:ID>NL:CHB:Quay:1001</ns1:ID>
     <ns1:quaystatusdata>
      <ns1:quaystatus>available</ns1:quaystatus>
      <ns1:mutationdate>2024-01-01T00:00:00Z</ns1:mutationdate>
     </ns1:quaystatusdata>
    </ns1:quay>
    <ns1:quay>
     <ns1:ID>NL:CHB:Quay:1002</ns1:ID>
     <ns1:quaystatusdata>
      <ns1:quaystatus>outofuse</ns1:quaystatus>
      <ns1:mutationdate>2025-03-04T10:00:00Z</ns1:mutationdate>
     </ns1:quaystatusdata>
    </ns1:quay>
    <ns1:quay>
     <ns1:ID>NL:CHB:Quay:1003</ns1:ID>
     <ns1:quaystatusdata>
      <ns1:validfrom>2026-12-12T23:00:00Z</ns1:validfrom>
      <ns1:quaystatus>plan</ns1:quaystatus>
      <ns1:mutationdate>2026-02-18T12:45:42Z</ns1:mutationdate>
     </ns1:quaystatusdata>
    </ns1:quay>
    <ns1:quay>
     <ns1:ID>NL:CHB:Quay:1005</ns1:ID>
     <ns1:quaystatusdata>
      <ns1:validfrom>2027-04-11T22:00:00Z</ns1:validfrom>
      <ns1:quaystatus>outofuse</ns1:quaystatus>
      <ns1:mutationdate>2026-11-17T00:00:00Z</ns1:mutationdate>
     </ns1:quaystatusdata>
    </ns1:quay>
    <ns1:quay>
     <ns1:ID>NL:CHB:Quay:1004</ns1:ID>
     <ns1:quaystatusdata>
      <ns1:quaystatus>expired</ns1:quaystatus>
     </ns1:quaystatusdata>
    </ns1:quay>
   </ns1:quays>
  </ns1:stopplace>
 </ns1:stopplaces>
</ns1:export>
"""


def _withdrawn(**by_id):
    """A stop status map as reference.load_stop_status would return it."""
    from netex_nl_validator.reference import StopStatus
    return {i: StopStatus(status, *dates) for i, (status, *dates) in by_id.items()}


def test_withdrawn_stops_are_reported_per_status():
    """An expired stop is an error, an out-of-use one a warning, and both name the status."""
    from netex_nl_validator import reference

    reference.set_stop_status({})
    assert not {r for r in rules_hit(run(VALID_DRG)) if "Haltestatus" in r}, \
        "without the register there is nothing to compare against"

    reference.set_stop_status(_withdrawn(**{
        "NL:CHB:Quay:1001": ("expired", date(2025, 1, 2)),
        "NL:CHB:Quay:1002": ("outofuse", None),
    }))
    report = run(VALID_DRG)
    expired = report.results["DRG.Algemeen.Haltestatus.A"]
    out_of_use = report.results["DRG.Algemeen.Haltestatus.B"]
    assert (expired.severity, out_of_use.severity) == ("error", "warning")
    assert (expired.source, out_of_use.source) == ("openov", "openov")
    assert expired.count == 1 and out_of_use.count == 1
    assert "NL:CHB:Quay:1001" in expired.samples[0].message
    assert "opgeheven" in expired.samples[0].message
    assert "bijgewerkt 2025-01-02" in expired.samples[0].message
    # No mutation date in the register: the finding stands, it just cannot say when.
    assert "buiten gebruik" in out_of_use.samples[0].message
    assert "bijgewerkt" not in out_of_use.samples[0].message


def test_a_stop_withdrawn_after_publication_is_not_held_against_the_delivery():
    """The register says what a status is now; a delivery is judged as of when NDOV published it."""
    from netex_nl_validator import reference

    reference.set_stop_status(_withdrawn(**{"NL:CHB:Quay:1001": ("expired", date(2026, 6, 1))}))
    after = run(VALID_DRG, published=date(2026, 5, 1))
    assert "DRG.Algemeen.Haltestatus.A" not in rules_hit(after)
    before = run(VALID_DRG, published=date(2026, 7, 1))
    assert "DRG.Algemeen.Haltestatus.A" in rules_hit(before)


def test_a_stop_that_goes_out_of_use_after_the_delivery_is_in_service_throughout_it():
    """A status is held against a delivery only over the period the delivery is for.

    Three quays in the register go out of use in December 2026 and April 2027 and are in service
    until then, so what the register says of them today is not true of a timetable that ends first.
    """
    from netex_nl_validator import reference

    # VALID_DRG runs FROM .. TO; the quay goes out of use the day after it ends.
    reference.set_stop_status(_withdrawn(**{
        "NL:CHB:Quay:1001": ("outofuse", None, TO + timedelta(days=1)),
    }))
    assert "DRG.Algemeen.Haltestatus.B" not in rules_hit(run(VALID_DRG))

    # The day before it ends: the delivery calls there while it is out of use.
    reference.set_stop_status(_withdrawn(**{
        "NL:CHB:Quay:1001": ("outofuse", None, TO - timedelta(days=1)),
    }))
    assert "DRG.Algemeen.Haltestatus.B" in rules_hit(run(VALID_DRG))


def test_stop_statuses_come_from_the_tmi8_export(tmp_path):
    """EPIAP carries no status, so the register is read in its own format -- and only it."""
    from netex_nl_validator import reference

    haltes = tmp_path / "haltes"
    haltes.mkdir()
    (haltes / "ExportCHB_2026-11-29.xml.gz").write_bytes(gzip.compress(CHB_EXPORT.encode()))
    # A NeTEx document in the same folder is not the register and must not be parsed for statuses.
    (haltes / "NeTEx_DOVA_epiap_2026-11-24.xml.gz").write_bytes(gzip.compress(VALID_DRG.encode()))

    status = reference.load_stop_status([haltes], quiet=True)
    assert {i: s.status for i, s in status.items()} == {
        "NL:CHB:Quay:1002": "outofuse",
        # 'plan' is kept for Haltestatus.C, which needs the day it comes into use; 'available' and
        # 'adapted' are a stop in service and are left out.
        "NL:CHB:Quay:1003": "plan",
        "NL:CHB:Quay:1004": "expired",
        "NL:CHB:Quay:1005": "outofuse",
        "NL:CHB:StopPlace:lwrsgv": "expired",
        # A delivery may spell a stop place the way EPIAP does, behind the same prefix.
        "NL:CHB:StopPlace:NL:S:lwrsgv": "expired",
    }
    assert status["NL:CHB:Quay:1003"].effective == date(2026, 12, 13)
    assert status["NL:CHB:Quay:1002"].changed == date(2025, 3, 4)
    assert status["NL:CHB:Quay:1004"].changed is None
    # When the status takes effect, which for Quay:1005 is still ahead. The register writes that
    # as an instant in UTC -- 2027-04-11T22:00:00Z is local midnight on the 12th -- so reading the
    # date part alone would be a day early.
    assert status["NL:CHB:Quay:1005"].effective == date(2027, 4, 12)
    assert status["NL:CHB:Quay:1002"].effective is None

    # Only the newest export of the register counts; an older copy beside it is not merged in.
    old = haltes / "ExportCHB_2024-01-01.xml.gz"
    old.write_bytes(gzip.compress(CHB_EXPORT.replace("outofuse", "expired").encode()))
    os.utime(old, (0, 0))
    assert reference.load_stop_status([haltes], quiet=True)["NL:CHB:Quay:1002"].status == "outofuse"


def test_a_planned_quay_is_a_finding_only_once_service_calls_there_too_early():
    """VALID_DRG serves both its stops from the first day of the window."""
    from netex_nl_validator import reference

    rule = "DRG.Algemeen.Haltestatus.C"
    reference.set_stop_status(_withdrawn(**{"NL:CHB:Quay:1001": ("plan", None, FROM)}))
    assert rule not in rules_hit(run(VALID_DRG)), "served on the day it opens is in service"

    reference.set_stop_status(_withdrawn(**{"NL:CHB:Quay:1001": ("plan", None, FROM + timedelta(days=1))}))
    report = run(VALID_DRG)
    assert report.results[rule].count == 1
    assert report.results[rule].severity == "error"
    message = report.results[rule].samples[0].message
    assert f"vanaf {(FROM + timedelta(days=1)).isoformat()} in gebruik" in message
    assert f"al op {FROM.isoformat()} haltert" in message

    # Without the day the quay opens there is nothing to compare it with.
    reference.set_stop_status(_withdrawn(**{"NL:CHB:Quay:1001": ("plan", None, None)}))
    assert rule not in rules_hit(run(VALID_DRG))


def test_a_planned_quay_is_judged_by_its_journeys_not_by_the_delivery_window():
    """The distinction the rule exists for, and the one ValidBetween gets wrong 107 times.

    A delivery that spans the timetable change starts weeks before the stops that open with it.
    Here every journey is moved into the second half of the window, so the delivery still starts
    on FROM while the stop is first served five days later.
    """
    from netex_nl_validator import reference

    rule = "DRG.Algemeen.Haltestatus.C"
    later = VALID_DRG.replace('ref="NL:TST:AvailabilityCondition:1"',
                              'ref="NL:TST:AvailabilityCondition:2"')
    assert later != VALID_DRG

    # Opens three days into the window: before the journeys run, after the delivery starts.
    reference.set_stop_status(_withdrawn(**{"NL:CHB:Quay:1001": ("plan", None, FROM + timedelta(days=3))}))
    assert rule not in rules_hit(run(later)), "ValidBetween would report this; the journeys do not"
    # Opens a day after service there begins, which is a day of service at a stop that is not open.
    reference.set_stop_status(_withdrawn(**{"NL:CHB:Quay:1001": ("plan", None, FROM + timedelta(days=6))}))
    assert rule in rules_hit(run(later))


def test_a_planned_quay_opened_after_publication_is_not_held_against_the_delivery():
    """An opening date the register moved after publication was not knowable then."""
    from netex_nl_validator import reference

    rule = "DRG.Algemeen.Haltestatus.C"
    opens = FROM + timedelta(days=1)
    reference.set_stop_status(_withdrawn(**{"NL:CHB:Quay:1001": ("plan", FROM, opens)}))
    assert rule not in rules_hit(run(VALID_DRG, published=FROM - timedelta(days=1)))
    assert rule in rules_hit(run(VALID_DRG, published=FROM))


def test_register_dates_are_read_in_amsterdam_time():
    """The CHB writes a date as local midnight in UTC, which the date part alone reads a day early.

    True of 9 891 of the register's validfrom values and of exactly the ones that decide a
    finding, since a status taking effect on a timetable-change date is written this way.
    """
    from netex_nl_validator.reference import chb_date

    assert chb_date("2026-12-12T23:00:00Z") == date(2026, 12, 13)   # winter, UTC+1
    assert chb_date("2027-04-11T22:00:00Z") == date(2027, 4, 12)    # summer, UTC+2
    # A real time of day converts the same way, and a plain date is already local.
    assert chb_date("2026-08-17T11:37:27Z") == date(2026, 8, 17)
    assert chb_date("2026-11-29") == date(2026, 11, 29)
    assert chb_date(None) is None and chb_date("geen datum") is None


def test_the_stop_register_is_found_beside_the_data(tmp_path):
    """--fetch-reference mirrors it to ../data-reference/haltes; that is where the default looks."""
    from netex_nl_validator import reference

    data = tmp_path / "data"
    (data / "arr").mkdir(parents=True)
    assert reference.default_stop_register_paths([data]) == []
    haltes = tmp_path / reference.REFERENCE_DIR / "haltes"
    haltes.mkdir(parents=True)
    assert reference.default_stop_register_paths([data]) == [haltes]
    # A file on the command line says nothing about where the mirror is; only a folder does.
    assert reference.default_stop_register_paths([data / "arr" / "NeTEx_ARR_NL_20260101.xml.gz"]) == []


def test_netex_deprecated_elements_are_reported_where_the_schema_deprecates_them():
    """The NeTEx schema deprecates FuelType under a vehicle type, and the fixture uses it."""
    report = run(VALID_DRG)
    result = report.results["DRG.Netex.Verouderd.FuelType"]
    assert (result.count, result.severity, result.source) == (1, "warning", "netex")
    # The message names where this occurrence stands, and quotes the schema's own note.
    (sample,) = result.samples
    assert sample.element_id == "NL:TST:VehicleType:BUS"
    assert "FuelType onder VehicleType" in sample.message
    assert "DEPRECATED" in sample.message and "FuelTypes" in sample.message


def test_netex_deprecation_follows_the_place_the_schema_deprecates_it():
    """PrivateCode is deprecated as a child of an object, not inside the privateCodes container.

    That container is the form the NL profile uses, and the fixture is full of them: a rule that
    went by element name alone would fire on every delivery and mean nothing.
    """
    inside = '<privateCodes><PrivateCode type="JourneyNumber">1</PrivateCode></privateCodes>'
    assert inside in VALID_DRG
    assert "DRG.Netex.Verouderd.PrivateCode" not in netex_hit(run(VALID_DRG))

    # The same element one level up, where the schema does deprecate it.
    loose = VALID_DRG.replace(inside, '<PrivateCode type="JourneyNumber">1</PrivateCode>')
    result = run(loose).results["DRG.Netex.Verouderd.PrivateCode"]
    assert result.count == VALID_DRG.count(inside)
    assert "PrivateCode onder ServiceJourney" in result.samples[0].message


def test_netex_deprecated_values_are_reported():
    """DaysOfWeek may say Weekdays and the file stays valid; the schema says not to."""
    assert "DRG.Netex.Verouderd.Waarde.DaysOfWeek" not in netex_hit(run(VALID_DRG))
    xml = VALID_DRG.replace("<DaysOfWeek>Monday Tuesday</DaysOfWeek>",
                            "<DaysOfWeek>Weekdays Sunday</DaysOfWeek>", 1)
    assert xml != VALID_DRG
    result = run(xml).results["DRG.Netex.Verouderd.Waarde.DaysOfWeek"]
    # One finding for the element, however many of its tokens are deprecated; Sunday is not.
    assert result.count == 1
    assert "Weekdays" in result.samples[0].message and "Sunday" not in result.samples[0].message


def test_netex_deprecated_order_attribute_is_reported():
    """Every `order` attribute in the schema is marked -v2.0: document order says the same thing."""
    result = run(VALID_DRG).results["DRG.Netex.Verouderd.order"]
    assert result.count == VALID_DRG.count('order="')
    assert "attribuut order op" in result.samples[0].message


def test_netex_deprecations_are_warnings_outside_the_score_and_labelled_as_netex():
    """Using a deprecated element breaks nothing, and the NL profile still prescribes some."""
    from netex_nl_validator import htmlreport
    from netex_nl_validator.rules import NETEX as NETEX_SOURCE
    from netex_nl_validator.rules import RULES

    ours = [r for r in RULES if r.source == NETEX_SOURCE]
    assert ours, "no NeTEx deprecation rules registered"
    assert all(r.severity == "warning" for r in ours)
    assert all(r.suffix.startswith("Netex.Verouderd.") for r in ours)

    report = run(VALID_DRG)
    assert report.errors == 0 and report.warnings > 0
    assert htmlreport._layer("DRG.Netex.Verouderd.FuelType", "netex") == "NeTEx-regel"


def test_netex_deprecation_data_belongs_to_the_bundled_schema():
    """The list is generated from the schema the validator validates against, not from any other.

    Bundling a newer NeTEx schema without re-running `tools/netex_deprecated.py` would leave these
    rules quoting notes from the old one, so the version is checked rather than assumed. The list
    itself is not re-derived here: parsing 430 XSDs takes half a minute, the same reason
    `specindex.json` is a committed artefact too.
    """
    from netex_nl_validator import xsd
    from netex_nl_validator.rules import deprecated

    assert deprecated._DATA["netex_version"] == xsd.DEFAULT_NETEX
    assert deprecated.DATA_PATH.exists()
    # Spot-checks of the three shapes the generator produces, against the NeTEx 2.0 notes.
    assert deprecated.PARENTS["FuelType"] >= {"VehicleType"}
    assert deprecated.PARENTS["PathLink"] is None          # deprecated wherever it stands
    assert "Weekdays" in deprecated.VALUES["DaysOfWeek"]
    assert deprecated.ORDER_NOTE


def _vehicle_schedule(*blocks: tuple[str, list[str]]) -> str:
    """VALID_DRG with a VehicleScheduleFrame holding `blocks`, each (code, [journey idents])."""
    body = "".join(f"""
            <Block id="NL:TST:Block:{code}" version="1">
              <privateCodes><PrivateCode type="BlockCode">{code}</PrivateCode></privateCodes>
              <Name>Omloop {code}</Name>
              <VehicleTypeRef version="1" ref="NL:TST:VehicleType:BUS"/>
              <journeys>{"".join(f'<ServiceJourneyRef version="1" ref="NL:TST:ServiceJourney:{j}"/>'
                                 for j in journeys)}</journeys>
            </Block>""" for code, journeys in blocks)
    frame = f"""
        <VehicleScheduleFrame id="NL:TST:VehicleScheduleFrame:1" version="1">
          <TypeOfFrameRef ref="NL:BISON:TypeOfFrame:NL_TT_VEHICLE" version="9.4.0"/>
          <blocks>{body}
          </blocks>
        </VehicleScheduleFrame>
      </frames>"""
    return VALID_DRG.replace("</frames>", frame)


def test_a_journey_in_two_blocks_is_a_warning():
    """Block.C is a warning until the rule is narrowed to one Block per operating day.

    A journey that runs on many days may be in a different Block on each, which is why the
    ServiceJourney no longer carries a BlockRef. The rule as written cannot tell those days apart.
    """
    # The vehicle frame type is BISON's, like the other frame types; the fixture uses none.
    reference.set_reference_data(CENTRAL_IDS | {"NL:BISON:TypeOfFrame:NL_TT_VEHICLE"})
    rule = "DRG.VehicleScheduleFrame.Block.C"
    clean = run(_vehicle_schedule(("1", ["1"]), ("2", ["2"])))
    assert rules_hit(clean) == set(), {k: r.samples for k, r in clean.results.items()}

    shared = run(_vehicle_schedule(("1", ["1", "2"]), ("2", ["2"])))
    assert rules_hit(shared) == {rule}
    assert shared.results[rule].severity == "warning"
    assert shared.errors == 0
