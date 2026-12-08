"""Render validation results as a small static site.

`build()` merges one or more JSON payloads as written by `--json`, so several passes over the same
corpus -- say the profile schema over everything and the official NeTEx schema over the production
files -- become one report. `write_site()` writes an index that scores every data owner, plus one
page per document in a `d/` subfolder holding all of that document's findings, and one page per
finding class in `f/` listing every file that finding fires in. The index aggregates per finding,
and that aggregate links through to `f/`, so a finding class is a way into the affected files and
from there into the finding on each file's own page. Every document links back to its source on
data.ndovloket.nl.
"""

from __future__ import annotations

import hashlib
import html
import json
import math
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from . import specindex
from .loader import data_owner

# What the E and W badges stand for, shown on hover.
SEVERITY = {"error": "Fout", "warning": "Waarschuwing"}

NDOV_BASE = "https://data.ndovloket.nl/netex/"

# Deductions from a perfect 10. Each is capped so one bad dimension cannot hide the others, and
# all three are shown on the card so a score can be argued with.
DENSITY_WEIGHT, DENSITY_CAP = 1.6, 5.0      # errors per MB of XML, log-scaled
BREADTH_WEIGHT, BREADTH_CAP = 1.2, 3.0      # distinct error classes, log-scaled
IDENTITY_WEIGHT, IDENTITY_CAP = 0.7, 2.0    # ids naming more than one object, log-scaled

CENTRAL = {"BISON", "DOVA", "CHB"}          # central lists rather than an operator's own delivery

# Findings from the official CEN schema count towards the score like any other error: the NL
# profile is a subset of NeTEx 2.0, so a delivery that breaks the standard schema is broken, not
# merely different. (Against 1.1 that was not true -- privateCodes and FuelType arrived in 2.0 --
# and validating against the wrong version made every operator look equally bad.)
NETEX_PREFIX = "NeTEx "

_SLUG_RE = re.compile(r"[^a-z0-9]+")
MB = 1024 * 1024
DOC_DIR = "d"
FINDING_DIR = "f"
# How many of a finding's stored examples a document page prints inline. The rest are one click
# away on the finding class's own page, which lists every example that was kept, per file: a
# document page carries every class it fires, so printing fifty examples of each would bury it.
INLINE_SAMPLES = 3


def document_url(path: str) -> str | None:
    """The file's public URL on NDOV Loket, derived from its path in the local mirror."""
    local = path.split("!", 1)[0]
    parts = local.replace("\\", "/").split("/")
    if "data" not in parts:
        return None
    rel = "/".join(parts[parts.index("data") + 1:])
    return NDOV_BASE + rel if rel else None


def slug(text: str) -> str:
    """A short, unique page name: the operator folder and file name, plus a digest of the path.

    The digest keeps two documents of the same name in different folders apart, which a truncated
    path would not.
    """
    parts = [p for p in text.replace("\\", "/").split("/") if p][-2:]
    stem = _SLUG_RE.sub("-", "-".join(parts).lower()).strip("-")[:80]
    return f"{stem}-{hashlib.blake2b(text.encode(), digest_size=4).hexdigest()}"


def finding_slug(rule: str) -> str:
    """A page name and an anchor for one finding class.

    Schema messages are long and differ only deep inside -- two `Element 'x': ...` texts share
    their first eighty characters -- so a digest of the whole rule keeps them apart where the
    readable stem cannot.
    """
    stem = _SLUG_RE.sub("-", rule.lower()).strip("-")[:60]
    return f"{stem}-{hashlib.blake2b(rule.encode(), digest_size=4).hexdigest()}"


def finding_page(rule: str) -> str:
    """Where this finding class's own page lives, relative to the site root."""
    return f"{FINDING_DIR}/{finding_slug(rule)}.html"


@dataclass
class Document:
    name: str
    owner: str
    url: str | None
    size_bytes: int
    seconds: float
    profiles: list[str]
    declared_versions: list[str]
    location_system: str | None
    schemas: list[str] = field(default_factory=list)
    fatal: str | None = None
    results: list[dict] = field(default_factory=list)
    is_test: bool = False
    published: str | None = None    # when NDOV published it
    valid_from: str | None = None   # the delivery's own ValidBetween
    valid_to: str | None = None

    @property
    def short_name(self) -> str:
        return self.name.split("/")[-1]

    @property
    def page(self) -> str:
        return f"{DOC_DIR}/{slug(self.name)}.html"

    @property
    def errors(self) -> int:
        return sum(r["count"] for r in self.results if r["severity"] == "error") + (1 if self.fatal else 0)

    @property
    def warnings(self) -> int:
        return sum(r["count"] for r in self.results if r["severity"] == "warning")

    @property
    def findings(self) -> list[dict]:
        return sorted(self.results, key=lambda r: (r["severity"] != "error", -r["count"]))

    @property
    def anchor(self) -> str:
        """This document's anchor on a finding class's page, where its examples are listed."""
        return slug(self.name)

    def samples_of(self, rule: str) -> list[dict]:
        """Every example of this finding that the validation kept for this document."""
        for r in self.results:
            if r["rule"] == rule:
                return r.get("samples", []) or []
        return []


@dataclass
class Score:
    value: float
    density: float
    density_penalty: float
    classes: int
    breadth_penalty: float
    conflicts: int
    identity_penalty: float

    @property
    def grade(self) -> str:
        return "good" if self.value >= 8 else "warning" if self.value >= 5 else "critical"


@dataclass
class Owner:
    code: str
    documents: list[Document] = field(default_factory=list)
    conflicts: int = 0          # ids this owner publishes for more than one object
    track_ids: bool = False     # whether this run checked ids across documents at all

    @property
    def central(self) -> bool:
        return self.code in CENTRAL

    @property
    def scored(self) -> list[Document]:
        """Documents the score is based on: current deliveries, not NDOV's test archive."""
        current = [d for d in self.documents if not d.is_test]
        return current or self.documents

    @property
    def only_test(self) -> bool:
        return all(d.is_test for d in self.documents)

    @property
    def size_bytes(self) -> int:
        return sum(d.size_bytes for d in self.scored)

    @property
    def errors(self) -> int:
        return sum(d.errors for d in self.scored)

    @property
    def netex_checked(self) -> list[Document]:
        """Documents actually validated against the CEN schema; the largest are skipped on time."""
        return [d for d in self.scored if any(s.startswith(NETEX_PREFIX) for s in d.schemas)]

    @property
    def netex_errors(self) -> int:
        return sum(r["count"] for d in self.scored for r in d.results
                   if r["severity"] == "error" and r["rule"].startswith(NETEX_PREFIX))

    @property
    def warnings(self) -> int:
        return sum(d.warnings for d in self.scored)

    @property
    def error_classes(self) -> set[str]:
        return {r["rule"] for d in self.scored for r in d.results if r["severity"] == "error"}

    def score(self) -> Score:
        per_mb = self.errors / max(self.size_bytes / MB, 0.001)
        density = min(DENSITY_CAP, DENSITY_WEIGHT * math.log10(1 + per_mb))
        breadth = min(BREADTH_CAP, BREADTH_WEIGHT * math.log10(1 + len(self.error_classes)))
        identity = min(IDENTITY_CAP, IDENTITY_WEIGHT * math.log10(1 + self.conflicts))
        return Score(round(max(0.0, 10 - density - breadth - identity), 1), per_mb, density,
                     len(self.error_classes), breadth, self.conflicts, identity)


