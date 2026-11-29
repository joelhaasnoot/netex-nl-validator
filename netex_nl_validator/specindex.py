"""Link a rule to the specification that states it, for the profile version of the delivery.

`specindex.json` is built by `tools/spec_index.py` from the documents in `specs/`. It is keyed on
profile version because the documents are: from 9.4.0 on, the export documents print the rule ids
themselves, so a rule resolves to an exact section and page; 9.3.0 states its rules as numbered
prose, so a 9.3.0 delivery resolves to the document and, where the heading exists, its section.
A finding against a 9.3.0 delivery must not link into a 9.4.0 section that did not exist yet.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from .context import parse_profile_version

INDEX_PATH = Path(__file__).parent / "specindex.json"

# How exact the link is, loosest last; shown so a reader knows what to expect on the page.
PRECISION = {
    "rule": "de regel zelf",
    "element": "de elementdefinitie",
    "section": "de paragraaf",
    "chapter": "het hoofdstuk",
    "document": "het document (deze profielversie benoemt regels niet apart)",
}


@dataclass(frozen=True)
class SpecLink:
    url: str              # document url, with a #page= anchor where there is one
    document: str         # human title of the document
    version: str          # profile version of that document
    precision: str        # key of PRECISION
    section: str = ""     # "11.1"
    page: int = 0
    title: str = ""       # the section's own heading

    @property
    def where(self) -> str:
        """Short label: '§11.1 Elementidentificatie, p. 49'."""
        bits = []
        if self.section:
            bits.append(f"§{self.section}" + (f" {self.title}" if self.title else ""))
        if self.page:
            bits.append(f"p. {self.page}")
        return ", ".join(bits)

    @property
    def tooltip(self) -> str:
        return " · ".join(filter(None, [self.document, self.where,
                                        PRECISION.get(self.precision, "")]))


@cache
def _index() -> dict:
    try:
        return json.loads(INDEX_PATH.read_text(encoding="utf-8"))
    except OSError:
        return {"documents": {}, "rules": {}}


def versions() -> list[str]:
    return sorted(_index()["rules"])


def version_for(declared: str | None) -> str | None:
    """The documented version that applies to a delivery declaring `declared`.

    A delivery on 9.3.2 is read against the 9.3.0 documents: the newest documented version that
    is not newer than what it declares, and the oldest if it predates all of them.
    """
    available = versions()
    if not available:
        return None
    parsed = parse_profile_version(declared)
    if parsed is None:
        return max(available, key=lambda v: parse_profile_version(v) or ())
    for candidate in sorted(available, key=lambda v: parse_profile_version(v) or (), reverse=True):
        if parsed >= (parse_profile_version(candidate) or ()):
            return candidate
    return min(available, key=lambda v: parse_profile_version(v) or ())


def lookup(rule_id: str, declared: str | None = None) -> SpecLink | None:
    """The documentation for `rule_id`, or None for a finding that is not a profile rule."""
    index = _index()
    version = version_for(declared)
    entry = index["rules"].get(version, {}).get(rule_id) if version else None
    if entry is None:
        # Validator-internal ids ("DRG.ServiceFrame.Line.C.internal-error") still point at the rule.
        head = rule_id.rsplit(".", 1)[0]
        entry = index["rules"].get(version, {}).get(head) if version and "." in rule_id else None
    if entry is None:
        return None
    doc = index["documents"].get(entry["doc"])
    if doc is None:
        return None
    page = entry.get("page", 0)
    return SpecLink(url=doc["url"] + (f"#page={page}" if page else ""),
                    document=doc["title"], version=doc["version"],
                    precision=entry["precision"], section=entry.get("section", ""),
                    page=page, title=entry.get("title", ""))
