"""Indexed view of a NeTEx document, built in a single C-level pass per CompositeFrame."""

from __future__ import annotations

import hashlib
import math
from collections import defaultdict
from datetime import date, datetime

from lxml import etree

NS = "http://www.netex.org.uk/netex"
GML = "http://www.opengis.net/gml/3.2"
N = "{%s}" % NS
G = "{%s}" % GML

# Profiles (the prefixes used by the rule ids in the specifications).
DRG = "DRG"    # Dienstregeling (timetable export)
FLEX = "FLEX"  # Flexvervoer (timetable export with flex areas)
VEH = "VEH"    # Voertuigen (vehicle export)
REF = "REF"    # Centrally maintained reference data (BISON enumerations, DOVA lists, ...)

# Elements that profile rules look at. Collected per CompositeFrame in one iter() pass.
INDEXED_TAGS = [
    "ResourceFrame", "InfrastructureFrame", "ServiceFrame", "TimetableFrame", "ServiceCalendarFrame",
    "VehicleScheduleFrame", "SiteFrame", "GeneralFrame",
    "DataSource", "ResponsibilitySet", "Branding", "TypeOfProductCategory", "Operator", "Authority",
    "OperationalContext", "VehicleType", "PassengerCapacity", "ServiceFacilitySet",
    "TransportAdministrativeZone", "Vehicle", "ActivationPoint",
    "RoutePoint", "RouteLink", "Route", "Line", "FlexibleLine", "GroupOfLines", "DestinationDisplay",
    "ScheduledStopPoint", "StopArea", "PassengerStopAssignment", "FlexibleStopAssignment", "TimingPoint",
    "TimingLink", "ServiceJourneyPattern", "DeadRunJourneyPattern", "TimeDemandType", "Notice",
    "NoticeAssignment", "AvailabilityCondition", "ServiceJourney", "DeadRun", "ServiceJourneyInterchange",
    "DayType", "DayTypeAssignment", "Timeband", "Block", "Presentation",
]
_INDEXED = [N + t for t in INDEXED_TAGS]

def text(el: etree._Element | None, path: str | None = None) -> str | None:
    """Whitespace-normalised text of el (or of el.find(path)); None if absent."""
    if el is None:
        return None
    if path is not None:
        el = el.find(path)
        if el is None:
            return None
    t = el.text
    return " ".join(t.split()) if t is not None else ""


def ref(el: etree._Element | None, path: str) -> str | None:
    if el is None:
        return None
    r = el.find(path)
    return r.get("ref") if r is not None else None


def private_codes(el: etree._Element, code_type: str) -> list[str]:
    return [" ".join((pc.text or "").split())
            for pc in el.iterfind(f"{N}privateCodes/{N}PrivateCode")
            if pc.get("type") == code_type]


def as_bool(value: str | None, default: bool | None = None) -> bool | None:
    if value is None:
        return default
    return value.strip() in ("true", "1")


def type_of_frame(el: etree._Element) -> str:
    """The TypeOfFrameRef/@ref of a frame, or ''."""
    r = el.find(N + "TypeOfFrameRef")
    return (r.get("ref") or "") if r is not None else ""


def frame_kind(ref_value: str) -> str:
    """'NL:BISON:TypeOfFrame:NL_TT_SERVICE' -> 'NL_TT_SERVICE' (tolerates missing NL: prefix)."""
    return ref_value.rsplit(":", 1)[-1]


def parse_date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.strip()[:19]).date()
    except ValueError:
        try:
            return date.fromisoformat(value.strip()[:10])
        except ValueError:
            return None