@dataclass
class Finding:
    """One finding class across the corpus, and every document it fires in.

    The documents are kept, not just counted, so the aggregate per finding is a way into the
    files it affects rather than a dead end: each class gets its own page under `f/`.
    """

    rule: str
    severity: str
    source: str
    documents: list[tuple[Document, int]] = field(default_factory=list)

    @property
    def files(self) -> int:
        return len(self.documents)

    @property
    def count(self) -> int:
        return sum(n for _, n in self.documents)

    @property
    def label(self) -> str:
        return _rule_label(self.rule)

    @property
    def page(self) -> str:
        return finding_page(self.rule)

    @property
    def anchor(self) -> str:
        return finding_slug(self.rule)

    @property
    def owners(self) -> list[str]:
        return sorted({doc.owner for doc, _ in self.documents})

    @property
    def worst(self) -> list[tuple[Document, int]]:
        """Current deliveries first, each the worst first; NDOV's test archive after them.

        The scores ignore the test archive, so a historical snapshot should not be the first file
        a reader is sent to look at.
        """
        return sorted(self.documents, key=lambda pair: (pair[0].is_test, -pair[1], pair[0].name))

    @property
    def occurrences(self) -> list[tuple[Document, int, list[dict]]]:
        """Each document, its total for this class, and every example kept for it.

        Worst first, like `worst`. The examples are what makes this page a list of findings rather
        than a list of files: `--samples` bounds how many of them a run keeps per file, so a class
        that fires a million times in one delivery is represented by its first N.
        """
        return [(doc, count, doc.samples_of(self.rule)) for doc, count in self.worst]

    @property
    def kept(self) -> int:
        """How many individual examples of this class the run kept, over all documents."""
        return sum(len(doc.samples_of(self.rule)) for doc, _ in self.documents)


@dataclass
class Corpus:
    documents: list[Document]
    owners: list[Owner]
    track_ids: bool                # whether this run checked ids across documents at all
    own_conflicts: list[dict]      # an id its own codespace uses for several objects
    ref_conflicts: list[dict]      # the same object delivered per partition, pointing at its own context
    copy_conflicts: list[dict]     # somebody's copy of another party's object differs from it
    rules: list[Finding]           # every finding class, with the documents it fires in
    elapsed: float

    @property
    def current(self) -> list[Document]:
        """Current deliveries: what operators publish today, excluding NDOV's test archive."""
        return [d for d in self.documents if not d.is_test]

    @property
    def archive(self) -> list[Document]:
        return [d for d in self.documents if d.is_test]

    @property
    def window(self) -> tuple[date, date] | None:
        """The span every swimlane is drawn against, so lanes compare across operators."""
        seen = [d for doc in self.documents
                for d in (_as_date(doc.published), _as_date(doc.valid_from), _as_date(doc.valid_to))
                if d is not None]
        if not seen:
            return None
        lo, hi = min(seen), max(seen)
        return (lo, hi) if hi > lo else (lo, lo + timedelta(days=1))

    @staticmethod
    def totals(docs: list[Document]) -> tuple[int, int, int, int]:
        return (len(docs), sum(d.size_bytes for d in docs), sum(d.errors for d in docs),
                sum(d.warnings for d in docs))


def build(payloads: list[dict], supersede: tuple[str, ...] = ()) -> Corpus:
    """Merge payloads. Rules whose id starts with a `supersede` prefix are taken from the first
    payload only, so a later, corrected run of one rule replaces an earlier one entirely."""
    docs: dict[str, Document] = {}
    for position, payload in enumerate(payloads):
        for raw in payload.get("documents", []):
            name = raw["file"]
            doc = docs.get(name)
            if doc is None:
                doc = docs[name] = Document(
                    name=name, owner=data_owner(Path(name.split("!", 1)[0])), url=document_url(name),
                    size_bytes=raw.get("size_bytes", 0), seconds=0.0,
                    profiles=raw.get("profiles", []), declared_versions=raw.get("declared_versions", []),
                    location_system=raw.get("location_system"), fatal=raw.get("fatal"),
                    is_test="/test/" in name.replace("\\", "/"),
                    published=raw.get("published"), valid_from=raw.get("valid_from"),
                    valid_to=raw.get("valid_to"))
            doc.seconds += raw.get("seconds", 0.0)
            for attr in ("published", "valid_from", "valid_to"):
                if getattr(doc, attr) is None and raw.get(attr):
                    setattr(doc, attr, raw[attr])
            for schema in raw.get("schemas", []):
                if schema not in doc.schemas:
                    doc.schemas.append(schema)
            known = {r["rule"] for r in doc.results}
            doc.results.extend(
                r for r in raw.get("results", [])
                if r["rule"] not in known
                and not (position and supersede and r["rule"].startswith(supersede)))

    conflicts: list[dict] = []
    by_codespace: dict[str, int] = {}
    track_ids = False
    elapsed = 0.0
    for payload in payloads:
        block = payload.get("global_id_conflicts")
        if block is not None:
            track_ids = True
        found = (block or {}).get("conflicts") or (block or {}).get("worst") or []
        if found:
            conflicts = found
            by_codespace = (block or {}).get("by_codespace", {})
        elapsed += payload.get("elapsed_seconds", 0.0)

    owners: dict[str, Owner] = {}
    for doc in docs.values():
        owners.setdefault(doc.owner, Owner(doc.owner)).documents.append(doc)
    for code, owner in owners.items():
        owner.conflicts = by_codespace.get(code, 0)
        owner.track_ids = track_ids

    per_rule: dict[tuple[str, str, str], Finding] = {}
    for doc in sorted(docs.values(), key=lambda d: d.name):
        for r in doc.results:
            key = (r["rule"], r["severity"], r.get("source", "profiel"))
            finding = per_rule.get(key)
            if finding is None:
                finding = per_rule[key] = Finding(rule=key[0], severity=key[1], source=key[2])
            finding.documents.append((doc, r["count"]))
    rules = sorted(per_rule.values(), key=lambda f: (-f.count, f.rule))

    return Corpus(documents=sorted(docs.values(), key=lambda d: d.name),
                  owners=sorted(owners.values(), key=lambda o: (-o.score().value, o.code)),
                  track_ids=track_ids,
                  own_conflicts=[c for c in conflicts if c.get("kind", "own") == "own"],
                  ref_conflicts=[c for c in conflicts if c.get("kind") == "refs"],
                  copy_conflicts=[c for c in conflicts if c.get("kind") == "copy"],
                  rules=rules, elapsed=elapsed)


# ---------------------------------------------------------------- rendering

def _size(n: int) -> str:
    if n >= 1024 ** 3:
        return f"{n / 1024 ** 3:.1f} GB"
    return f"{n / MB:.1f} MB" if n >= MB else f"{n / 1024:.0f} KB"


def _num(n: int) -> str:
    return f"{n:,}".replace(",", " ")


def _e(text: object) -> str:
    return html.escape(str(text), quote=True)


