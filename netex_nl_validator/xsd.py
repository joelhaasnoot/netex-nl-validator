"""XML Schema validation.

Two schema families are bundled (see schemas/SOURCES.txt):

* **netex** -- the official CEN NeTEx schema, version 2.0. This is the default layer: the NL
  profile is a *subset* of NeTEx, so a conforming delivery must be valid NeTEx, and the profile's
  own restrictions are checked by the profile rules rather than by a restricted schema.
  Deliveries declare `version="ntx:1.1"`, but they follow 2.0: `privateCodes` and `FuelType`
  exist only from 2.0 on, and NL files validate cleanly against it.
* **profile** -- the NL profile XSD per profile version (9.3.0, 9.4.0). Not used by default;
  available through `--xsd profile` / `--xsd both`, which also shows where the profile schema is
  not actually a subset of NeTEx.
"""

from __future__ import annotations

import re
from functools import cache
from pathlib import Path

from lxml import etree

from .context import parse_profile_version
from .model import ERROR, WARNING, Collector
from .reference import reference_ids

SCHEMA_DIR = Path(__file__).parent / "schemas"

NETEX_BUNDLES = ("2.0",)
DEFAULT_NETEX = "2.0"          # the version the NL profile actually tracks -- see schemas/SOURCES.txt
PROFILE_BUNDLES = ("9.3.0", "9.4.0")
DEFAULT_PROFILE = "9.4.0"

# "plain" validates structure only; "constraints" adds the schema's xsd:key/keyref identity
# constraints, which can only see objects included in the document itself. That is why the
# reference data answers the keyrefs for centrally maintained objects -- see _report.
NETEX_ENTRY = {"plain": "NeTEx_publication-NoConstraint.xsd", "constraints": "NeTEx_publication.xsd"}
PROFILE_ENTRY = {"plain": "netex-nl-geen-constraints.xsd", "constraints": "netex-nl-met-constraints.xsd"}

LAYERS = ("netex", "profile", "both", "none")

_NS_RE = re.compile(r"\{[^}]*\}")
# Normalise instance values out of messages so identical problems aggregate into one bucket.
_NORMALISE = [
    (re.compile(r"(The (?:actual )?value) '[^']*'"), r"\1 '…'"),
    (re.compile(r"key-sequence \[[^\]]*\]"), "key-sequence […]"),
    (re.compile(r"^(Element '[^']*'(?:, attribute '[^']*')?): '[^']*' is not"), r"\1: '…' is not"),
    (re.compile(r"\[facet '(\w+)'\] The value '[^']*'"), r"[facet '\1'] The value '…'"),
]

# Constraints a profile schema fixes to its own version, which an older delivery cannot satisfy by
# definition (the profile version itself, and its coordinate system). Levering.Profielversie already
# states the difference, so these collapse into one warning instead of one error per element.
_VERSION_BOUND = (
    re.compile(r"fixed value constraint '9\.\d+(\.\d+)?'"),
    re.compile(r"fixed value constraint 'EPSG:(4326|28992)'"),
)
VERSION_RULE = "XSD: versie-gebonden constraint uit een nieuwer profielschema"

# With --xsd-kind constraints the schema checks its own xsd:key/keyref, which can only see objects
# present in the same document. The profile allows a delivery to leave centrally maintained objects
# out (§12.1), so a reference to a CHB quay or a BISON codespace fails the keyref while being
# perfectly correct. Those are resolved against the central reference data instead, exactly as
# Algemeen.Referenties does, and only what stays unresolved is reported.
_KEYREF = re.compile(r"No match found for key-sequence \[([^\]]*)\] of keyref")
_FIRST_KEY = re.compile(r"'([^']*)'")


def profile_bundle_for(profile_version: tuple[int, ...] | None) -> str:
    """Profile schema bundle for the version a delivery declares."""
    if profile_version is None:
        return DEFAULT_PROFILE
    for bundle in sorted(PROFILE_BUNDLES, reverse=True):
        if profile_version >= parse_profile_version(bundle):
            return bundle
    return min(PROFILE_BUNDLES)   # older than every bundle: use the oldest available


@cache
def load_netex_schema(kind: str, version: str) -> etree.XMLSchema:
    return etree.XMLSchema(etree.parse(str(SCHEMA_DIR / "netex" / version / NETEX_ENTRY[kind])))


@cache
def load_profile_schema(kind: str, bundle: str) -> etree.XMLSchema:
    return etree.XMLSchema(etree.parse(str(SCHEMA_DIR / "profile" / bundle / PROFILE_ENTRY[kind])))


@cache
def load_external_schema(path: str) -> etree.XMLSchema:
    return etree.XMLSchema(etree.parse(path))


def _report(schema: etree.XMLSchema, doc: etree._ElementTree, out: Collector, label: str,
            collapse_version_bound: bool = False) -> None:
    if schema.validate(doc):
        return
    known = reference_ids()
    for err in schema.error_log:
        msg = _NS_RE.sub("", err.message)
        if collapse_version_bound and any(rx.search(msg) for rx in _VERSION_BOUND):
            out.add(VERSION_RULE, WARNING, label, msg, line=err.line)
            continue
        if known and (m := _KEYREF.search(msg)):
            key = _FIRST_KEY.search(m.group(1))
            if key is not None and key.group(1) in known:
                continue        # central object, legitimately not carried in this document
        key = msg
        for rx, repl in _NORMALISE:
            key = rx.sub(repl, key)
        out.add(f"{label}: {key}", ERROR, label, msg, line=err.line)


def validate_netex(doc: etree._ElementTree, kind: str, out: Collector, version: str = DEFAULT_NETEX,
                   external: str | None = None) -> str:
    """Validate against the official NeTEx schema. Returns the label used in the report."""
    if external:
        label = f"NeTEx {Path(external).name}"
        _report(load_external_schema(external), doc, out, label)
        return label
    label = f"NeTEx {version}"
    _report(load_netex_schema(kind, version), doc, out, label)
    return label


def validate_profile(doc: etree._ElementTree, kind: str, out: Collector,
                     profile_version: tuple[int, ...] | None, bundle: str | None = None) -> str:
    """Validate against the NL profile schema for the declared (or given) profile version."""
    bundle = bundle or profile_bundle_for(profile_version)
    older = profile_version is not None and profile_version < parse_profile_version(bundle)
    label = f"profiel {bundle}"
    _report(load_profile_schema(kind, bundle), doc, out, label, collapse_version_bound=older)
    return label
