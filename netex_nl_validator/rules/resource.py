"""ResourceFrame and InfrastructureFrame rules."""

from __future__ import annotations

from ..context import DRG, FLEX, N, VEH, FrameContext, private_codes, text
from ..model import WARNING
from . import OPENOV, TIMETABLE, rule

ANY_RESOURCE = {DRG, FLEX, VEH}

VEHICLE_SUBMODES = {
    "unknown": None, "all": None,
    "bus": {"localBus", "regionalBus", "expressBus", "nightBus", "mobilityBus", "shuttleBus", "highFrequencyBus",
            "schoolBus", "schoolAndPublicServiceBus", "railReplacementBus", "demandAndResponseBus",
            "unknown", "undefined"},
    "metro": {"metro", "urbanRailway", "unknown", "undefined"},
    "tram": {"cityTram", "localTram", "regionalTram", "trainTram", "unknown", "undefined"},
    "rail": {"local", "highSpeedRail", "suburbanRailway", "regionalRail", "longDistance", "international",
             "specialTrain", "unknown", "undefined"},
    "water": {"localCarFerry", "localPassengerFerry", "riverBus", "unknown", "undefined"},
}
SUBMODE_TAGS = ("BusSubmode", "MetroSubmode", "TramSubmode", "RailSubmode", "WaterSubmode", "TelecabinSubmode",
                "CoachSubmode", "AirSubmode", "FunicularSubmode", "TaxiSubmode", "SelfDriveSubmode")


def _submode(el):
    """The (tag, value) of TransportSubmode/*Submode, or None."""
    sm = el.find(N + "TransportSubmode")
    if sm is None:
        sm = el.find(N + "TransportSubMode")
    if sm is None:
        return None
    for child in sm:
        return child.tag[len(N):], (child.text or "").strip()
    return "TransportSubmode", (sm.text or "").strip()


@rule("ResourceFrame.OperationalContext.A", "VehicleMode", TIMETABLE)
def operational_context_mode(ctx: FrameContext, report):
    for oc in ctx.all("OperationalContext"):
        mode = text(oc, N + "VehicleMode")
        if not mode:
            report(oc, f"OperationalContext {oc.get('id')} mist VehicleMode")
        elif mode not in VEHICLE_SUBMODES:
            report(oc, f"VehicleMode '{mode}' wordt niet ondersteund in het NL-profiel "
                       f"({' | '.join(VEHICLE_SUBMODES)})")


@rule("ResourceFrame.OperationalContext.B", "TransportSubmode", TIMETABLE)
def operational_context_submode(ctx: FrameContext, report):
    for oc in ctx.all("OperationalContext"):
        mode = text(oc, N + "VehicleMode")
        sub = _submode(oc)
        if sub is None or mode not in VEHICLE_SUBMODES:
            continue
        allowed = VEHICLE_SUBMODES[mode]
        tag, value = sub
        if allowed is None:
            report(oc, f"VehicleMode '{mode}' heeft geen TransportSubmode, gevonden {tag}='{value}'")
        elif value not in allowed or (tag.endswith("Submode") and tag.lower() != f"{mode}submode"):
            report(oc, f"TransportSubmode {tag}='{value}' past niet bij VehicleMode '{mode}'")


FUEL_TYPES = {"petrol", "diesel", "naturalGas", "biodiesel", "electricity", "hydrogen", "other"}


@rule("ResourceFrame.VehicleType.A", "FuelType", ANY_RESOURCE)
def vehicle_type_fuel(ctx: FrameContext, report):
    for vt in ctx.all("VehicleType"):
        for ft in vt.iterfind(N + "FuelType"):
            for v in (ft.text or "").split():
                if v not in FUEL_TYPES:
                    report(ft, f"FuelType '{v}' wordt niet ondersteund ({' | '.join(sorted(FUEL_TYPES))})")


FARE_CLASSES = {"businessClass", "economyClass", "firstClass", "any"}


@rule("ResourceFrame.PassengerCapacity.A", "FareClass", ANY_RESOURCE)
def capacity_fare_class(ctx: FrameContext, report):
    for pc in ctx.all("PassengerCapacity"):
        fc = text(pc, N + "FareClass")
        if fc is not None and fc not in FARE_CLASSES:
            report(pc, f"FareClass '{fc}' wordt niet ondersteund ({' | '.join(sorted(FARE_CLASSES))})")


@rule("ResourceFrame.PassengerCapacity.B", "TotalCapacity = SeatingCapacity + StandingCapacity", ANY_RESOURCE)
def capacity_total(ctx: FrameContext, report):
    for pc in ctx.all("PassengerCapacity"):
        vals = {}
        for tag in ("TotalCapacity", "SeatingCapacity", "StandingCapacity"):
            v = text(pc, N + tag)
            try:
                vals[tag] = int(v) if v is not None else None
            except ValueError:
                vals[tag] = None
        total, seat, stand = vals["TotalCapacity"], vals["SeatingCapacity"], vals["StandingCapacity"]
        if total is None or seat is None or stand is None:
            continue  # missing values are a cardinality (XSD) issue
        if total != seat + stand:
            report(pc, f"TotalCapacity {total} ≠ SeatingCapacity {seat} + StandingCapacity {stand}")


