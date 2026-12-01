"""Centrally maintained reference data (BISON enumerations, DOVA lists, the stop register).

Deliveries may refer to these objects without including them (spec §12.1), so references are
resolved against the document itself *and* the ids loaded here.

For stops that register is EPIAP, DOVA's NeTEx export of the CHB (`epiap/` in the NeTEx tree), not
the TMI8 ExportCHB published next to it. The two do not hold the same objects -- the TMI8 export
carries some 8 000 quays, stop places and GroupOfStopPlaces that EPIAP does not publish -- and a
quay a delivery points at that EPIAP does not have is worth reporting, not worth resolving against
a second list. The TMI8 export still loads if it is passed to `--reference` explicitly.
"""

from __future__ import annotations

import sys
from pathlib import Path

from .loader import discover, iter_documents

# Set once per worker process (see cli.py) to avoid re-sending the id set with every task.
_REFERENCE_IDS: frozenset[str] = frozenset()
_REFERENCE_CODESPACES: frozenset[str] = frozenset()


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
