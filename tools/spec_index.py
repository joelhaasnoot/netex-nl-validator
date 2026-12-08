#!/usr/bin/env python3
"""Build the rule -> documentation index that the HTML report links to.

Every finding in the report names a rule, and every rule comes from a BISON specification. This
script reads the specifications in `specs/` and writes `netex_nl_validator/specindex.json`, which
maps a rule id, *per profile version*, to the document, section and page that states it. The
report then links `DRG.Algemeen.Elementidentificatie.A` straight at §11.1 on page 48 of the
dienstregeling document for the version the delivery declares.

Why per version: from 9.4.0 on, the specifications print the rule ids themselves (`q
DRG.Algemeen.Elementidentificatie.A – Elementidentificatie`), so a rule resolves to an exact
section and page. 9.3.0 predates that scheme -- its rules are numbered prose inside chapters like
"3.2 Profile rules" -- so a 9.3.0 delivery can only be linked to the right document, and the
report says so rather than pointing at a 9.4.0 section that did not exist yet.

Run it after dropping a new release in `specs/`; it needs `pdftotext` (poppler) and the network
only if a document named below is missing locally:

    uv run python tools/spec_index.py
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SPECS = ROOT / "specs"
OUT = ROOT / "netex_nl_validator" / "specindex.json"
BASE = "https://bison.dova.nu/sites/default/files/bestanden"


@dataclass
class SpecDoc:
    key: str
    version: str            # profile version this document describes
    title: str
    stem: str               # file name in specs/, and on bison.dova.nu
    prefixes: tuple[str, ...]   # rule-id prefixes this document covers, most specific first
    has_rule_ids: bool      # 9.4.0 and later print the rule ids; 9.3.0 does not

    @property
    def url(self) -> str:
        return f"{BASE}/{self.stem}.pdf"

    @property
    def path(self) -> Path:
        return SPECS / f"{self.stem}.pdf"


# The documents the rules are written against. A rule is resolved by the first document whose
# version matches and whose prefixes match the rule id.
DOCS = [
    SpecDoc("drg-9.4.0", "9.4.0", "NeTEx-NL // Dienstregeling 9.4.0.2",
            "netex-nl-dienstregeling-v9.4.0.2-release", ("DRG", "REF"), True),
    SpecDoc("flex-9.4.0", "9.4.0", "NeTEx-NL // Flexvervoer 9.4.0.2",
            "netex-nl-flex-v9.4.0.2-release", ("FLEX",), True),
    SpecDoc("veh-9.4.0", "9.4.0", "NeTEx-NL // Voertuigen 9.4.0.2",
            "netex-nl-voertuigen-v9.4.0.2-release", ("VEH",), True),
    SpecDoc("profiel-9.4.0", "9.4.0", "NeTEx-NL 9.4.0.3 (profielbeschrijving)",
            "netex-nl-v9.4.0.3-errata", ("Levering", ""), False),
    SpecDoc("drg-9.3.0", "9.3.0", "NeTEx-NL // Dienstregeling 9.3.0",
            "NL-NeTEx-dienstregelingexport-v9.3.0", ("DRG", "FLEX", "REF"), False),
    SpecDoc("elementen-9.3.0", "9.3.0", "NeTEx-NL 9.3.0 (elementdefinities)",
            "NL-NeTEx-elementdefinities-v9.3.0", ("",), False),
    SpecDoc("veh-9.3.0", "9.3.0", "NeTEx-NL // Voertuigen 9.3.0",
            "NL-NeTEx-voertuigenexport-v9.3.0", ("VEH",), False),
    SpecDoc("profiel-9.3.0", "9.3.0", "NeTEx-NL 9.3.0 (profielbeschrijving)",
            "NL-NeTEx-profielbeschrijving-v9.3.0", ("Levering", ""), False),
]

# "q DRG.Algemeen.Elementidentificatie.A – Elementidentificatie", sometimes indented.
RULE_LINE = re.compile(r"^\s*q\s+([A-Z]+(?:\.[A-Za-z0-9-]+)+)\s*[–-]\s*(.*?)\s*$")
# "  11.1       Elementidentificatie" in the body; TOC lines carry dot leaders and are skipped.
HEADING = re.compile(r"^\s{0,12}(\d+(?:\.\d+)*)\s{2,}(\S.*?)\s*$")
CHAPTER = re.compile(r"^\s*Hoofdstuk\s+(\d+)\s*$")
CONTROL = re.compile(r"[\u0080-\u009f\u200b-\u200f\ufeff]")


# Rules this validator derives from the profile's general chapters rather than from a lettered
# rule in an export document: the section that states them, by heading.
DERIVED = {
    "Algemeen.Coordinaten": "Coördinaten",
    # The section that couples a passenger stop to the register: a ScheduledStopPoint is a point
    # "waarvoor een QuayCode bekend is in het CHB, die wordt gekoppeld in een
    # PassengerStopAssignment". Whether that code is still in use is what these rules add.
    "Algemeen.Haltestatus.A": "ScheduledStopPoints en TimingPoints",
    "Algemeen.Haltestatus.B": "ScheduledStopPoints en TimingPoints",
    "Algemeen.Haltestatus.C": "ScheduledStopPoints en TimingPoints",
    "Algemeen.Uniekheid": "Identifiers",
    "Algemeen.Referenties": "Verwijzingen",
    "Algemeen.Elementidentificatie.A": "Identifiers",
    # The numeric requirement is in the object-versioning rules, not in the version-attribute
    # section: "Elk VersionFrame krijgt een versie waarde ongelijk aan 'any', de waarde is een
    # getal (reeks cijfers)".
    "CompositeFrame.Frameversie": "Bepaling van geldigheden",
    "Levering.Profielversie": "Versie-attribuut",
    "Levering.Bestandsnaam": "Bestandsnamen",
    "Levering.Bestandsdatums": "Bestandsnamen",
}


def plausible_section(number: str) -> bool:
    """Reject a numbered line of an XML example that looks like a heading.

    The export documents print their examples with line numbers, so "5383  DeadRun" sits in the
    text exactly where a heading would. Real section numbers run to the low hundreds at most, and
    each level is a one- or two-digit number.
    """
    parts = number.split(".")
    return len(parts) <= 4 and all(len(p) <= 2 for p in parts)


@dataclass
class Extract:
    """What one document says: rule ids, and the section headings they sit under."""
    rules: dict[str, dict] = field(default_factory=dict)
    headings: dict[str, tuple[str, int]] = field(default_factory=dict)   # any heading
    sections: dict[str, tuple[str, int]] = field(default_factory=dict)   # element-like heading
    chapters: dict[str, tuple[str, int]] = field(default_factory=dict)   # title -> (number, page)


def fetch(doc: SpecDoc) -> None:
    if doc.path.exists():
        return
    print(f"downloading {doc.url}")
    SPECS.mkdir(exist_ok=True)
    with urllib.request.urlopen(doc.url) as r, doc.path.open("wb") as out:   # noqa: S310
        out.write(r.read())


def pages(doc: SpecDoc) -> list[str]:
    """The document's pages as text, in PDF page order (what a #page= anchor counts)."""
    text = subprocess.run(["pdftotext", "-layout", str(doc.path), "-"],
                          capture_output=True, check=True, text=True).stdout
    return text.split("\f")