def parse_duration_seconds(value: str | None) -> float | None:
    """Parse an xsd:duration of the forms used in timetables (PnDTnHnMnS); None if unparseable."""
    if not value:
        return None
    v = value.strip()
    neg = v.startswith("-")
    if neg:
        v = v[1:]
    if not v.startswith("P"):
        return None
    v = v[1:]
    total = 0.0
    date_part, _, time_part = v.partition("T")
    num = ""
    for ch in date_part:
        if ch.isdigit() or ch == ".":
            num += ch
        elif ch in "YMWD" and num:
            total += float(num) * {"Y": 365 * 86400, "M": 30 * 86400, "W": 7 * 86400, "D": 86400}[ch]
            num = ""
        else:
            return None
    for ch in time_part:
        if ch.isdigit() or ch == ".":
            num += ch
        elif ch in "HMS" and num:
            total += float(num) * {"H": 3600, "M": 60, "S": 1}[ch]
            num = ""
        else:
            return None
    if num:
        return None
    return -total if neg else total


# Coordinate reference systems, and from which profile version each one is allowed.
#
# The NL profile used Rijksdriehoek (RD / EPSG:28992) until 9.4.0, whose changelog reads
# "Gebruik van coordinaten gewijzigd naar WGS-84" (dienstregeling 9.4.0.2, version history).
# So RD is correct for deliveries that declare 9.3.0 or earlier and wrong from 9.4.0 on.
WGS84 = "EPSG:4326"
RD = "EPSG:28992"
WGS84_FROM = (9, 4)   # first profile version that requires WGS-84

# Area of use of EPSG:28992, rounded outwards (epsg.io: x 482..306602, y 284183..637050).
RD_BOUNDS = (0.0, 310000.0, 280000.0, 640000.0)

# How far outside the Netherlands a WGS-84 coordinate may plausibly lie. Dutch operators serve
# stops across the border -- Aachen, Liège, Antwerp, Leer -- so the box is the country plus a slab
# of Belgium and Germany, which still catches what goes wrong in practice: a swapped lat/lon pair
# (4.9 52.3 falls off Somalia), a dropped digit (5.23 for 52.3) and 0 0. RD deliveries need no such
# box: their area of use above is the Netherlands by construction.
NL_BOUNDS = (50.0, 54.0, 2.5, 8.0)   # lat min, lat max, lon min, lon max


def normalise_crs(value: str | None) -> str:
    """'urn:ogc:def:crs:EPSG::28992' / 'epsg:28992' -> 'EPSG:28992'; '' when absent."""
    ls = (value or "").strip().upper()
    for prefix in ("URN:OGC:DEF:CRS:", "URN:EPSG:GEOGCRS:"):
        if ls.startswith(prefix):
            ls = ls[len(prefix):]
    ls = ls.replace("::", ":")
    if ls in ("WGS84", "WGS-84", "CRS:84"):
        return WGS84
    return ls


def parse_profile_version(value: str | None) -> tuple[int, ...] | None:
    """'9.4.0' -> (9, 4, 0); None when it is not a profile version (e.g. 'any')."""
    if not value:
        return None
    parts = value.strip().split(".")
    if not all(p.isdigit() for p in parts) or not parts:
        return None
    return tuple(int(p) for p in parts)


def allowed_crs(profile_version: tuple[int, ...] | None) -> tuple[str, ...]:
    """Which coordinate systems the declared profile version permits."""
    if profile_version is not None and profile_version < WGS84_FROM:
        return (RD, WGS84)   # pre-9.4 profiles are RD-based; WGS-84 was already tolerated
    return (WGS84,)