FACILITY_SUBSETS = {
    "A": ("PassengerCommsFacilityList", {"powerSupplySockets", "freeWifi"}),
    "B": ("SanitaryFacilityList", {"toilet", "wheelchairAccessToilet"}),
    "C": ("TicketingServiceFacilityList", {"collection"}),
    "D": ("VehicleAccessFacilityList", {"wheelchairLift", "manualRamp", "automaticRamp", "steps", "slidingStep",
                                        "narrowEntrance", "validator"}),
}


# The specification excludes these two in the text of rules A-D and then uses them in the sample
# printed directly underneath: <SanitaryFacilityList>none</SanitaryFacilityList> and
# <VehicleAccessFacilityList>unknown</VehicleAccessFacilityList>. A delivery following the sample
# is not making a mistake the profile warned it about, so that is a warning; a value the profile
# neither allows nor demonstrates stays an error.
SPEC_SAMPLE_VALUES = {"none", "unknown"}


def _facility_rule(letter, tag, allowed):
    @rule(f"ResourceFrame.ServiceFacilitySet.{letter}", tag, ANY_RESOURCE)
    def check(ctx: FrameContext, report):
        for sfs in ctx.all("ServiceFacilitySet"):
            for el in sfs.iterfind(N + tag):
                bad = [v for v in (el.text or "").split()
                       if v not in allowed and v not in SPEC_SAMPLE_VALUES]
                if bad:
                    report(el, f"{tag} bevat niet-ondersteunde waarde(s) {', '.join(bad)} "
                               f"(toegestaan: {' | '.join(sorted(allowed))})")
    return check


for _letter, (_tag, _allowed) in FACILITY_SUBSETS.items():
    _facility_rule(_letter, _tag, _allowed)


@rule("ResourceFrame.ServiceFacilitySet.Voorbeeldwaarde", "Waarde uit het voorbeeld in de specificatie",
      ANY_RESOURCE, WARNING, source=OPENOV)
def facility_sample_values(ctx: FrameContext, report):
    """A value rules A-D exclude but the specification's own sample uses."""
    for sfs in ctx.all("ServiceFacilitySet"):
        for tag, allowed in FACILITY_SUBSETS.values():
            for el in sfs.iterfind(N + tag):
                used = sorted({v for v in (el.text or "").split()
                               if v in SPEC_SAMPLE_VALUES and v not in allowed})
                if used:
                    report(el, f"{tag} gebruikt {', '.join(used)}: het profiel sluit die waarde uit "
                               f"(toegestaan: {' | '.join(sorted(allowed))}) maar gebruikt haar zelf "
                               f"in het voorbeeld onder de regel")


@rule("InfrastructureFrame.ActivationPoint.A", "KarAddress", TIMETABLE)
def activation_point_kar(ctx: FrameContext, report):
    for ap in ctx.all("ActivationPoint"):
        codes = private_codes(ap, "KarAddress")
        if not codes or not all(codes):
            report(ap, f"ActivationPoint {ap.get('id')} mist een niet-lege PrivateCode van type 'KarAddress'")


# Mandatory content from the schematron ("… is verplicht") that the profile adds on top of NeTEx.
REQUIRED = [
    # (profiles, element, required child paths)
    (ANY_RESOURCE, "Authority", ["Name", "ShortName"]),
    (ANY_RESOURCE, "Branding", ["Name"]),
    (ANY_RESOURCE, "DataSource", ["Name", "ShortName"]),
    (ANY_RESOURCE, "Operator", ["Name", "ShortName"]),
    (ANY_RESOURCE, "ResponsibilitySet", ["roles/ResponsibilityRoleAssignment"]),
    (ANY_RESOURCE, "TransportAdministrativeZone", ["ShortName"]),
    (ANY_RESOURCE, "TypeOfProductCategory", ["Name"]),
    (ANY_RESOURCE, "VehicleType", ["Name", "Description", "FuelType", "TransportMode", "capacities", "LowFloor",
                                   "HasLiftOrRamp", "Length", "facilities"]),
    ({VEH}, "Vehicle", ["ValidBetween", "OperationalNumber", "VehicleTypeRef"]),
    (TIMETABLE, "ActivationPoint", ["TypeOfActivationRef"]),
]


def _required_rule(profiles, tag, paths):
    frame = "InfrastructureFrame" if tag == "ActivationPoint" else "ResourceFrame"

    @rule(f"{frame}.{tag}", "Cardinaliteiten", profiles)
    def check(ctx: FrameContext, report):
        for el in ctx.all(tag):
            for p in paths:
                child = el.find("/".join(N + s for s in p.split("/")))
                if child is None or (len(child) == 0 and not (child.text or "").strip() and not child.attrib):
                    report(el, f"{p} is verplicht in {tag} {el.get('id') or ''}".rstrip())
    return check


for _profiles, _tag, _paths in REQUIRED:
    _required_rule(_profiles, _tag, _paths)
