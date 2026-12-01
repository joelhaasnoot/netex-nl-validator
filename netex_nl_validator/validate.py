"""Validate one NeTEx source (file or archive) and produce FileReports."""

from __future__ import annotations

import time
from datetime import date
from dataclasses import dataclass, field, replace
from pathlib import Path

from lxml import etree

from . import xsd
from . import xsd as xsd_module
from .context import (DRG, FLEX, N, REF, VEH, DocIndex, FrameContext, element_fingerprint, frame_kind,
                      parse_date, text, type_of_frame)
from .loader import iter_documents, published_at
from .model import ERROR, Collector, FileReport
from .reference import reference_codespaces, reference_ids, stop_status
from .rules import run_rules


@dataclass
class Options:
    published: date | None = None       # publication date of the file being validated
    filename: str | None = None         # the name it is published under (hoofdstuk 9.1)
    xsd: str = "netex"                  # the CEN NeTEx schema, or "none"
    xsd_max_mb: float | None = None     # above this, run the rules but skip the schema
    xsd_kind: str = "constraints"       # "plain" structure only, or "constraints" (key/keyref too)
    netex_version: str = xsd_module.DEFAULT_NETEX
    netex_xsd: str | None = None        # path to an external NeTEx schema, overriding netex_version
    rules: bool = True
    only: set[str] = field(default_factory=set)
    skip: set[str] = field(default_factory=set)
    max_samples: int = 5
    low_memory: bool = False   # trades exact line numbers for a smaller tree (see loader.make_parser)
    collect_ids: bool = False           # gather id fingerprints for the cross-file uniqueness check


def detect_profile(frame: etree._Element) -> str:
    if frame.tag != N + "CompositeFrame":
        return REF
    kind = frame_kind(type_of_frame(frame))
    if kind == "NL_TT_BASELINE":
        is_flex = any(frame_kind(type_of_frame(f)) == "NL_TT_SITE" for f in frame.iterfind(f"{N}frames/{N}SiteFrame")) \
            or frame.find(f".//{N}FlexibleLine") is not None
        return FLEX if is_flex else DRG
    if kind == "NL_VEHICLES":
        return VEH
    return REF


def _top_frames(root: etree._Element) -> list[etree._Element]:
    data = root.find(N + "dataObjects")
    return [f for f in data if isinstance(f.tag, str)] if data is not None else []


def validate_document(doc: etree._ElementTree, report: FileReport, opts: Options) -> None:
    out = Collector(report, opts.max_samples)
    root = doc.getroot()
    if root.tag != N + "PublicationDelivery":
        out.add("Document.Root", ERROR, "Root element", f"Root element is {root.tag}, verwacht PublicationDelivery")
        return
    if opts.collect_ids:
        report.ids = {el.get("id"): element_fingerprint(el) for el in root.iter() if el.get("id")}
    frames = _top_frames(root)
    for frame in frames:
        tof = frame.find(N + "TypeOfFrameRef")
        version = tof.get("version") if tof is not None else None
        if version and version not in report.declared_versions:
            report.declared_versions.append(version)
    # A document over the bound is still validated against every rule; only the schema is
    # skipped, because libxml2 backtracks through its content models on each error and a broken
    # 600 MB delivery can take hours. The report then shows no schema for it, which _cen() reads
    # as "niet tegen CEN gecontroleerd (te groot)".
    too_big = opts.xsd_max_mb is not None and report.size_bytes > opts.xsd_max_mb * 1024 * 1024
    if opts.xsd != "none" and not too_big and not ({"XSD"} & opts.skip):
        if opts.xsd == "netex":
            report.schemas.append(xsd.validate_netex(doc, opts.xsd_kind, out, opts.netex_version,
                                                     opts.netex_xsd))
    _record_validity(frames, report)
    index = DocIndex(root, reference_ids(), reference_codespaces(), stop_status())
    for frame in frames:
        profile = detect_profile(frame)
        if profile not in report.profiles:
            report.profiles.append(profile)
        if report.location_system is None:
            report.location_system = text(frame, f"{N}FrameDefaults/{N}DefaultLocationSystem")
        if opts.rules:
            run_rules(FrameContext(frame, profile, index, opts.published, opts.filename), out,
                      opts.only or None, opts.skip or None)


def _record_validity(frames: list[etree._Element], report: FileReport) -> None:
    """The delivery's own validity: the widest ValidBetween span across its top-level frames."""
    starts, ends = [], []
    for frame in frames:
        vb = frame.find(N + "ValidBetween")
        if vb is None:
            continue
        if (d := parse_date(text(vb, N + "FromDate"))) is not None:
            starts.append(d)
        if (d := parse_date(text(vb, N + "ToDate"))) is not None:
            ends.append(d)
    report.valid_from = min(starts).isoformat() if starts else None
    report.valid_to = max(ends).isoformat() if ends else None


def validate_path(path: str, opts: Options) -> list[FileReport]:
    p = Path(path)
    reports = []
    try:
        docs = list(iter_documents(p, opts.low_memory))
    except Exception as e:  # noqa: BLE001 - unreadable archive
        r = FileReport(path=str(p), fatal=f"{type(e).__name__}: {e}")
        return [r]
    if not docs:
        return [FileReport(path=str(p), fatal="Geen XML-documenten gevonden")]
    published = published_at(p)
    opts = replace(opts, published=published) if opts.published is None else opts
    # Archive members are named inside the zip; what NDOV publishes is the archive.
    opts = replace(opts, filename=p.name) if opts.filename is None else opts
    for member, size, parse in docs:
        report = FileReport(path=str(p), member=member, size_bytes=size,
                            published=published.isoformat() if published else None)
        t0 = time.perf_counter()
        try:
            doc = parse()
        except etree.XMLSyntaxError as e:
            report.fatal = f"XML niet well-formed: {e}"
        except (OSError, EOFError) as e:
            report.fatal = f"Bestand onleesbaar: {e}"
        else:
            validate_document(doc, report, opts)
            del doc
        report.seconds = time.perf_counter() - t0
        reports.append(report)
    return reports