class Geo:
    """Distances in the delivery's coordinate system (WGS84 lat/lon or projected metres, e.g. RD)."""

    def __init__(self, location_system: str | None):
        self.crs = normalise_crs(location_system)
        self.geographic = self.crs in ("", WGS84)

    def valid(self, point: tuple[float, float]) -> bool:
        """Is the point inside the plausible range of this delivery's coordinate system?"""
        if self.geographic:
            lat, lon = point
            return -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0
        if self.crs == RD:
            x0, x1, y0, y1 = RD_BOUNDS
            return x0 <= point[0] <= x1 and y0 <= point[1] <= y1
        return True   # unknown projection: no range to check against

    def in_netherlands(self, point: tuple[float, float]) -> bool:
        """Is this point in the Netherlands, or near enough across the border to be a real stop?

        Only asked of geographic coordinates; a projected delivery is bounded by its area of use
        in valid() already. See NL_BOUNDS for how wide "near enough" is.
        """
        if not self.geographic:
            return True
        lat0, lat1, lon0, lon1 = NL_BOUNDS
        lat, lon = point
        return lat0 <= lat <= lat1 and lon0 <= lon <= lon1

    def dist(self, a: tuple[float, float], b: tuple[float, float]) -> float:
        if self.geographic:
            lat1, lon1, lat2, lon2 = map(math.radians, (a[0], a[1], b[0], b[1]))
            h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
            return 2 * 6371008.8 * math.asin(min(1.0, math.sqrt(h)))
        return math.hypot(a[0] - b[0], a[1] - b[1])


def parse_pos(el: etree._Element | None) -> tuple[float, float] | None:
    if el is None or not el.text:
        return None
    parts = el.text.split()
    if len(parts) < 2:
        return None
    try:
        return float(parts[0]), float(parts[1])
    except ValueError:
        return None


def location_of(el: etree._Element) -> tuple[float, float] | None:
    return parse_pos(el.find(f"{N}Location/{G}pos"))


def parse_poslist(el: etree._Element | None) -> list[tuple[float, float]]:
    if el is None or not el.text:
        return []
    try:
        vals = [float(v) for v in el.text.split()]
    except ValueError:
        return []
    return list(zip(vals[0::2], vals[1::2], strict=False))  # odd counts are reported by GML.posList.A


def element_fingerprint(el: etree._Element) -> tuple[int, int]:
    """Two digests of an object: (substance, substance plus the objects it points at).

    The first covers what the thing *is* -- its type, its own text and the text of its children and
    grandchildren, so a RouteLink's distance and geometry count. The second adds the ref attributes.

    They are separate because an operator delivering the same link in two partitions points it at
    that partition's own OperationalContext (bus, bus-nightBus): identical geometry and distance,
    different reference. That is one object described twice, not two objects sharing an id, and
    only the second digest can tell them apart.

    Both exclude @version and @id, so re-publishing an object later fingerprints identically.
    Reading two levels keeps the cost bounded; an element's own subtree is not walked in full.
    """
    substance = [el.tag]
    own = (el.text or "").strip()
    if own:
        substance.append(own)
    refs: list[str] = []
    for child in el:
        if not isinstance(child.tag, str):
            continue
        substance.append(child.tag)
        text = (child.text or "").strip()
        if text:
            substance.append(text)
        if (ref := child.get("ref")):
            refs.append(ref)
        for grandchild in child:
            if not isinstance(grandchild.tag, str):
                continue
            substance.append(grandchild.tag)
            if (text := (grandchild.text or "").strip()):
                substance.append(text)
            if (ref := grandchild.get("ref")):
                refs.append(ref)
    core = _digest(substance)
    full = _digest([str(core), *refs]) if refs else core
    return core, full


def _digest(parts: list[str]) -> int:
    return int.from_bytes(hashlib.blake2b("\x1f".join(parts).encode(), digest_size=7).digest(), "big")


class DocIndex:
    """Document-wide id lookup (references may cross CompositeFrames within one delivery)."""

    def __init__(self, root: etree._Element, reference_ids: frozenset[str] = frozenset(),
                 reference_codespaces: frozenset[str] = frozenset(),
                 stop_status: dict | None = None):
        self.root = root
        self.reference_ids = reference_ids
        self.reference_codespaces = reference_codespaces
        # quay / stop place id -> reference.StopStatus, for the stops the CHB has withdrawn.
        # Empty when the register was not mirrored, which keeps the Haltestatus rules silent.
        self.stop_status = stop_status if stop_status is not None else {}
        self._tags: dict[str, str] | None = None

    @property
    def tag_by_id(self) -> dict[str, str]:
        if self._tags is None:
            # A plain iter() pass beats libxml2 XPath ('//*[@id]' is quadratic, 'descendant::' still slow).
            tags = {}
            for el in self.root.iter():
                i = el.get("id")
                if i is not None:
                    tags[i] = el.tag.rsplit("}", 1)[-1]
            self._tags = tags
        return self._tags