def extract(doc: SpecDoc) -> Extract:
    out = Extract()
    section = ""
    chapter_pending = None
    for number, page in enumerate(pages(doc), start=1):
        for raw in page.splitlines():
            # pdftotext emits the PDF's own control marks (U+008E/U+008F sit in front of every
            # chapter title), which would keep CHAPTER and HEADING from ever matching.
            line = CONTROL.sub("", raw)
            if chapter_pending is not None and line.strip():
                out.chapters.setdefault(line.strip(), (chapter_pending, number))
                out.headings.setdefault(line.strip(), (chapter_pending, number))
                # A new chapter ends the previous section, so a rule printed before the chapter's
                # first numbered heading is located by the chapter and not by a stale section.
                section = chapter_pending
                chapter_pending = None
                continue
            if (m := CHAPTER.match(line)):
                chapter_pending = m.group(1)
                continue
            if ". . ." in line or "…" in line:        # table of contents
                continue
            if (m := HEADING.match(line)):
                heading, name = m.group(1), m.group(2)
                if not plausible_section(heading):
                    continue           # a numbered line of an XML example, not a heading
                section = heading
                out.headings.setdefault(name, (section, number))
                # Element sections are named after the element, so index the first occurrence.
                if re.fullmatch(r"[A-Za-z][A-Za-z0-9]*", name):
                    out.sections.setdefault(name, (section, number))
                continue
            if (m := RULE_LINE.match(line)):
                rule_id, title = m.group(1), m.group(2)
                out.rules.setdefault(rule_id, {"section": section, "page": number, "title": title})
    return out


