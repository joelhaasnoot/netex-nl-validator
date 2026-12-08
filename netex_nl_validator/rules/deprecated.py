"""What the NeTEx schema itself marks as deprecated.

The validator checks every delivery against the NeTEx 2.0 schema CEN publishes (see
`schemas/SOURCES.txt`), and that schema says of a fair number of its own elements, attributes and
enumeration values that they are on the way out: "DEPRECATED - use privateCodes. -v2.0". That is
documentation, not a constraint, so the schema layer accepts them and says nothing. These rules
say it: a delivery using one is valid today and will need changing, and a reader can see which of
its elements the standard has already replaced.

Each item gets its own rule, so the report gives it its own page and `--rule` can single it out:

    Netex.Verouderd.<Element>           an element the schema deprecates, where it deprecates it
    Netex.Verouderd.Waarde.<Element>    an element holding an enumeration value the schema deprecates
    Netex.Verouderd.order               the order attribute, which goes in NeTEx 2.0

They are warnings, which keeps them out of the owner's score: using a deprecated element breaks
nothing, and the NL profile itself still prescribes some of them -- `FuelType` is one of the
children it makes mandatory on a `VehicleType`, and `order` is what a journey pattern's points are
read in order by. The solution is the schema's own note, in English, as the schema wrote it.

The scope matters as much as the name: `PrivateCode` is deprecated as a direct child of an object
but not inside the `privateCodes` container, which is the form the NL profile uses, so these rules
stay quiet about it. Each rule therefore knows the parent elements the note applies under.

`netexdeprecated.json` is generated from the bundled schema by `tools/netex_deprecated.py`; the list
is the schema's, not ours, which is why there is no judgement about any single item here.
"""

from __future__ import annotations

import json
from pathlib import Path

from lxml import etree

from ..context import N, FrameContext
from ..model import WARNING
from . import ALL_PROFILES, NETEX, rule

DATA_PATH = Path(__file__).parent.parent / "netexdeprecated.json"
MEMO = "netex-deprecated"


def _load() -> dict:
    try:
        return json.loads(DATA_PATH.read_text(encoding="utf-8"))
    except OSError:
        return {"elements": [], "values": {}, "order": None, "netex_version": ""}


_DATA = _load()
# element name -> the parent element names the schema deprecates it under, or None for anywhere
PARENTS: dict[str, frozenset[str] | None] = {
    e["name"]: (frozenset(e["parents"]) if e["parents"] is not None else None)
    for e in _DATA["elements"]
}
NOTES: dict[str, str] = {e["name"]: e["note"] for e in _DATA["elements"]}
# element name -> deprecated value -> the schema's note about that value
VALUES: dict[str, dict[str, str]] = {name: dict(vals) for name, vals in _DATA["values"].items()}
ORDER_NOTE: str | None = _DATA["order"]


class Usage:
    """Every use of a deprecated item inside one frame, found in a single pass."""

    __slots__ = ("elements", "order", "values")

    def __init__(self) -> None:
        self.elements: dict[str, list[etree._Element]] = {}
        self.values: dict[str, list[tuple[etree._Element, list[str]]]] = {}
        self.order: list[etree._Element] = []


def usage(ctx: FrameContext) -> Usage:
    """The frame's deprecated items, scanned once however many of these rules run."""
    found = ctx.memo.get(MEMO)
    if found is None:
        found = ctx.memo[MEMO] = _scan(ctx.cf)
    return found   # type: ignore[return-value]


_ABSENT = object()   # tells "not deprecated" apart from "deprecated wherever it stands" (None)


def _scan(frame: etree._Element) -> Usage:
    """One walk of the frame for all of these rules: the tree is large and they are many."""
    found = Usage()
    cut = len(N)
    for el in frame.iter():
        if not isinstance(el.tag, str):
            continue                                  # comment or processing instruction
        name = el.tag[cut:] if el.tag.startswith(N) else etree.QName(el).localname
        parents = PARENTS.get(name, _ABSENT)
        if parents is not _ABSENT and (parents is None or _parent_name(el) in parents):
            found.elements.setdefault(name, []).append(el)
        deprecated = VALUES.get(name)
        if deprecated is not None and el.text:
            # A list-typed value holds several tokens (VehicleModes is 'bus tram'); any of them
            # may be the deprecated one, so the element is reported once with all of them.
            bad = [t for t in el.text.split() if t in deprecated]
            if bad:
                found.values.setdefault(name, []).append((el, bad))
        if "order" in el.attrib:
            found.order.append(el)
    return found


def _local(el: etree._Element) -> str:
    return el.tag.rsplit("}", 1)[-1]


def _parent_name(el: etree._Element) -> str | None:
    parent = el.getparent()
    if parent is None or not isinstance(parent.tag, str):
        return None
    return _local(parent)


def _element_rule(name: str, note: str) -> None:
    @rule(f"Netex.Verouderd.{name}", f"Verouderd in de NeTEx-XSD: {name}", ALL_PROFILES, WARNING,
          source=NETEX)
    def check(ctx: FrameContext, report, name=name, note=note):
        for el in usage(ctx).elements.get(name, ()):
            # The parent of this occurrence, not the whole list the schema deprecates it under:
            # several elements of this name exist in the schema and only some are deprecated.
            parent = _parent_name(el)
            where = f" onder {parent}" if parent else ""
            report(el, f"{name}{where} is in de NeTEx-XSD verouderd. De NeTEx-XSD zegt: {note}")


def _value_rule(name: str, notes: dict[str, str]) -> None:
    @rule(f"Netex.Verouderd.Waarde.{name}", f"Verouderde waarde in de NeTEx-XSD: {name}",
          ALL_PROFILES, WARNING, source=NETEX)
    def check(ctx: FrameContext, report, name=name, notes=notes):
        for el, bad in usage(ctx).values.get(name, ()):
            said = "; ".join(f"{v}: {notes[v]}" for v in sorted(set(bad)))
            report(el, f"{name} heeft de waarde {', '.join(bad)}, die in de NeTEx-XSD verouderd is. "
                       f"De NeTEx-XSD zegt: {said}")


for _name, _note in sorted(NOTES.items()):
    _element_rule(_name, _note)
for _name, _notes in sorted(VALUES.items()):
    _value_rule(_name, _notes)

if ORDER_NOTE:
    @rule("Netex.Verouderd.order", "Verouderd in de NeTEx-XSD: attribuut order", ALL_PROFILES,
          WARNING, source=NETEX)
    def order_attribute(ctx: FrameContext, report):
        """Every `order` attribute in the schema is marked `-v2.0`: it goes in that version.

        The NL profile uses it on the members of a journey pattern and on a journey's calls, where
        the document order already says the same thing.
        """
        for el in usage(ctx).order:
            report(el, f"Het attribuut order op {_local(el)} is in de NeTEx-XSD verouderd. "
                       f"{ORDER_NOTE}")
