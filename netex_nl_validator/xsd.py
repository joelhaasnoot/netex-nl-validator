"""XML Schema validation against the official CEN NeTEx schema, version 2.0.

Deliveries declare `version="ntx:1.1"`, but they follow 2.0: `privateCodes` and `FuelType` exist
only from 2.0 on, and NL files validate cleanly against it.

The NL profile XSD is not used. BISON publishes it as DEPRECATED and states the profile's own
restrictions as schematron rules instead, which is what the rules in `rules/` implement, so a
delivery is checked against the standard schema and those rules rather than against a restricted
schema that is no longer maintained.
"""

from __future__ import annotations

import re
from functools import cache
from pathlib import Path

from lxml import etree

from .model import ERROR, Collector
from .reference import reference_ids

SCHEMA_DIR = Path(__file__).parent / "schemas"

NETEX_BUNDLES = ("2.0",)
DEFAULT_NETEX = "2.0"          # the version the NL profile actually tracks -- see schemas/SOURCES.txt

# "plain" validates structure only; "constraints" adds the schema's xsd:key/keyref identity
# constraints, which can only see objects included in the document itself. That is why the
# reference data answers the keyrefs for centrally maintained objects -- see _report.
NETEX_ENTRY = {"plain": "NeTEx_publication-NoConstraint.xsd", "constraints": "NeTEx_publication.xsd"}

LAYERS = ("netex", "none")

_NS_RE = re.compile(r"\{[^}]*\}")
# Normalise instance values out of messages so identical problems aggregate into one bucket.
_NORMALISE = [
    (re.compile(r"(The (?:actual )?value) '[^']*'"), r"\1 '…'"),
    (re.compile(r"key-sequence \[[^\]]*\]"), "key-sequence […]"),
    (re.compile(r"^(Element '[^']*'(?:, attribute '[^']*')?): '[^']*' is not"), r"\1: '…' is not"),
    (re.compile(r"\[facet '(\w+)'\] The value '[^']*'"), r"[facet '\1'] The value '…'"),
]


# With --xsd-kind constraints the schema checks its own xsd:key/keyref, which can only see objects
# present in the same document. The profile allows a delivery to leave centrally maintained objects
# out (§12.1), so a reference to a CHB quay or a BISON codespace fails the keyref while being
# perfectly correct. Those are resolved against the central reference data instead, exactly as
# Algemeen.Referenties does, and only what stays unresolved is reported.
_KEYREF = re.compile(r"No match found for key-sequence \[([^\]]*)\] of keyref")
_FIRST_KEY = re.compile(r"'([^']*)'")



@cache
def load_netex_schema(kind: str, version: str) -> etree.XMLSchema:
    return etree.XMLSchema(etree.parse(str(SCHEMA_DIR / "netex" / version / NETEX_ENTRY[kind])))



@cache
def load_external_schema(path: str) -> etree.XMLSchema:
    return etree.XMLSchema(etree.parse(path))


def _report(schema: etree.XMLSchema, doc: etree._ElementTree, out: Collector, label: str) -> None:
    if schema.validate(doc):
        return
    known = reference_ids()
    for err in schema.error_log:
        msg = _NS_RE.sub("", err.message)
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