def build() -> dict:
    extracts: dict[str, Extract] = {}
    documents: dict[str, dict] = {}
    for doc in DOCS:
        fetch(doc)
        extracts[doc.key] = extract(doc)
        documents[doc.key] = {"title": doc.title, "url": doc.url, "version": doc.version,
                              "exact": doc.has_rule_ids}
        print(f"{doc.key:14} {len(extracts[doc.key].rules):4} rule ids, "
              f"{len(extracts[doc.key].sections):4} element sections")

    index: dict[str, dict[str, dict]] = {}
    for version in sorted({d.version for d in DOCS}):
        docs = [d for d in DOCS if d.version == version]
        index[version] = {r: resolve(r, docs, extracts) for r in known_rules()}
    return {"documents": documents, "rules": index}


def matches(doc: SpecDoc, rule_id: str) -> bool:
    return any(p == "" or rule_id.startswith(p + ".") for p in doc.prefixes)


def resolve(rule_id: str, docs: list[SpecDoc], extracts: dict[str, Extract]) -> dict:
    """Where a rule is documented, most precise first.

    A lettered rule is printed in its own export document. The Algemeen chapter is shared, so the
    same rule under another profile prefix is stated once, in the dienstregeling document. Rules
    this validator derives from the profile's general chapters resolve through DERIVED, and a rule
    taken from an element's definition table resolves to that element's section.
    """
    profile, suffix = rule_id.split(".", 1)
    own = [d for d in docs if matches(d, rule_id)]
    general = [d for d in docs if "" in d.prefixes]
    everywhere = own + [d for d in docs if d not in own]

    for doc in everywhere:                        # the rule itself, under any profile prefix
        ex = extracts[doc.key]
        for candidate in (rule_id, *(f"{p}.{suffix}" for p in ("DRG", "FLEX", "VEH"))):
            if (hit := ex.rules.get(candidate)):
                return {"doc": doc.key, "precision": "rule", **hit}

    if (heading := DERIVED.get(suffix)):          # stated in the profile description
        for doc in general + everywhere:
            if (hit := extracts[doc.key].headings.get(heading)):
                return {"doc": doc.key, "precision": "section", "section": hit[0],
                        "page": hit[1], "title": heading}

    element = suffix.split(".")[1] if suffix.count(".") >= 1 else None
    if element:                                   # the element's own definition table
        for doc in everywhere:
            if (hit := extracts[doc.key].sections.get(element)):
                return {"doc": doc.key, "precision": "element", "section": hit[0],
                        "page": hit[1], "title": element}

    if element:                                   # a lettered rule of the same element
        for doc in everywhere:
            siblings = sorted(k for k in extracts[doc.key].rules
                              if k.startswith(f"{profile}.{suffix}."))
            if siblings:
                hit = extracts[doc.key].rules[siblings[0]]
                return {"doc": doc.key, "precision": "element", "section": hit["section"],
                        "page": hit["page"], "title": element}

    # A rule this validator adds under one of the general chapters, such as
    # Algemeen.LegeElementen: the chapter is the closest the documents come to stating it.
    chapter = suffix.split(".")[0]
    for doc in everywhere:
        if (hit := extracts[doc.key].headings.get(chapter)):
            return {"doc": doc.key, "precision": "chapter", "section": hit[0], "page": hit[1],
                    "title": chapter}

    fallback = own[0] if own else general[0]
    return {"doc": fallback.key, "precision": "document"}


def known_rules() -> list[str]:
    """Every rule id the validator can report that a BISON document could state.

    The NeTEx layer is left out: those rules come from the deprecation notes in the NeTEx schema,
    which no BISON specification states, so indexing them would point the reader at a paragraph
    that says nothing about them.
    """
    sys.path.insert(0, str(ROOT))
    from netex_nl_validator.rules import NETEX, RULES    # noqa: PLC0415
    return sorted({f"{profile}.{r.suffix}" for r in RULES if r.source != NETEX
                   for profile in r.profiles})


def main() -> int:
    index = build()
    OUT.write_text(json.dumps(index, indent=1, ensure_ascii=False, sort_keys=True) + "\n",
                   encoding="utf-8")
    for version, rules in sorted(index["rules"].items()):
        by_precision: dict[str, int] = {}
        for entry in rules.values():
            by_precision[entry["precision"]] = by_precision.get(entry["precision"], 0) + 1
        print(f"{version}: {len(rules)} rules " +
              ", ".join(f"{n} {p}" for p, n in sorted(by_precision.items(), key=lambda kv: -kv[1])))
    print(f"wrote {OUT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
