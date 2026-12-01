"""Open NeTEx sources: plain .xml, gzip-compressed .xml.gz, or .zip archives with XML members."""

from __future__ import annotations

import gzip
import re
import zipfile
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from collections.abc import Iterator
from pathlib import Path

from lxml import etree


def make_parser(low_memory: bool = False) -> etree.XMLParser:
    # huge_tree: national exports exceed libxml2's default text-node / depth limits.
    # resolve_entities/no_network: never fetch anything referenced by the document.
    # remove_blank_text drops indentation-only text nodes, which saves about a third of the tree
    # memory -- but it makes libxml2 fall back to its 16-bit line counter, so every element past
    # line 65535 reports 65535. Line numbers are what a report is used for, so it is opt-in.
    return etree.XMLParser(huge_tree=True, resolve_entities=False, no_network=True,
                           remove_comments=True, collect_ids=False, remove_blank_text=low_memory)


def iter_documents(path: Path, low_memory: bool = False) -> Iterator[tuple[str | None, int, "callable"]]:
    """Yield (member_name, uncompressed_size_hint, parse_fn) for each XML document in path.

    parse_fn() returns an lxml ElementTree; it is deferred so callers can time/guard it.
    """
    name = path.name.lower()
    if name.endswith(".zip"):
        with zipfile.ZipFile(path) as zf:
            members = [i for i in zf.infolist() if i.filename.lower().endswith((".xml", ".xml.gz"))]
        for info in members:
            def parse(info=info):
                with zipfile.ZipFile(path) as zf, zf.open(info) as fh:
                    if info.filename.lower().endswith(".gz"):
                        with gzip.open(fh) as gz:
                            return etree.parse(gz, make_parser(low_memory))
                    return etree.parse(fh, make_parser(low_memory))
            yield info.filename, info.file_size, parse
    else:
        # libxml2 transparently decompresses gzip when given a filename, which is
        # considerably faster than streaming through Python's gzip module.
        yield None, uncompressed_size(path), lambda: etree.parse(str(path), make_parser(low_memory))


def uncompressed_size(path: Path) -> int:
    """File size; for .gz the ISIZE trailer (uncompressed size mod 2**32)."""
    size = path.stat().st_size
    if path.name.lower().endswith(".gz") and size >= 18:
        with open(path, "rb") as fh:
            fh.seek(-4, 2)
            return int.from_bytes(fh.read(4), "little")
    return size


# Tokens in an NDOV filename that identify the *delivery moment* rather than the delivery:
# dates (20260918, 2026-09-21, 20260715T132600), sequence numbers and profile versions (9.3.0, v930).
_MOMENT = re.compile(r"^(?:\d+|\d{4}-\d{2}-\d{2}|\d{8}T\d{4,6}|v?\d+(?:\.\d+)+|v\d+|version\d+)$", re.I)


def delivery_key(path: Path) -> tuple[str, tuple[str, ...]]:
    """Identify the operator/partition a file belongs to.

    'NeTEx_CXX_AML_20260918_2026-09-21_202600222_9.3.0.xml.gz' -> ('cxx', ('netex', 'cxx', 'aml')),
    so the three AML deliveries group together while CXX_vehicles and CXX_ANF stay separate.
    The directory is part of the key, keeping e.g. arr/ and test/arr/ apart.
    """
    name = path.name
    for suffix in (".gz", ".zip", ".xml"):
        if name.lower().endswith(suffix):
            name = name[: -len(suffix)]
    tokens = tuple(t.lower() for t in name.split("_") if t and not _MOMENT.match(t))
    return str(path.parent), tokens or (name.lower(),)


_OWNER_RE = re.compile(r"^(?:TEST_)?NeTEx[_-](?P<owner>[A-Za-z0-9]+)[_-]", re.I)
_OWNER_PREFIX_RE = re.compile(r"^(?P<owner>[A-Za-z0-9]+)[-_]NeTEx", re.I)


def data_owner(path: Path) -> str:
    """The organisation publishing a file, from its name and failing that its folder."""
    parts = str(path).replace("\\", "/").split("/")
    for pattern in (_OWNER_RE, _OWNER_PREFIX_RE):
        match = pattern.match(parts[-1])
        if match:
            return match.group("owner").upper()
    for part in reversed(parts[:-1]):
        if part not in ("data", "test", ""):
            return part.upper()
    first = re.split(r"[-_.]", parts[-1])[0]
    return first.upper() if first else "ONBEKEND"


# --- Hoofdstuk 9.1 "Bestandsnamen" -------------------------------------------------------------

_PUBDATUM = re.compile(r"^(\d{8})(?:T\d{4}(?:\d{2})?)?$")
_INGANGSDATUM = re.compile(r"^(\d{8})$")


def calendar_date(yyyymmdd: str) -> date | None:
    """'20260905' -> date; None when the digits are not a date that exists ('20261131')."""
    try:
        return datetime.strptime(yyyymmdd, "%Y%m%d").date()
    except ValueError:
        return None


@dataclass(frozen=True)
class DeliveryName:
    """A published filename read against section 9.1, with how it departs from it."""

    stem: str                               # the name with its .xml / .gz / .zip suffixes removed
    domain: str | None = None               # <domein>
    partition: str | None = None            # <partitie>
    published: str | None = None            # <pubdatum>, as written
    valid_from: str | None = None           # <ingangsdatum>, as written
    problems: tuple[str, ...] = ()

    @property
    def published_date(self) -> date | None:
        m = _PUBDATUM.match(self.published or "")
        return calendar_date(m.group(1)) if m else None

    @property
    def valid_from_date(self) -> date | None:
        m = _INGANGSDATUM.match(self.valid_from or "")
        return calendar_date(m.group(1)) if m else None