def _layer(rule: str, source: str = "profiel") -> str:
    """Which layer produced a finding: the schema, the profile's rules, or this validator's own.

    An OpenOV rule is one the BISON specifications do not state -- resolvable references, unique
    ids, empty elements -- so a reader can tell the profile's judgement from ours. A NeTEx rule is
    neither: it is what the NeTEx schema says about itself in its own documentation, which is where
    the deprecations come from -- the same standard the NeTEx 2.0 layer validates against, but its
    notes rather than its constraints.
    """
    if rule.startswith(("NeTEx ", "profiel ")):
        return rule.split(":", 1)[0]
    return {"openov": "OpenOV-regel", "netex": "NeTEx-regel"}.get(source, "profielregel")


def _rule_label(rule: str) -> str:
    return rule.split(": ", 1)[1] if rule.startswith(("NeTEx ", "profiel ")) and ": " in rule else rule


STYLE = """
/* Layout: an index that scores every data owner and links through to one page per document in d/.
   Palette keyed to Dutch transit signage (ink blue, rail green); status colours are reserved for
   scores and severities. */
:root {
  --bg: #f4f6f8; --surface: #ffffff; --surface-2: #eceff3; --line: #d4dae2;
  --ink: #141a21; --ink-2: #4a5663; --ink-3: #6f7c8b;
  --accent: #1d4e8f; --accent-soft: #e5ecf7;
  --good: #1a6b4a; --good-soft: #e2f0e9;
  /* Warning and error must differ for a reader who cannot tell red from amber: deepening the
     red to #7d1510 takes their separation under deuteranopia from ΔE 1.1 to 13.6, with 5.1:1 and
     10.6:1 contrast on white. The letter badges carry the rest. */
  --warn: #a35c00; --warn-soft: #fdeecd;
  --crit: #7d1510; --crit-soft: #f7e2e0;
  --mono: "IBM Plex Mono", ui-monospace, SFMono-Regular, Menlo, monospace;
  --sans: "IBM Plex Sans", system-ui, -apple-system, "Segoe UI", sans-serif;
}
@media (prefers-color-scheme: dark) {
  :root:not([data-theme="light"]) {
    --bg: #0f1419; --surface: #171e26; --surface-2: #1f2832; --line: #2c3845;
    --ink: #e8edf3; --ink-2: #a9b6c4; --ink-3: #7d8b9a;
    --accent: #78aaf0; --accent-soft: #1b2a3f;
    --good: #6cc49a; --good-soft: #13291f;
    --warn: #ffd166; --warn-soft: #332611;   /* ΔE 14.5 apart under deuteranopia */
    --crit: #e8655c; --crit-soft: #351512;
    color-scheme: dark;
  }
}
:root[data-theme="dark"] {
  --bg: #0f1419; --surface: #171e26; --surface-2: #1f2832; --line: #2c3845;
  --ink: #e8edf3; --ink-2: #a9b6c4; --ink-3: #7d8b9a;
  --accent: #78aaf0; --accent-soft: #1b2a3f;
  --good: #6cc49a; --good-soft: #13291f;
  --warn: #ffd166; --warn-soft: #332611;
  --crit: #e8655c; --crit-soft: #351512;
  color-scheme: dark;
}
body { background: var(--bg); color: var(--ink); font-family: var(--sans); line-height: 1.55; }
.wrap { max-width: 70rem; margin: 0 auto;
  padding-left: max(16px, env(safe-area-inset-left, 0px));
  padding-right: max(16px, env(safe-area-inset-right, 0px));
  padding-block: 2.25rem 4rem; }
h1 { font-family: var(--mono); font-size: clamp(1.35rem, 1rem + 1.4vw, 1.9rem); font-weight: 600;
     letter-spacing: -0.015em; margin: 0 0 .3rem; text-wrap: balance; overflow-wrap: anywhere; }
h2 { font-size: 1.1rem; font-weight: 600; margin: 2.4rem 0 .3rem; letter-spacing: -0.005em; }
h3 { font-size: .95rem; font-weight: 600; margin: 0; }
h3 a { text-decoration: none; }
p { margin: .3rem 0; color: var(--ink-2); max-width: 64ch; }
a { color: var(--accent); }
.meta { font-family: var(--mono); font-size: .74rem; color: var(--ink-3); text-transform: uppercase;
        letter-spacing: .06em; }
.facts { display: flex; flex-wrap: wrap; gap: 1.1rem 2.4rem; margin: 1.3rem 0 .5rem;
         padding-block: 1rem; border-block: 1px solid var(--line); }
.fact b { display: block; font-family: var(--mono); font-size: 1.3rem; font-weight: 600;
          font-variant-numeric: tabular-nums; letter-spacing: -0.02em; }
.fact span { font-size: .76rem; color: var(--ink-3); }
table { width: 100%; border-collapse: collapse; font-size: .84rem; }
.scroll { overflow-x: auto; }
th { text-align: left; font-size: .7rem; text-transform: uppercase; letter-spacing: .06em;
     color: var(--ink-3); font-weight: 600; padding: .45rem .6rem; border-bottom: 1px solid var(--line); }
td { padding: .45rem .6rem; border-bottom: 1px solid var(--line); vertical-align: top; }
td.n, th.n { text-align: right; font-family: var(--mono); font-variant-numeric: tabular-nums;
             white-space: nowrap; }
tbody tr:hover { background: var(--surface-2); }
.board { display: grid; gap: .55rem; margin-top: 1rem; }
.owner { background: var(--surface); border: 1px solid var(--line); border-radius: 10px;
         display: grid; grid-template-columns: 4.2rem 1fr; gap: 0 1rem; padding: .8rem 1rem;
         align-items: center; position: relative; transition: background .12s, border-color .12s; }
/* The whole card is the click target: the heading's link is stretched over it, so it stays a real
   link for the keyboard, for middle-click and for "copy link", and the card follows its focus. */
.owner h3 a::after { content: ""; position: absolute; inset: 0; border-radius: inherit; }
.owner:hover { background: var(--surface-2); border-color: var(--accent); }
.owner:focus-within { outline: 2px solid var(--accent); outline-offset: 1px; }
.owner:focus-within h3 a { outline: none; }
.score { font-family: var(--mono); font-size: 1.6rem; font-weight: 600; font-variant-numeric: tabular-nums;
         text-align: center; border-radius: 8px; padding: .25rem 0; letter-spacing: -0.03em; }
.score small { display: block; font-size: .58rem; font-weight: 400; letter-spacing: .08em;
               text-transform: uppercase; opacity: .75; }
.score.good { background: var(--good-soft); color: var(--good); }
.score.warning { background: var(--warn-soft); color: var(--warn); }
.score.critical { background: var(--crit-soft); color: var(--crit); }
.owner-head { display: flex; flex-wrap: wrap; align-items: baseline; gap: .4rem .8rem; min-width: 0; }
.owner-head .sub { font-size: .76rem; color: var(--ink-3); font-family: var(--mono); }
.bars { display: grid; gap: .22rem; margin-top: .45rem; }
.bar { display: grid; grid-template-columns: 7.5rem 1fr 3rem; gap: .5rem; align-items: center;
       font-size: .71rem; color: var(--ink-2); }
.bar .track { height: 6px; background: var(--surface-2); border-radius: 3px; overflow: hidden; }
.bar .fill { height: 100%; border-radius: 3px; background: var(--accent); }
.bar .fill.warning { background: var(--warn); }
.bar .fill.critical { background: var(--crit); }
.bar .val { font-family: var(--mono); font-variant-numeric: tabular-nums; text-align: right;
            color: var(--ink-3); }
td.file { overflow-wrap: anywhere; }
.chip { font-family: var(--mono); font-size: .67rem; padding: .1rem .4rem; border-radius: 4px;
        background: var(--surface-2); color: var(--ink-2); white-space: nowrap; }
.chip.err { background: var(--crit-soft); color: var(--crit); }
.chip.ok { background: var(--good-soft); color: var(--good); }
/* Severity is never colour alone: each count carries its letter, in a filled badge for an error
   and an outlined one for a warning, so the two differ in shape as well as in hue. */
.sev { font-family: var(--mono); font-size: .7rem; font-weight: 600; white-space: nowrap; }
.sev[title] { cursor: help; }
.sev b { display: inline-block; min-width: 1.1em; margin-right: .25em; padding: 0 .18em;
         border-radius: 3px; text-align: center; font-weight: 700; }
.sev.error { color: var(--crit); }
.sev.error b { background: var(--crit); color: var(--surface); }
.sev.warning { color: var(--warn); }
.sev.warning b { border: 1px solid var(--warn); background: transparent; }
.msg { font-family: var(--mono); font-size: .71rem; color: var(--ink-3); display: block;
       margin-top: .2rem; overflow-wrap: anywhere; }
.msg i { font-style: normal; color: var(--ink-2); }
.beta { display: flex; align-items: center; gap: .55rem; max-width: none; margin: 0 0 1.1rem;
        padding: .5rem .8rem; border-radius: 8px; background: var(--warn-soft); font-size: .8rem;
        color: var(--ink-2); }
.beta b { font-family: var(--mono); font-size: .66rem; font-weight: 600; letter-spacing: .08em;
          color: var(--warn); border: 1px solid currentColor; border-radius: 4px;
          padding: .05rem .34rem; }
td.lane { width: 15rem; min-width: 11rem; vertical-align: middle; }
th.lane-head { font-family: var(--mono); text-transform: none; letter-spacing: 0; white-space: nowrap; }
.track { position: relative; display: block; height: 9px; border-radius: 5px;
         background: var(--surface-2); }
.track .span { position: absolute; top: 0; height: 100%; border-radius: 5px;
               background: var(--accent); opacity: .55; }
.track .pub { position: absolute; top: -2px; width: 2px; height: 13px; border-radius: 1px;
              background: var(--ink-2); }
.track .pub.late { background: var(--crit); width: 3px; }
table.lane-only { margin: .35rem 0 .2rem; }
table.lane-only td { border: 0; padding: 0; width: 100%; }
.legend { display: inline-block; vertical-align: middle; border-radius: 3px; }
.legend.span { width: 1.6rem; height: 8px; background: var(--accent); opacity: .55; }
.legend.pub { width: 2px; height: 11px; background: var(--ink-2); }
.legend.pub.late { background: var(--crit); width: 3px; }
.rule { overflow-wrap: anywhere; }
/* The occurrence list on a finding class's page is grouped per file. A group's own row is a
   header row, but it names a file rather than a column, so it reads as a heading: mixed case,
   full size, and a tint that separates one file's findings from the next. */
tr.group th { font-family: var(--mono); font-size: .8rem; color: var(--ink); background: var(--surface-2);
              text-transform: none; letter-spacing: 0; padding-top: .7rem; overflow-wrap: anywhere; }
tr.group th .meta { text-transform: none; letter-spacing: 0; font-size: .72rem; }
tr.group:target th { background: var(--accent-soft); box-shadow: inset 3px 0 0 var(--accent); }
/* A row arrived at from a finding's page is the one the reader was sent to: mark it, and keep it
   off the very top edge so the table header stays visible above it. */
tr[id] { scroll-margin-top: 4rem; }
tr:target { background: var(--accent-soft); box-shadow: inset 3px 0 0 var(--accent); }
.where { font-family: var(--mono); font-size: .68rem; color: var(--ink-3); white-space: nowrap; }
.note { background: var(--accent-soft); border-radius: 10px; padding: .9rem 1.1rem; margin-top: 1rem;
        font-size: .82rem; }
.filter { width: 100%; max-width: 30rem; margin-top: .6rem; padding: .5rem .7rem; font: inherit;
          font-size: .85rem; color: var(--ink); background: var(--surface);
          border: 1px solid var(--line); border-radius: 8px; }
.filter:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }
.back { display: inline-block; margin-bottom: .5rem; font-size: .8rem; }
footer { margin-top: 3rem; padding-top: 1rem; border-top: 1px solid var(--line);
         font-size: .78rem; color: var(--ink-3); }
"""

