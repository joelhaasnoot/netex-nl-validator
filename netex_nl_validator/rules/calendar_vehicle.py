"""ServiceCalendarFrame and VehicleScheduleFrame rules (hoofdstukken 18 en 19 DRG)."""

from __future__ import annotations

from collections import Counter

from ..context import DRG, N, FrameContext, private_codes
from ..model import WARNING
from . import rule
from .service import _require


@rule("ServiceCalendarFrame.DayType", "Cardinaliteiten", {DRG})
def day_type_required(ctx: FrameContext, report):
    for dt in ctx.all("DayType"):
        if dt.find(f"{N}properties/{N}PropertyOfDay") is None:
            report(dt, f"DayType {dt.get('id')} moet minimaal één PropertyOfDay bevatten")


@rule("ServiceCalendarFrame.DayTypeAssignment", "Cardinaliteiten", {DRG})
def day_type_assignment_required(ctx: FrameContext, report):
    for dta in ctx.all("DayTypeAssignment"):
        _require(report, dta, ["Date", "DayTypeRef"])


@rule("ServiceCalendarFrame.Timeband", "Cardinaliteiten", {DRG})
def timeband_required(ctx: FrameContext, report):
    for tb in ctx.all("Timeband"):
        _require(report, tb, ["StartTime", "EndTime"])


def _block_journeys(block) -> list[str]:
    return [j.get("ref") for j in block.iterfind(f"{N}journeys/*") if j.get("ref")]


@rule("VehicleScheduleFrame.Block", "Cardinaliteiten", {DRG})
def block_required(ctx: FrameContext, report):
    for b in ctx.all("Block"):
        _require(report, b, ["Name"])
        if not _block_journeys(b):
            report(b, f"Block {b.get('id')} moet minimaal één ServiceJourneyRef of DeadRunRef bevatten")


@rule("VehicleScheduleFrame.Block.A", "BlockCode", {DRG})
def block_code(ctx: FrameContext, report):
    for b in ctx.all("Block"):
        codes = private_codes(b, "BlockCode")
        if not codes or not all(c.isdigit() for c in codes):
            report(b, f"Block {b.get('id')} mist een numerieke PrivateCode van type 'BlockCode' "
                      f"(gevonden: {codes or 'geen'})")


@rule("VehicleScheduleFrame.Block.B", "Ritten zijn uniek in een Block", {DRG})
def block_unique(ctx: FrameContext, report):
    for b in ctx.all("Block"):
        for j, n in Counter(_block_journeys(b)).items():
            if n > 1:
                report(b, f"Rit {j} komt {n}× voor in Block {b.get('id')}")


@rule("VehicleScheduleFrame.Block.C", "Een rit komt in slechts één Block voor", {DRG}, WARNING)
def block_exclusive(ctx: FrameContext, report):
    """A warning for now, not an error: the rule as written is stricter than intended.

    A ServiceJourney no longer carries a BlockRef so that one journey can run on many operating
    days, and on different days it can be in a different Block. Only a journey in two Blocks on
    the same operating day is the mistake. Until the rule says so, a journey in two Blocks is
    reported, but it does not fail the delivery.
    """
    owner: dict[str, str] = {}
    for b in ctx.all("Block"):
        for j in set(_block_journeys(b)):
            prev = owner.setdefault(j, b.get("id"))
            if prev != b.get("id"):
                report(b, f"Rit {j} komt voor in Block {prev} én in Block {b.get('id')}")


@rule("VehicleScheduleFrame.Block.D", "Er is een VehicleType toegekend aan elk Block", {DRG})
def block_vehicle_type(ctx: FrameContext, report):
    for b in ctx.all("Block"):
        if b.find(N + "VehicleTypeRef") is None:
            report(b, f"Block {b.get('id')} heeft geen VehicleTypeRef")