def _date_problem(label: str, token: str, pattern: re.Pattern, shape: str) -> list[str]:
    m = pattern.match(token)
    if m is None:
        return [f"{label} '{token}' volgt niet het patroon {shape}"]
    if calendar_date(m.group(1)) is None:
        return [f"{label} '{token}' is geen bestaande datum"]
    return []


def parse_delivery_name(name: str, vehicles: bool = False) -> DeliveryName:
    """Read a published filename against section 9.1, and say where it departs from it.

    The documented pattern is

        NeTEx_<domein>_<partitie>_<pubdatum>_<ingangsdatum>_<eigen info>.xml.gz

    with <pubdatum> yyyyMMdd, optionally yyyyMMddTHHmmss, and <ingangsdatum> yyyyMMdd.

    The vehicles export is the one place the two profile versions disagree: 9.3.0 gives it a
    layout of its own, NeTEx_<domein>_<partitie>_vehicles_<pubdatum>_<eigen info>, while 9.4.0
    folds it into the pattern above by writing 'vehicles' in <partitie>. Operators publish both,
    so `vehicles` accepts either -- and neither carries an ingangsdatum, because a vehicles export
    has no ValidBetween to agree with. Whatever sits in that slot is then eigen info.
    """
    problems: list[str] = []
    stem = name
    if stem.lower().endswith(".gz"):
        stem = stem[:-3]
    elif stem.lower().endswith(".zip"):
        stem = stem[:-4]
        problems.append("de levering is niet per bestand gzip-gecomprimeerd (.xml.gz)")
    else:
        problems.append("de levering is niet gzip-gecomprimeerd (.gz)")
    if stem.lower().endswith(".xml"):
        stem = stem[:-4]
    # TEST_ marks NDOV's test material, not part of the name the section describes.
    body = stem[5:] if stem.upper().startswith("TEST_") else stem

    parts = body.split("_")
    if parts[0] != "NeTEx":
        # "Bestandsnamen zijn altijd hoofdlettergevoelig", so this is exact.
        problems.append(f"de naam begint niet met 'NeTEx' maar met '{parts[0]}'")
        return DeliveryName(stem, problems=tuple(problems))

    rest = parts[1:]
    if vehicles and len(rest) > 3 and rest[2] == "vehicles":
        domain, partition, published = rest[0], rest[1], rest[3]      # 9.3.0 layout
    else:
        domain = rest[0] if rest else None
        partition = rest[1] if len(rest) > 1 else None
        published = rest[2] if len(rest) > 2 else None
    valid_from = None if vehicles or len(rest) <= 3 else rest[3]

    if partition is None or published is None:
        wanted = "NeTEx_<domein>_<partitie>_<pubdatum>" + ("" if vehicles else "_<ingangsdatum>")
        problems.append(f"de naam heeft {len(parts)} delen, verwacht ten minste {wanted}")
    elif not vehicles and valid_from is None:
        problems.append("de naam mist <ingangsdatum>, verwacht "
                        "NeTEx_<domein>_<partitie>_<pubdatum>_<ingangsdatum>[_<eigen info>]")
    if published is not None:
        problems += _date_problem("pubdatum", published, _PUBDATUM, "yyyyMMdd of yyyyMMddTHHmmss")
    if valid_from is not None:
        problems += _date_problem("ingangsdatum", valid_from, _INGANGSDATUM, "yyyyMMdd")
    return DeliveryName(stem, domain, partition, published, valid_from, tuple(problems))


def latest_per_delivery(files: list[Path]) -> list[Path]:
    """Keep only the most recent file of each operator/partition (by mtime, then by name)."""
    best: dict[tuple, tuple] = {}
    for f in files:
        try:
            stamp = f.stat().st_mtime
        except OSError:
            stamp = 0.0
        key = delivery_key(f)
        if key not in best or (stamp, f.name) > best[key][:2]:
            best[key] = (stamp, f.name, f)
    return sorted((v[2] for v in best.values()))


def is_test_material(path: Path) -> bool:
    """Test fixtures rather than a published delivery: NDOV's test/ folder, or a TEST_ name."""
    return "test" in (p.lower() for p in path.parts[:-1]) or path.name.upper().startswith("TEST_")


def published_at(path: Path) -> date | None:
    """The date NDOV published the file, from the Last-Modified the mirror keeps."""
    try:
        return datetime.fromtimestamp(path.stat().st_mtime, tz=UTC).date()
    except OSError:
        return None


def published_after(path: Path, cutoff: float) -> bool:
    """Whether the file was published on or after `cutoff` (a POSIX timestamp).

    The mirror keeps the server's Last-Modified, so this is the publication time at NDOV rather
    than when it happened to be downloaded.
    """
    try:
        return path.stat().st_mtime >= cutoff
    except OSError:
        return True


def parse_since(value: str) -> float:
    """'2026-01-01' or '365d' -> a POSIX timestamp."""
    text = value.strip().lower()
    if text.endswith("d") and text[:-1].isdigit():
        return (datetime.now() - timedelta(days=int(text[:-1]))).timestamp()
    return datetime.fromisoformat(text).timestamp()


def discover(paths: list[Path]) -> list[Path]:
    """Expand directories into the NeTEx files they contain."""
    out: list[Path] = []
    for p in paths:
        if p.is_dir():
            out.extend(sorted(q for q in p.rglob("*")
                              if q.is_file() and q.name.lower().endswith((".xml", ".xml.gz", ".zip"))))
        else:
            out.append(p)
    return out