# The rules are still being checked against the specifications and against what operators
# actually publish, so every page says so rather than reading as a verdict.
BETA = ('<p class="beta"><b>BETA</b> <span>Deze tool wordt nog gevalideerd</span></p>')

# A group whose own heading row (`tr.group`) matches the query keeps all of its rows: on a finding
# class's page the heading names the file and the rows under it are that file's findings, so
# filtering on a file has to mean "this file's findings", not "the rows that repeat its name".
FILTER_SCRIPT = """
<script>
  var box = document.querySelector(".filter");
  if (box) {
    var rows = Array.prototype.slice.call(document.querySelectorAll("tr[data-search]"));
    var groups = Array.prototype.slice.call(document.querySelectorAll("[data-group]"));
    var owner = new Map();
    rows.forEach(function (row) {
      var group = row.closest("[data-group]");
      if (group) { owner.set(row, group); }
    });
    box.addEventListener("input", function () {
      var q = box.value.trim().toLowerCase();
      var whole = new Set();
      groups.forEach(function (group) {
        var head = group.querySelector("tr.group[data-search]");
        if (q !== "" && head && head.dataset.search.indexOf(q) !== -1) { whole.add(group); }
      });
      rows.forEach(function (row) {
        row.hidden = q !== "" && !whole.has(owner.get(row))
                     && row.dataset.search.indexOf(q) === -1;
      });
      groups.forEach(function (group) {
        var visible = whole.has(group)
          || Array.prototype.slice.call(group.querySelectorAll("tr[data-search]"))
               .some(function (row) { return !row.hidden; });
        group.hidden = q !== "" && !visible;
      });
    });
  }
</script>
"""


def _head(title: str, stylesheet: str) -> str:
    """A complete document head: these pages are served as files, not embedded in anything.

    The charset has to be declared in the first bytes -- the pages are Dutch, full of é, ×, − and
    ·, and a server that sends text/html without a charset leaves the browser guessing Latin-1 --
    so it comes before <title>, which also carries accented text.
    """
    return ('<!doctype html>\n<html lang="nl">\n<head>\n'
            '<meta charset="utf-8">\n'
            f"<title>{_e(title)}</title>\n"
            '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
            '<link rel="stylesheet" href="https://fonts.googleapis.com/css2?'
            'family=IBM+Plex+Mono:wght@400;600&family=IBM+Plex+Sans:wght@400;600&display=swap">\n'
            f'<link rel="stylesheet" href="{_e(stylesheet)}">\n'
            '</head>\n<body>\n')


TAIL = "\n</body>\n</html>\n"