class FrameContext:
    """Everything the rules need about one CompositeFrame."""

    def __init__(self, cf: etree._Element, profile: str, doc: DocIndex | None = None,
                 published: date | None = None, filename: str | None = None):
        self.cf = cf
        self.profile = profile
        # The name NDOV publishes the delivery under, which hoofdstuk 9.1 makes part of the
        # delivery: the rules there read it, and compare it with what the document says.
        self.filename = filename
        # When NDOV published the delivery. Rules about the future judge it as of then, not now:
        # a file published in October that starts in November was correct when it was published,
        # and stays correct however long it sits in the mirror.
        self.published = published
        self.doc = doc if doc is not None else DocIndex(cf.getroottree().getroot())
        self.by_tag: dict[str, list[etree._Element]] = defaultdict(list)
        for el in cf.iter(*_INDEXED):
            self.by_tag[el.tag[len(N):]].append(el)
        self._id_maps: dict[str, dict[str, etree._Element]] = {}
        self._with_id = self._with_ref = self._with_rs = None
        # Scratch space for a scan that several rules share, so the frame is walked once for all
        # of them: rules/deprecated.py registers one rule per deprecated item and they all read
        # the same pass. Keyed by whatever the rule module calls it.
        self.memo: dict[str, object] = {}
        self.location_system = text(cf, f"{N}FrameDefaults/{N}DefaultLocationSystem")
        tof = cf.find(N + "TypeOfFrameRef")
        self.declared_version = tof.get("version") if tof is not None else None
        self.profile_version = parse_profile_version(self.declared_version)
        self.allowed_crs = allowed_crs(self.profile_version)
        # No DefaultLocationSystem: fall back to what this profile version implies.
        self.geo = Geo(self.location_system or self.allowed_crs[0])
        vb = cf.find(N + "ValidBetween")
        self.valid_from = parse_date(text(vb, N + "FromDate")) if vb is not None else None
        self.valid_to = parse_date(text(vb, N + "ToDate")) if vb is not None else None

    def all(self, tag: str) -> list[etree._Element]:
        return self.by_tag.get(tag, [])

    def frames(self, frame_tag: str) -> list[etree._Element]:
        """Direct child frames of this CompositeFrame of the given element type."""
        return [f for f in self.cf.iterfind(f"{N}frames/{N}{frame_tag}")]

    def _scan_attributes(self) -> None:
        with_id, with_ref, with_rs = [], [], []
        for el in self.cf.iter():
            attrib = el.attrib
            if "id" in attrib:
                with_id.append(el)
            if "ref" in attrib:
                with_ref.append(el)
            if "responsibilitySetRef" in attrib:
                with_rs.append(el)
        self._with_id, self._with_ref, self._with_rs = with_id, with_ref, with_rs

    @property
    def with_id(self) -> list[etree._Element]:
        """All elements (including the frame itself) carrying an id attribute, in document order."""
        if self._with_id is None:
            self._scan_attributes()
        return self._with_id

    @property
    def with_ref(self) -> list[etree._Element]:
        if self._with_ref is None:
            self._scan_attributes()
        return self._with_ref

    @property
    def with_responsibility_set(self) -> list[etree._Element]:
        if self._with_rs is None:
            self._scan_attributes()
        return self._with_rs

    def ids(self, tag: str) -> dict[str, etree._Element]:
        m = self._id_maps.get(tag)
        if m is None:
            m = self._id_maps[tag] = {el.get("id"): el for el in self.all(tag) if el.get("id")}
        return m


def element_id(el: etree._Element) -> str | None:
    """id of el or of its nearest identified ancestor (for locating an issue)."""
    while el is not None:
        i = el.get("id")
        if i:
            return i
        el = el.getparent()
    return None
