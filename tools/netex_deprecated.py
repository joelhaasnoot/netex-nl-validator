#!/usr/bin/env python3
"""Build the list of everything the NeTEx schema marks as deprecated.

The NeTEx schema has no machine-readable flag for it: it says so in the documentation of an
element, attribute, type or enumeration value ("DEPRECATED - use privateCodes. -v2.0"), or only
with "-v2.0" at the end, which is how every `order` attribute is marked. This script reads those
notes out of the bundled schema and writes `netex_nl_validator/netexdeprecated.json`, which
`rules/deprecated.py` turns into one information rule per deprecated item. The NL profile XSD
carries no such notes, so the NeTEx schema is the only source.

Run it after bundling a new NeTEx schema in `netex_nl_validator/schemas/netex/`:

    uv run python tools/netex_deprecated.py [2.0]

Ported from `schematron/tools/cen_verouderd.py` of Reizen-door-Zeeland/netex-validator, which
generates the equivalent Schematron rules.
"""

from __future__ import annotations

import json
import re
import sys
from collections import defaultdict
from pathlib import Path

from lxml import etree

ROOT = Path(__file__).resolve().parent.parent
SCHEMAS = ROOT / "netex_nl_validator" / "schemas" / "netex"
OUT = ROOT / "netex_nl_validator" / "netexdeprecated.json"

XS = "{http://www.w3.org/2001/XMLSchema}"
# The note mentions the word but does not deprecate the item itself.
NOT_DEPRECATED = {("enumeration", "other"), ("complexType", "MultilingualString")}
DEPRECATED = re.compile(r"deprecat", re.I)
REMOVED = re.compile(r"(^|\s)-\s?v\d")          # "-v2.0" without the word: the item goes in that version
ORDER_NOTE = "The order attribute goes in NeTEx 2.0: the order in the file counts."


def local(name: str | None) -> str:
    return (name or "").split(":")[-1]


def doc_of(node) -> str:
    ann = node.find(XS + "annotation")
    if ann is None:
        return ""
    return re.sub(r"\s+", " ", " ".join(" ".join(d.itertext())
                                        for d in ann.findall(XS + "documentation"))).strip()


def named_owner(node):
    """The nearest named group, type or element around a local declaration."""
    par = node.getparent()
    while par is not None:
        if par.tag in (XS + "complexType", XS + "group", XS + "simpleType", XS + "element") \
                and par.get("name"):
            return etree.QName(par).localname, par.get("name")
        par = par.getparent()
    return None