def _rule_cell(rule: str, declared: str | None, extra: str = "") -> str:
    """A finding's rule id, linked to the specification text that states it.

    The link is resolved for the profile version the delivery declares, because the documents
    differ: 9.4.0 prints the rule ids and so resolves to an exact section and page, while 9.3.0
    states its rules as numbered prose and resolves to the document or its paragraph.
    """
    label = _e(_rule_label(rule))
    link = specindex.lookup(rule, declared)
    if link is None:
        return label + extra
    where = f' <span class="where">{_e(link.where)}</span>' if link.where else ""
    also = ""
    if link.precision == "document":
        # 9.3.0 does not number its rules, so point at the version that does as well: the same
        # rule, named and sectioned, which is usually the quickest way to read it.
        newest = specindex.lookup(rule, max(specindex.versions(), default=None))
        if newest is not None and newest.precision != "document":
            section = f"§{newest.section}" if newest.section else f"p. {newest.page}"
            also = (f' <a class="where" href="{_e(newest.url)}" rel="noreferrer" '
                    f'title="{_e(newest.tooltip)}">ook {_e(newest.version)} '
                    f'{_e(section)}</a>')
    return (f'<a href="{_e(link.url)}" rel="noreferrer" '
            f'title="{_e(link.tooltip)}">{label}</a>{where}{also}{extra}')


def _bar(label: str, penalty: float, cap: float, grade: str) -> str:
    pct = 0 if cap == 0 else min(100, round(penalty / cap * 100))
    return (f'<div class="bar"><span>{_e(label)}</span>'
            f'<span class="track"><span class="fill {grade}" style="width:{pct}%"></span></span>'
            f'<span class="val">−{penalty:.1f}</span></div>')


def _cen(owner: Owner) -> str:
    """How the owner fares against the official CEN schema, or that it was not checked."""
    checked = len(owner.netex_checked)
    if not checked:
        return "niet tegen CEN gecontroleerd (te groot)"
    skipped = len(owner.scored) - checked
    tail = f" ({skipped} te groot)" if skipped else ""
    return f"{_num(owner.netex_errors)} CEN-afwijkingen{tail}"


def _owner_card(owner: Owner) -> str:
    s = owner.score()
    docs = len(owner.scored)
    extra = len(owner.documents) - docs
    tags = []
    if owner.central:
        tags.append('<span class="chip">centrale lijsten</span>')
    if owner.only_test:
        tags.append('<span class="chip">alleen testmap</span>')
    elif extra:
        tags.append(f'<span class="chip">+{extra} in testmap</span>')
    bars = (_bar("foutdichtheid", s.density_penalty, DENSITY_CAP, s.grade)
            + _bar("soorten fouten", s.breadth_penalty, BREADTH_CAP, s.grade)
            + (_bar("id-botsingen", s.identity_penalty, IDENTITY_CAP, s.grade)
               if owner.track_ids else ""))
    return (f'<div class="owner"><div class="score {s.grade}">{s.value:.1f}<small>/ 10</small></div><div>'
            f'<div class="owner-head"><h3><a href="#{_e(slug(owner.code))}">{_e(owner.code)}</a></h3>'
            f'{"".join(tags)}<span class="sub">{docs} bestand{"en" if docs != 1 else ""} · '
            f'{_size(owner.size_bytes)} · {_num(owner.errors)} fouten ({s.density:.0f}/MB) · '
            f'{s.classes} soorten · '
            + (f'{_num(s.conflicts)} id-botsingen · ' if owner.track_ids else "")
            + f'{_num(owner.warnings)} waarschuwingen · {_cen(owner)}</span></div>'
            f'<div class="bars">{bars}</div></div></div>')


def _as_date(value: str | None) -> date | None:
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        return None


def _nl(d: date | None) -> str:
    return d.strftime("%d-%m-%Y") if d else "onbekend"


def _lane(doc: Document, window: tuple[date, date] | None) -> str:
    """One file's swimlane: the bar is its own ValidBetween, the mark is when NDOV published it.

    Every lane shares the corpus window, so a delivery that runs out next week is visibly shorter
    than one that runs to next summer, and a file published long after it took effect shows its
    mark sitting inside the bar instead of before it.
    """
    if window is None:
        return ""
    lo, hi = window
    span = (hi - lo).days or 1

    def at(d: date) -> float:
        return max(0.0, min(100.0, (d - lo).days / span * 100))

    start, end, pub = _as_date(doc.valid_from), _as_date(doc.valid_to), _as_date(doc.published)
    parts = []
    if start and end:
        left = at(start)
        parts.append(f'<span class="span" style="left:{left:.2f}%;'
                     f'width:{max(at(end) - left, 0.6):.2f}%"></span>')
    if pub:
        # Same test as CompositeFrame.ValidBetween.A: published on the day it takes effect is
        # already too late, so the mark turns red exactly when the rule warns.
        late = start is not None and pub >= start
        parts.append(f'<span class="pub{" late" if late else ""}" style="left:{at(pub):.2f}%"></span>')
    if not parts:
        return '<td class="lane"></td>'
    title = (f"geldig {_nl(start)} t/m {_nl(end)} · gepubliceerd {_nl(pub)}"
             if start or end else f"gepubliceerd {_nl(pub)}")
    return f'<td class="lane"><span class="track" title="{_e(title)}">{"".join(parts)}</span></td>'


def _doc_row(doc: Document, window: tuple[date, date] | None = None) -> str:
    search = _e(" ".join([doc.owner, doc.name, *(r["rule"] for r in doc.results)]).lower())
    state = "err" if doc.errors or doc.fatal else "ok"
    chips = "".join(f'<span class="chip">{_e(c)}</span>' for c in
                    [*doc.declared_versions, *( [doc.location_system] if doc.location_system else [])])
    return (f'<tr data-search="{search}"><td class="file">'
            f'<a href="{_e(doc.page)}">{_e(doc.short_name)}</a> {chips}</td>'
            f'<td class="n">{_size(doc.size_bytes)}</td>'
            f'<td class="n"><span class="chip {state}">{_num(doc.errors)}</span></td>'
            f'<td class="n">{_num(doc.warnings)}</td>'
            f'<td class="n">{_num(len(doc.results))}</td>'
            + _lane(doc, window) + "</tr>")


def _files_hint(finding: Finding) -> str:
    """The tooltip on the documents count: how many files, and whose."""
    owners = finding.owners
    whose = ", ".join(owners[:6]) + (" …" if len(owners) > 6 else "")
    return (f"{_num(finding.files)} document{'en' if finding.files != 1 else ''} "
            f"van {len(owners)} organisatie{'s' if len(owners) != 1 else ''}: {whose}")


def _sample_of(doc: Document, rule: str) -> str:
    """The first stored example of this finding in this document, as one rendered line.

    Reads like the samples on the document's own page -- message, then the line number in the XML
    -- so the two pages do not describe the same finding in two different ways.
    """
    for r in doc.results:
        if r["rule"] != rule:
            continue
        for sample in r.get("samples", []):
            line = f' <i>regel {_num(sample["line"])}</i>' if sample.get("line") else ""
            return f'<span class="msg">{_e(sample.get("message", ""))}{line}</span>'
        return ""
    return ""


def _conflict_rows(conflicts: list[dict], with_owners: bool = False) -> str:
    rows = []
    for c in conflicts:
        owners = f'<td class="meta">{_e(", ".join(c.get("owners", [])))}</td>' if with_owners else ""
        rows.append(f'<tr><td class="rule"><code>{_e(c["id"])}</code></td>'
                    f'<td class="n">{c["objects"]}</td>{owners}'
                    f'<td class="rule meta">{_e(", ".join(c.get("deliveries", [])))}</td></tr>')
    return "".join(rows)


