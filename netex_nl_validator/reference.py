"""Centrally maintained reference data (BISON enumerations, DOVA lists, the stop register).

Deliveries may refer to these objects without including them (spec §12.1), so references are
resolved against the document itself *and* the ids loaded here.

For stops that register is EPIAP, DOVA's NeTEx export of the CHB (`epiap/` in the NeTEx tree), not
the TMI8 ExportCHB published next to it. The two do not hold the same objects -- the TMI8 export
carries some 8 000 quays, stop places and GroupOfStopPlaces that EPIAP does not publish -- and a
quay a delivery points at that EPIAP does not have is worth reporting, not worth resolving against
a second list. The TMI8 export still loads if it is passed to `--reference` explicitly.

The TMI8 export is read for one thing of its own: whether a stop is still in use. EPIAP carries no
status at all, so `load_stop_status` reads the register's quaystatus/stopplacestatus from it, and
the Algemeen.Haltestatus rules report a delivery that points at a withdrawn stop.
"""

from __future__ import annotations

import gzip
import sys
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from lxml import etree

from .context import parse_date
from .loader import discover, iter_documents, latest_per_delivery

# Set once per worker process (see cli.py) to avoid re-sending the id set with every task.
_REFERENCE_IDS: frozenset[str] = frozenset()
_REFERENCE_CODESPACES: frozenset[str] = frozenset()
_STOP_STATUS: dict[str, StopStatus] = {}


def set_reference_ids(ids: frozenset[str]) -> None:
    global _REFERENCE_IDS, _REFERENCE_CODESPACES
    _REFERENCE_IDS = ids
    _REFERENCE_CODESPACES = frozenset(codespace(i) for i in ids)


def reference_ids() -> frozenset[str]:
    return _REFERENCE_IDS


def reference_codespaces() -> frozenset[str]:
    """Codespaces for which central reference data was loaded."""
    return _REFERENCE_CODESPACES


def codespace(identifier: str) -> str:
    """'NL:DOVA:Authority:FR' -> 'DOVA'; 'BISON:TypeOfService:X' -> 'BISON'."""
    parts = identifier.split(":", 2)
    if len(parts) > 1 and parts[0] == "NL":
        return parts[1]
    return parts[0]


def load_reference_ids(paths: list[Path], quiet: bool = False) -> frozenset[str]:
    ids: set[str] = set()
    for f in discover(paths):
        for _member, _size, parse in iter_documents(f):
            try:
                doc = parse()
            except Exception as e:  # noqa: BLE001 - a broken reference file must not stop validation
                print(f"[reference] skipped {f}: {e}", file=sys.stderr)
                continue
            ids.update(doc.xpath("descendant-or-self::*/@id", smart_strings=False))
            # The TMI8 ExportCHB is not NeTEx: its objects carry their identifier in an <ID>
            # element rather than an id attribute. Not a default source any more (see the module
            # docstring), but --reference can still point at it.
            ids.update(v for v in doc.xpath("descendant-or-self::*[local-name()='ID']/text()",
                                            smart_strings=False) if ":" in v)
    if not quiet:
        spaces = sorted({codespace(i) for i in ids})
        print(f"[reference] {len(ids)} ids from {len(paths)} source(s); codespaces: {', '.join(spaces)}",
              file=sys.stderr)
    return frozenset(ids)


# Everything resolved by default lives in the NeTEx tree: BISON and DOVA lists in enum/, the stop
# register in epiap/. The TMI8 CHB export is mirrored outside data/ into this folder, for reading
# the register in its own format; it is not a reference source.
REFERENCE_DIR = "data-reference"


def default_reference_paths(paths: list[Path]) -> list[Path]:
    """The central lists NDOV publishes as NeTEx, beside the data: enum/ and epiap/."""
    out = []
    for p in paths:
        if not p.is_dir():
            continue
        for sub in ("enum", "epiap"):
            if (p / sub).is_dir():
                out.append(p / sub)
    return out


# ------------------------------------------------------------------ stop status (CHB)

CHB = "{http://bison.connekt.nl/tmi8/chb/msg}"

# The status values the register uses. A quay is 'available', 'plan' (built or planned, not in use
# yet), 'outofuse' or 'expired'; a stop place is 'available', 'adapted' (in use, adapted
# facilities) or 'expired'. 'available' and 'adapted' are a stop in service and are not kept.
WITHDRAWN = ("expired", "outofuse")
# Not a defect by itself: a delivery that starts later may legitimately carry a quay that is not
# in use yet. It is one when the delivery calls there before the day the register opens it, which
# Algemeen.Haltestatus.C works out from the days the journeys run.
PLANNED = "plan"
TRACKED = (*WITHDRAWN, PLANNED)


@dataclass(frozen=True, slots=True)
class StopStatus:
    """What the CHB says about a quay or stop place it does not call available."""
    status: str              # one of TRACKED
    changed: date | None     # mutationdate of the status record: when the register last touched it
    # validfrom of the status record: the date the status takes effect. The register writes the
    # whole record's validity here, which for a withdrawn stop is usually the day the stop itself
    # came into being rather than the day it was withdrawn, so it says nothing about *since* when
    # a stop is out of use. In the future it is exact, and that is what it is used for: three
    # quays in the register go out of use in December 2026 and April 2027 and are in service
    # until then.
    effective: date | None = None


def set_stop_status(status: dict[str, StopStatus]) -> None:
    global _STOP_STATUS
    _STOP_STATUS = status


