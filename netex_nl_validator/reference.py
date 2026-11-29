"""Centrally maintained reference data (BISON enumerations, DOVA lists, CHB stop register).

Deliveries may refer to these objects without including them (spec §12.1), so references are
resolved against the document itself *and* the ids loaded here.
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
            # The CHB stop register (haltes/ExportCHB) is BISON TMI8, not NeTEx: its objects carry
            # their identifier in an <ID> element rather than an id attribute.
            ids.update(v for v in doc.xpath("descendant-or-self::*[local-name()='ID']/text()",
                                            smart_strings=False) if ":" in v)
    if not quiet:
        spaces = sorted({codespace(i) for i in ids})
        print(f"[reference] {len(ids)} ids from {len(paths)} source(s); codespaces: {', '.join(spaces)}",
              file=sys.stderr)
    return frozenset(ids)


# Central data lives in the NeTEx tree (enum/, epiap/) and, for the stop register, in a separate
# CHB export at data.ndovloket.nl/haltes/ that is not NeTEx and so is mirrored outside data/.
REFERENCE_DIR = "data-reference"


def default_reference_paths(paths: list[Path]) -> list[Path]:
    out = []
    for p in paths:
        if not p.is_dir():
            continue
        for sub in ("enum", "epiap"):
            if (p / sub).is_dir():
                out.append(p / sub)
        sibling = p.parent / REFERENCE_DIR
        if sibling.is_dir():
            out.append(sibling)
    return out