class Schema:
    """The bundled NeTEx schema, indexed so a local declaration can be traced to its parent elements."""

    def __init__(self, root: Path):
        self.nodes = []
        for f in sorted(root.rglob("*.xsd")):
            if "netex" in f.name.lower():        # not siri, gml, ifopt: the NeTEx notes are ours
                self.nodes.append(etree.parse(str(f)).getroot())
        self.elements_by_type = defaultdict(set)     # type name -> names of elements of that type
        self.decls_by_type = defaultdict(list)       # type name -> the element declarations of that type
        self.derived = defaultdict(set)              # type name -> types that extend or restrict it
        self.group_users = defaultdict(set)          # group name -> (kind, name) of types and groups using it
        self.simple_users = defaultdict(set)         # simple type -> simple types built on it
        for root_node in self.nodes:
            for el in root_node.iter(XS + "element"):
                if el.get("name") and el.get("type"):
                    self.elements_by_type[local(el.get("type"))].add(el.get("name"))
                    self.decls_by_type[local(el.get("type"))].append(el)
            for t in root_node.iter(XS + "complexType", XS + "simpleType"):
                if not t.get("name"):
                    continue
                # only the type's own derivation, not that of anonymous types of elements inside it
                own = list(t) + [d for c in t if c.tag in (XS + "complexContent", XS + "simpleContent")
                                 for d in c]
                for d in own:
                    if d.tag in (XS + "extension", XS + "restriction") and d.get("base"):
                        graph = self.simple_users if t.tag == XS + "simpleType" else self.derived
                        graph[local(d.get("base"))].add(t.get("name"))
                    elif d.tag == XS + "list" and d.get("itemType"):
                        self.simple_users[local(d.get("itemType"))].add(t.get("name"))
                    elif d.tag == XS + "union":
                        for m in (d.get("memberTypes") or "").split():
                            self.simple_users[local(m)].add(t.get("name"))
            for g in root_node.iter(XS + "group"):
                if g.get("ref"):
                    owner = named_owner(g)
                    if owner:
                        self.group_users[local(g.get("ref"))].add(owner)

    def closure(self, start: set[str], graph: dict) -> set[str]:
        seen, todo = set(start), list(start)
        while todo:
            for nxt in graph.get(todo.pop(), ()):
                if nxt not in seen:
                    seen.add(nxt)
                    todo.append(nxt)
        return seen

    def parents_of(self, owner) -> set[str]:
        """The element names that can hold a local declaration of this owner."""
        kind, name = owner
        if kind == "element":
            return {name}
        types, elements = set(), set()
        if kind == "complexType":
            types.add(name)
        else:
            seen, todo = {name}, [name]
            while todo:
                for k, n in self.group_users.get(todo.pop(), ()):
                    if k == "group" and n not in seen:
                        seen.add(n)
                        todo.append(n)
                    elif k == "complexType":
                        types.add(n)
                    elif k == "element":
                        elements.add(n)
        for t in self.closure(types, self.derived):
            elements |= self.elements_by_type.get(t, set())
        return elements

    def findings(self):
        """(kind, name, parents or None, value or None, note): parents None = wherever it stands."""
        out = {}

        def add(kind, name, parents, value, note):
            key = (kind, name, value)
            if key in out:
                old = out[key]
                parents = None if old[2] is None or parents is None else old[2] | parents
                note = old[4] if len(old[4]) >= len(note) else note
            out[key] = (kind, name, parents, value, note)

        for root_node in self.nodes:
            for node in root_node.iter(XS + "element", XS + "attribute", XS + "enumeration",
                                       XS + "complexType", XS + "group"):
                note = doc_of(node)
                kind = etree.QName(node).localname
                name = node.get("name") or local(node.get("ref")) or node.get("value")
                if (kind, name) in NOT_DEPRECATED or not name:
                    continue
                if kind == "attribute" and name == "order" and REMOVED.search(note):
                    add("attribute", "order", None, None, ORDER_NOTE)
                    continue
                if not DEPRECATED.search(note):
                    continue
                owner = named_owner(node)
                if kind == "element":
                    # the schema often names no replacement but puts it next to the old element:
                    # FuelType -> FuelTypes (+v2.0)
                    plural = [sib.get("name") for sib in node.getparent()
                              if sib.get("name") == name + "s"]
                    if plural:
                        note += f" [In the same place the schema has {plural[0]}.]"
                    add("element", name, self.parents_of(owner) if owner else None, None, note)
                elif kind == "complexType":
                    for t in self.closure({name}, self.derived):
                        for el in self.decls_by_type.get(t, ()):
                            inside = named_owner(el)
                            add("element", el.get("name"),
                                self.parents_of(inside) if inside else None, None, note)
                elif kind == "group" and name.startswith("Deprecated") and node.get("name"):
                    for el in node.iter(XS + "element"):
                        child = el.get("name") or local(el.get("ref"))
                        if child:
                            add("element", child, self.parents_of(("group", name)), None, note)
                elif kind == "enumeration" and owner and owner[0] == "simpleType":
                    for t in self.closure({owner[1]}, self.simple_users):
                        for el in self.elements_by_type.get(t, ()):
                            add("value", el, None, name, note)
        return sorted(out.values(), key=lambda f: (f[0], f[1], f[3] or ""))


def build(version: str) -> dict:
    found = Schema(SCHEMAS / version).findings()
    # parents == set() means the declaration sits in a group or type nothing uses: unreachable.
    elements = [{"name": name, "parents": None if parents is None else sorted(parents), "note": note}
                for kind, name, parents, _, note in found if kind == "element" and parents != set()]
    values: dict[str, list] = defaultdict(list)
    for kind, name, _, value, note in found:
        if kind == "value":
            values[name].append([value, note])
    return {
        "netex_version": version,
        "elements": elements,
        "values": {name: sorted(vals) for name, vals in sorted(values.items())},
        "order": ORDER_NOTE if any(f[0] == "attribute" for f in found) else None,
    }


def main() -> int:
    version = sys.argv[1] if len(sys.argv) > 1 else "2.0"
    data = build(version)
    OUT.write_text(json.dumps(data, indent=1, ensure_ascii=False, sort_keys=True) + "\n",
                   encoding="utf-8")
    print(f"NeTEx {version}: {len(data['elements'])} deprecated elements, "
          f"{len(data['values'])} elements with deprecated values, "
          f"{sum(len(v) for v in data['values'].values())} such values"
          + ("; attribute order" if data["order"] else ""))
    print(f"wrote {OUT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