def stop_status() -> dict[str, StopStatus]:
    return _STOP_STATUS


def set_reference_data(ids: frozenset[str], stops: dict[str, StopStatus] | None = None) -> None:
    """Hand a worker process everything central, in one call (see cli.py)."""
    set_reference_ids(ids)
    set_stop_status(stops or {})


try:
    # The register's own timezone, and the deliveries': FrameDefaults says Europe/Amsterdam.
    AMSTERDAM: ZoneInfo | None = ZoneInfo("Europe/Amsterdam")
except ZoneInfoNotFoundError:          # no tz database (the container installs tzdata)
    AMSTERDAM = None


def chb_date(value: str | None) -> date | None:
    """A CHB timestamp as the local date it means.

    The register writes instants in UTC, and a date is local midnight: a quay in use from 13
    December 2026 carries 2026-12-12T23:00:00Z. Reading the date part of that gives the 12th, a
    day early -- true of 9 891 of the register's validfrom values and 2 264 of its mutationdates,
    and of exactly the ones that matter, since a status that takes effect on a timetable-change
    date is written this way. The other values are real times of day (a mutation at 11:51:26Z),
    where the local date is what a reader means by "when" as well.
    """
    if not value:
        return None
    try:
        stamp = datetime.fromisoformat(value.strip())   # 'Z' included, from Python 3.11 on
    except ValueError:
        return parse_date(value)       # not a timestamp: read what can be read
    if stamp.tzinfo is None or AMSTERDAM is None:
        return stamp.date()
    return stamp.astimezone(AMSTERDAM).date()


def _byte_stream(path: Path):
    return gzip.open(path, "rb") if path.name.lower().endswith(".gz") else path.open("rb")


def _is_chb_export(path: Path) -> bool:
    """Does this file open as a TMI8 CHB export? Read the declaration, not the name."""
    try:
        with _byte_stream(path) as fh:
            return CHB[1:-1].encode() in fh.read(4096)
    except OSError:
        return False


def load_stop_status(paths: list[Path], quiet: bool = False) -> dict[str, StopStatus]:
    """The quays and stop places the CHB does not call available, from the TMI8 ExportCHB.

    This is the one thing EPIAP cannot answer. DOVA's NeTEx export of the register carries no
    status at all -- no ValidBetween on a Quay or StopPlace, no status element, one FromDate for
    the whole CompositeFrame -- and it leaves the withdrawn stops out entirely: of 4 864 expired
    quays and 2 320 expired stop places in the register, EPIAP publishes none, while all 3 251
    out-of-use quays are in it and resolve like any other. So a delivery pointing at a withdrawn
    stop is either invisible (out of use) or reported as an unknown id (expired), and neither says
    what is actually wrong. The statuses live only in the TMI8 export, which `--fetch-reference`
    mirrors beside the data.

    Only the stops that are not in service are kept, some 13 000 of 81 000: the rules read those
    and nothing else, and the map is sent to every worker process.
    """
    status: dict[str, StopStatus] = {}
    sources = [f for f in latest_per_delivery(discover(paths)) if _is_chb_export(f)]
    for f in sources:
        with _byte_stream(f) as fh:
            for _event, el in etree.iterparse(fh, events=("end",), huge_tree=True, no_network=True,
                                              tag=(CHB + "quay", CHB + "stopplace")):
                kind = el.tag[len(CHB):]
                data = el.find(f"{CHB}{kind}statusdata")
                value = data.findtext(f"{CHB}{kind}status") if data is not None else None
                if value in TRACKED:
                    entry = StopStatus(value, chb_date(data.findtext(CHB + "mutationdate")),
                                       chb_date(data.findtext(CHB + "validfrom")))
                    for i in _identifiers(el, kind):
                        status[i] = entry
                # Drop what has been read: the register is a 150 MB document.
                el.clear()
                parent = el.getparent()
                while parent is not None and el.getprevious() is not None:
                    del parent[0]
    if not quiet:
        counts = ", ".join(f"{sum(1 for s in status.values() if s.status == v)} {v}"
                           for v in TRACKED)
        print(f"[chb] {len(status)} stop id(s) not in service from {len(sources)} export(s): "
              f"{counts}", file=sys.stderr)
    return status


def _identifiers(el: etree._Element, kind: str) -> list[str]:
    """How a delivery can spell this object's id.

    The register's own `<ID>`, plus -- for a stop place -- the id EPIAP gives it, which is its
    stopplacecode behind the NL:CHB:StopPlace: prefix rather than the bare code the TMI8 export
    uses (`NL:CHB:StopPlace:NL:S:lwrsgv` against `NL:CHB:StopPlace:lwrsgv`). A delivery copies
    whichever of the two exports it was built from.
    """
    out = [i for i in (el.findtext(CHB + "ID"),) if i]
    if kind == "stopplace" and (code := el.findtext(CHB + "stopplacecode")):
        alias = f"NL:CHB:StopPlace:{code}"
        if alias not in out:
            out.append(alias)
    return out


def default_stop_register_paths(paths: list[Path]) -> list[Path]:
    """Where --fetch-reference mirrors the register: ../data-reference/haltes beside the data."""
    out = []
    for p in paths:
        if not p.is_dir():
            continue
        for candidate in (p.parent / REFERENCE_DIR / "haltes", p / "haltes"):
            if candidate.is_dir() and candidate not in out:
                out.append(candidate)
    return out