def _id_sections(corpus: Corpus) -> str:
    """The cross-document id sections, for a run that checked ids. See Corpus.track_ids."""
    return f'''
  <h2>Id's die meer dan één object benoemen <span class="meta">{_num(len(corpus.own_conflicts))}</span></h2>
  <p>Een NeTEx-id hoort één object te identificeren. Deze id's worden door hun eigen codespace voor
  inhoudelijk verschillende objecten gebruikt — vergeleken is de nieuwste levering van elke
  partitie. Objecten die alleen in hun verwijzingen verschillen staan hieronder apart.</p>
  <div class="scroll"><table>
    <thead><tr><th>id</th><th class="n">objecten</th><th>partities</th></tr></thead>
    <tbody>{_conflict_rows(corpus.own_conflicts) or '<tr><td colspan="3">Geen.</td></tr>'}</tbody>
  </table></div>

  <h2>Hetzelfde object, partitie-eigen verwijzingen
    <span class="meta">{_num(len(corpus.ref_conflicts))}</span></h2>
  <p>Dezelfde lijn in twee partities geleverd: identieke inhoud — zelfde afstand, zelfde geometrie —
  maar verwijzend naar de objecten van de eigen partitie, bijvoorbeeld een RouteLink die in de ene
  levering naar OperationalContext <code>bus</code> en in de andere naar <code>bus-nightBus</code>
  wijst. Hetzelfde object dus, geen id-hergebruik, en ze tellen niet mee in de score.</p>
  <div class="scroll"><table>
    <thead><tr><th>id</th><th class="n">varianten</th><th>partities</th></tr></thead>
    <tbody>{_conflict_rows(corpus.ref_conflicts) or '<tr><td colspan="3">Geen.</td></tr>'}</tbody>
  </table></div>

  <h2>Afwijkende kopieën van andermans objecten
    <span class="meta">{_num(len(corpus.copy_conflicts))}</span></h2>
  <p>Het profiel staat toe dat een levering centraal beheerde objecten meelevert (§12.1). Deze
  objecten zijn door een andere partij gekopieerd en wijken inhoudelijk af van het origineel —
  bijvoorbeeld een ingekorte DOVA-tariefzone in de levering van een vervoerder. Geen
  id-hergebruik, en ze tellen niet mee in de score.</p>
  <div class="scroll"><table>
    <thead><tr><th>id</th><th class="n">versies</th><th>partijen</th><th>partities</th></tr></thead>
    <tbody>{_conflict_rows(corpus.copy_conflicts, with_owners=True)
            or '<tr><td colspan="4">Geen.</td></tr>'}</tbody>
  </table></div>
'''


def render_index(corpus: Corpus, stylesheet: str = "style.css") -> str:
    generated = datetime.now(timezone.utc).strftime("%d-%m-%Y %H:%M UTC")
    # This table spans deliveries on different profile versions, so it links to the newest
    # documented one; a document's own page links to the version that document declares.
    newest = max(specindex.versions(), default=None)
    rule_rows = "".join(
        f'<tr><td class="n"><span class="sev {_e(f.severity)}" title="{_e(SEVERITY[f.severity])}">'
        f'<b>{"E" if f.severity == "error" else "W"}</b></span></td>'
        f'<td class="rule">{_rule_cell(f.rule, newest)}</td>'
        f'<td class="meta">{_e(_layer(f.rule, f.source))}</td>'
        f'<td class="n"><a href="{_e(f.page)}" title="{_e(_files_hint(f))}">{_num(f.files)}</a></td>'
        f'<td class="n">{_num(f.count)}</td></tr>'
        for f in corpus.rules)
    window = corpus.window
    owner_tables = "".join(
        f'<section data-group id="{_e(slug(o.code))}"><h2>{_e(o.code)} '
        f'<span class="meta">score {o.score().value:.1f} · {len(o.documents)} '
        f'document{"en" if len(o.documents) != 1 else ""}</span></h2>'
        '<div class="scroll"><table><thead><tr><th>bestand</th><th class="n">omvang</th>'
        '<th class="n">fouten</th><th class="n">waarsch.</th><th class="n">klassen</th>'
        + (f'<th class="lane-head">{_e(_nl(window[0]))} — {_e(_nl(window[1]))}</th>'
           if window else "")
        + '</tr></thead><tbody>'
        + "".join(_doc_row(d, window) for d in sorted(o.documents, key=lambda d: -d.errors))
        + "</tbody></table></div></section>"
        for o in corpus.owners)
    schemas = sorted({s for d in corpus.documents for s in d.schemas})
    versions = sorted({v for d in corpus.documents for v in d.declared_versions})
    docs, size, errors, warnings = corpus.totals(corpus.current)
    a_docs, a_size, a_errors, _ = corpus.totals(corpus.archive)
    failing = sum(1 for d in corpus.current if d.errors)
    archive_line = (f'<p class="meta">daarnaast {_num(a_docs)} historische snapshots in de testmap '
                    f'van NDOV ({_size(a_size)}, {_num(a_errors)} fouten), buiten de cijfers '
                    f'hierboven en buiten de scores</p>' if a_docs else "")

    if corpus.track_ids:
        id_fact = (f'<div class="fact"><b>{_num(len(corpus.own_conflicts))}</b>'
                   f"<span>id's voor meer dan één object</span></div>")
        id_sections = _id_sections(corpus)
        score_explained = (
            "Begint op 10, met aftrek voor foutdichtheid (fouten per MB), het aantal "
            "verschillende soorten fouten en id's die meer dan één object benoemen — alle drie "
            "logaritmisch, met een maximum van −5, −3 en −2.")
    else:
        id_fact = id_sections = ""
        score_explained = (
            "Begint op 10, met aftrek voor foutdichtheid (fouten per MB) en het aantal "
            "verschillende soorten fouten — beide logaritmisch, met een maximum van −5 en −3.")

    return _head("NeTEx-NL datakwaliteit", stylesheet) + f"""<div class="wrap">
  {BETA}
  <p class="meta">NDOV Loket · gegenereerd {generated}</p>
  <h1>NeTEx-NL datakwaliteit</h1>
  <p>Alle NeTEx-leveringen op data.ndovloket.nl, gevalideerd tegen het officiële CEN NeTEx-schema,
  het NL-profielschema van de gedeclareerde profielversie, en de profielregels uit de
  BISON-specificaties.</p>

  <div class="facts">
    <div class="fact"><b>{_num(docs)}</b><span>huidige leveringen</span></div>
    <div class="fact"><b>{_size(size)}</b><span>XML gevalideerd</span></div>
    <div class="fact"><b>{_num(errors)}</b><span>fouten</span></div>
    <div class="fact"><b>{_num(warnings)}</b><span>waarschuwingen</span></div>
    {id_fact}
    <div class="fact"><b>{failing}</b><span>leveringen met fouten</span></div>
  </div>
  {archive_line}

  <h2>Score per organisatie</h2>
  <p>{score_explained} Waarschuwingen tellen niet mee: dat zijn conventies en versieverschillen.
  De score gaat over de huidige leveringen; de historische snapshots in de testmap van NDOV staan
  er los van.</p>
  <div class="board">{"".join(_owner_card(o) for o in corpus.owners)}</div>

  <h2>Alle bevindingsklassen <span class="meta">{_num(len(corpus.rules))}</span></h2>
  <p>Elke regel en schemamelding die ergens in het corpus afgaat, met het aantal documenten waarin
  die voorkomt en het totale aantal keren. Elke regel linkt naar de paragraaf in de
  BISON-specificatie die hem stelt — hier die van profielversie {newest or "?"}; op de pagina van
  een document naar de versie die dat document declareert. Het aantal in de kolom
  <em>documenten</em> is een link: die opent de lijst met de bestanden waarin die bevinding
  afgaat, elk met het aantal keren en een doorklik naar de bevinding op de pagina van dat bestand. De kolom <em>laag</em> zegt wie de regel
  stelt: <b>profielregel</b> het NL-profiel zelf, <b>OpenOV-regel</b> een controle die deze tool
  toevoegt waar de specificatie zwijgt (resolvebare verwijzingen, unieke id's, lege elementen),
  <b>NeTEx-regel</b> wat het NeTEx-schema in zijn eigen documentatie verouderd verklaart, en
  <b>NeTEx 2.0</b> datzelfde schema als schema: zijn structuur en sleutels.</p>
  <div class="scroll"><table>
    <thead><tr><th class="n"></th><th>bevinding</th><th>laag</th><th class="n">documenten</th>
    <th class="n">aantal</th></tr></thead>
    <tbody>{rule_rows}</tbody>
  </table></div>

  {id_sections}

  <h2>Documenten per organisatie</h2>
  <p>Elk bestand heeft een eigen pagina met al zijn bevindingen en een link naar het origineel op
  NDOV Loket. De balk rechts is de geldigheid van de levering — <span class="legend span"></span>
  van FromDate tot ToDate — met de publicatiedatum erbij:
  <span class="legend pub"></span> vooraf gepubliceerd,
  <span class="legend pub late"></span> pas op of na de ingangsdatum. Alle balken delen dezelfde tijdschaal.</p>
  <input class="filter" type="search" placeholder="Filter op bestand, organisatie of regel…"
         autocomplete="off" aria-label="Filter documenten">
  {owner_tables}

  <div class="note"><b>Gevalideerd tegen:</b> {_e(", ".join(schemas) or "geen schema")} ·
  <b>gedeclareerde profielversies:</b> {_e(", ".join(versions) or "onbekend")}. Waar een levering
  profielversie 9.3.0 declareert gelden de regels van 9.3.0: coördinaten in Rijksdriehoek
  (EPSG:28992) zijn daar correct, vanaf 9.4.0 niet meer.</div>

  <footer>netex-nl-validator · validatietijd {corpus.elapsed / 60:.0f} min</footer>
</div>
{FILTER_SCRIPT}{TAIL}"""


def _occurrence_rows(finding: Finding) -> str:
    """Every example this run kept of one finding class, grouped per document, worst first.

    One group per file, anchored on that file's slug, so a document page can link straight to its
    own examples. The counts above the table are complete; these are the examples `--samples`
    kept, and each group says how many of its total it stands for.
    """
    groups = []
    for doc, count, samples in finding.occurrences:
        if not samples:
            continue
        search = _e(f"{doc.owner} {doc.short_name}".lower())
        kept = (f"de eerste {_num(len(samples))} van {_num(count)}"
                if len(samples) < count else f"alle {_num(count)}")
        rows = "".join(
            f'<tr data-search="{_e((s.get("id") or "").lower())}">'
            f'<td class="n">{_num(s["line"]) if s.get("line") else ""}</td>'
            f'<td class="rule">{_e(s.get("id") or "")}</td>'
            f'<td><span class="msg">{_e(s.get("message", ""))}</span></td></tr>'
            for s in samples)
        groups.append(
            '<tbody data-group>'
            f'<tr class="group" id="{_e(doc.anchor)}" data-search="{search}">'
            f'<th colspan="3"><a href="../{_e(doc.page)}#{_e(finding.anchor)}">'
            f'{_e(doc.short_name)}</a> <span class="meta">{_e(doc.owner)} · '
            f'{kept} voorkomens</span></th></tr>'
            f'{rows}</tbody>')
    return "".join(groups)


def _occurrence_section(finding: Finding) -> str:
    """The list of individual findings, or a line saying why there is none."""
    groups = _occurrence_rows(finding)
    if not groups:
        return ('<h2 id="voorkomens">Alle voorkomens</h2>\n'
                '  <p>Deze run bewaarde geen voorbeelden van deze bevinding.</p>')
    total = finding.kept
    complete = total >= finding.count
    bound = ("Alle voorkomens staan hieronder." if complete else
             f"Hieronder staan de {_num(total)} voorbeelden die deze run bewaarde, per bestand de "
             f"eerste; de aantallen hierboven en per bestand zijn volledig.")
    return f'''<h2 id="voorkomens">Alle voorkomens</h2>
  <p>Elk voorkomen met het regelnummer in de XML, het element-id en de melding.
  {bound} Het filter hierboven werkt ook op deze lijst, op bestand, organisatie of element-id.</p>
  <div class="scroll"><table>
    <thead><tr><th class="n">regel</th><th>element-id</th><th>melding</th></tr></thead>
    {groups}
  </table></div>'''


def render_finding(finding: Finding, stylesheet: str = "../style.css",
                   index: str = "../index.html") -> str:
    """One finding class's own page: every document it fires in, worst first, then every
    individual occurrence the run kept.

    The index aggregates per finding, and this is the way back out of that aggregate into the
    findings themselves: the first table is the files, with a link into each file's own page, and
    the second is every example that was kept, grouped per file with its line numbers and ids.
    """
    newest = max(specindex.versions(), default=None)
    rows = "".join(
        f'<tr data-search="{_e(f"{doc.owner} {doc.short_name}".lower())}">'
        f'<td class="meta">{_e(doc.owner)}</td>'
        f'<td class="file"><a href="../{_e(doc.page)}#{_e(finding.anchor)}">'
        f'{_e(doc.short_name)}</a>'
        + (' <span class="chip">testmap</span>' if doc.is_test else "")
        + (f' <a class="where" href="#{_e(doc.anchor)}">voorkomens</a>'
           if doc.samples_of(finding.rule) else "")
        + _sample_of(doc, finding.rule)
        + f'</td><td class="n">{_size(doc.size_bytes)}</td>'
          f'<td class="n">{_num(count)}×</td></tr>'
        for doc, count in finding.worst)
    severity = SEVERITY[finding.severity]
    return _head(f"{finding.label} · NeTEx-NL", stylesheet) + f"""<div class="wrap">
  {BETA}
  <a class="back" href="{_e(index)}">← alle bevindingsklassen</a>
  <p class="meta">{_e(severity)} · {_e(_layer(finding.rule, finding.source))}</p>
  <h1>{_e(finding.label)}</h1>
  <p>{_rule_cell(finding.rule, newest)}</p>

  <div class="facts">
    <div class="fact"><b>{_num(finding.files)}</b><span>documenten</span></div>
    <div class="fact"><b>{_num(len(finding.owners))}</b><span>organisaties</span></div>
    <div class="fact"><b>{_num(finding.count)}</b><span>keer in totaal</span></div>
    <div class="fact"><b>{_num(finding.kept)}</b><span>voorbeelden bewaard</span></div>
  </div>

  <h2>Documenten met deze bevinding</h2>
  <p>De bestanden waarin deze bevinding afgaat, de meeste eerst, met het eerste bewaarde voorbeeld.
  <em>voorkomens</em> springt naar alle bewaarde voorbeelden van dat bestand, lager op deze pagina;
  de bestandsnaam linkt naar deze bevinding op de pagina van dat bestand.
  Organisaties: {_e(", ".join(finding.owners))}.</p>
  <input class="filter" type="search" placeholder="Filter op bestand, organisatie of element-id…"
         autocomplete="off" aria-label="Filter documenten en voorkomens">
  <div class="scroll"><table>
    <thead><tr><th>organisatie</th><th>bestand</th><th class="n">omvang</th>
    <th class="n">aantal</th></tr></thead>
    <tbody>{rows or '<tr><td colspan="4">Geen.</td></tr>'}</tbody>
  </table></div>

  {_occurrence_section(finding)}
  <footer>netex-nl-validator</footer>
</div>
{FILTER_SCRIPT}{TAIL}"""


def _finding_row(doc: Document, r: dict, declared: str | None) -> str:
    """One finding on a document page: its count, the rule, the first examples, its layer.

    Only the first few examples are printed here -- a document carries every class it fires, so
    all of them would bury the page -- and the rest are one click away on the class's own page,
    anchored at this document's group.
    """
    samples = r.get("samples", []) or []
    shown = "".join(f'<span class="msg">{_e(s["message"])}'
                    + (f' <i>regel {_num(s["line"])}</i>' if s.get("line") else "")
                    + (f' <i>{_e(s["id"])}</i>' if s.get("id") else "") + "</span>"
                    for s in samples[:INLINE_SAMPLES])
    page = f'../{_e(finding_page(r["rule"]))}'
    more = (f' <a class="where" href="{page}#{_e(doc.anchor)}">'
            f'alle {_num(len(samples))} voorbeelden</a>' if len(samples) > INLINE_SAMPLES else "")
    return (f'<tr id="{_e(finding_slug(r["rule"]))}">'
            f'<td class="n"><span class="sev {_e(r["severity"])}" '
            f'title="{_e(SEVERITY[r["severity"]])}">'
            f'<b>{"E" if r["severity"] == "error" else "W"}</b>{_num(r["count"])}×</span></td>'
            f'<td class="rule">{_rule_cell(r["rule"], declared)}'
            f' <a class="where" href="{page}">alle documenten</a>{more}'
            + (f' <span class="chip">{_e(r["title"])}</span>' if r.get("title") else "")
            + shown
            + f'</td><td class="meta">{_e(_layer(r["rule"], r.get("source", "profiel")))}</td></tr>')


def render_document(doc: Document, stylesheet: str = "../style.css", index: str = "../index.html",
                    window: tuple[date, date] | None = None) -> str:
    declared = doc.declared_versions[0] if doc.declared_versions else None
    start, end, pub = (_as_date(doc.valid_from), _as_date(doc.valid_to), _as_date(doc.published))
    dates = ""
    if start or end or pub:
        # The page's own lane spans this delivery plus its publication, so a file published after
        # it took effect shows the gap it was late by.
        # The corpus window where there is one, so this lane reads on the same scale as the
        # index; otherwise the document's own span.
        edges = [d for d in (start, end, pub) if d]
        lane = _lane(doc, window or (min(edges), max(edges)))
        late = ("" if not (start and pub and pub >= start)
                else ' <span class="chip err">niet vooraf gepubliceerd</span>')
        dates = (f'<p class="meta">geldig {_e(_nl(start))} t/m {_e(_nl(end))} · '
                 f'gepubliceerd {_e(_nl(pub))}{late}</p>'
                 f'<table class="lane-only"><tr>{lane}</tr></table>')
    rows = "".join(_finding_row(doc, r, declared) for r in doc.findings)
    # The schema labels already read "profiel 9.3.0", so keep one chip per distinct label.
    chips = "".join(f'<span class="chip">{_e(c)}</span>' for c in dict.fromkeys(filter(None, [
        *doc.profiles, *(f"profiel {v}" for v in doc.declared_versions),
        doc.location_system, *doc.schemas])))
    source = f'<a href="{_e(doc.url)}" rel="noreferrer">{_e(doc.url)}</a>' if doc.url else _e(doc.name)
    fatal = f'<p class="msg">{_e(doc.fatal)}</p>' if doc.fatal else ""
    return _head(f"{doc.short_name} · NeTEx-NL", stylesheet) + f"""<div class="wrap">
  {BETA}
  <a class="back" href="{_e(index)}">← alle organisaties</a>
  <p class="meta">{_e(doc.owner)}</p>
  <h1>{_e(doc.short_name)}</h1>
  <p>Bron: {source}</p>
  <p>{chips}</p>
  {fatal}
  {dates}
  <div class="facts">
    <div class="fact"><b>{_num(doc.errors)}</b><span>fouten</span></div>
    <div class="fact"><b>{_num(doc.warnings)}</b><span>waarschuwingen</span></div>
    <div class="fact"><b>{_num(len(doc.results))}</b><span>bevindingsklassen</span></div>
    <div class="fact"><b>{_size(doc.size_bytes)}</b><span>XML</span></div>
    <div class="fact"><b>{doc.seconds:.1f}s</b><span>validatietijd</span></div>
  </div>
  <h2>Alle bevindingen</h2>
  <p>De aantallen zijn volledig; per bevindingsklasse staan hier de eerste voorbeelden, met
  regelnummer en element-id. Elke regel linkt naar de paragraaf in de BISON-specificatie van
  profielversie {_e(specindex.version_for(declared) or "?")} die hem stelt,
  <em>alle documenten</em> naar de andere bestanden waarin die bevinding afgaat, en
  <em>alle … voorbeelden</em> naar elk voorkomen dat voor dit bestand bewaard is.</p>
  <div class="scroll"><table>
    <thead><tr><th class="n">aantal</th><th>bevinding</th><th>laag</th></tr></thead>
    <tbody>{rows or '<tr><td colspan="3">Geen bevindingen.</td></tr>'}</tbody>
  </table></div>
  <footer>netex-nl-validator</footer>
</div>{TAIL}"""


def write_site(corpus: Corpus, out_dir: Path) -> Path:
    """Write index.html, style.css and one page per document under d/. Returns the index path."""
    out_dir = Path(out_dir)
    (out_dir / DOC_DIR).mkdir(parents=True, exist_ok=True)
    (out_dir / "style.css").write_text(STYLE, encoding="utf-8")
    index = out_dir / "index.html"
    index.write_text(render_index(corpus), encoding="utf-8")
    window = corpus.window
    for doc in corpus.documents:
        (out_dir / doc.page).write_text(render_document(doc, window=window), encoding="utf-8")
    (out_dir / FINDING_DIR).mkdir(parents=True, exist_ok=True)
    for finding in corpus.rules:
        (out_dir / finding.page).write_text(render_finding(finding), encoding="utf-8")
    return index


def write_site_from_payloads(payloads: list[dict], out_dir: Path,
                             supersede: tuple[str, ...] = ()) -> Path:
    return write_site(build(payloads, supersede), out_dir)


def load(path: Path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


