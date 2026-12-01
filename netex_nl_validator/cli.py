"""Command line interface: netex-nl-validate."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor, as_completed
from concurrent.futures.process import BrokenProcessPool
from pathlib import Path

from . import fetch, globalids, htmlreport, reference, xsd
from .loader import (data_owner, delivery_key, discover, is_test_material, latest_per_delivery,
                     parse_since, published_after)
from .model import ERROR, FileReport, sorted_results
from .validate import Options, validate_path


def _human(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return str(n)


# The 613 MB national export peaks at 4.3 GB resident when validated against the schema with its
# key/keyref constraints, which is the worst case the nightly meets: libxml2 holds an identity
# table for every keyed element on top of the tree. Files are validated largest first, so the
# heaviest ones run at the same time -- size the pool for them, not for the average.
GB_PER_WORKER = 4.5


def cgroup_memory_gb() -> float | None:
    """Memory still available inside this container, or None when not limited.

    A container sees the host's /proc/meminfo, so `docker run --memory=16g` is invisible there.
    Sizing the worker pool from the host's 62 GB inside a 16 GB container gets a worker OOM-killed
    and the pool breaks, so the cgroup's own limit wins when there is one.
    """
    for limit_file, used_file in (("/sys/fs/cgroup/memory.max", "/sys/fs/cgroup/memory.current"),
                                  ("/sys/fs/cgroup/memory/memory.limit_in_bytes",
                                   "/sys/fs/cgroup/memory/memory.usage_in_bytes")):
        try:
            with open(limit_file) as fh:
                raw = fh.read().strip()
            if raw == "max":
                return None
            limit = int(raw)
            if limit >= 2**62:          # cgroup v1 writes a huge sentinel for "unlimited"
                return None
            try:
                with open(used_file) as fh:
                    used = int(fh.read().strip())
            except OSError:
                used = 0
            return max(0.0, (limit - used) / 2**30)
        except (OSError, ValueError):
            continue
    return None


def available_memory_gb() -> float | None:
    """Memory available for new work, honouring a container limit over the host's figure."""
    cgroup = cgroup_memory_gb()
    try:
        with open("/proc/meminfo") as fh:
            for line in fh:
                if line.startswith("MemAvailable:"):
                    host = int(line.split()[1]) / 2**20
                    return min(host, cgroup) if cgroup is not None else host
    except OSError:
        pass
    if cgroup is not None:
        return cgroup
    try:
        import subprocess
        out = subprocess.run(["vm_stat"], capture_output=True, text=True, timeout=5).stdout
        page = int(re.search(r"page size of (\d+)", out).group(1))
        pages = sum(int(m) for m in re.findall(
            r"Pages (?:free|inactive|speculative|purgeable):\s+(\d+)", out))
        return pages * page / 2**30
    except Exception:  # noqa: BLE001 - best effort only
        return None


def default_jobs() -> int:
    """One worker per CPU, capped at 8 and by the memory that is actually available."""
    cpus = os.cpu_count() or 1
    avail = available_memory_gb()
    by_mem = int(avail // GB_PER_WORKER) if avail is not None else 4
    return max(1, min(cpus, 8, by_mem))


def _worker(path: str, opts: Options) -> list[FileReport]:
    return validate_path(path, opts)


def print_text(reports: list[FileReport], stream, verbose_samples: int, summary_only: bool,
               conflicts: list[globalids.Conflict] | None = None, conflict_total: int = 0) -> None:
    use_color = stream.isatty() and not os.environ.get("NO_COLOR")

    def c(s, code):
        return f"\033[{code}m{s}\033[0m" if use_color else s

    if not summary_only:
        for r in reports:
            status = c("FATAL", "1;31") if r.fatal else (c("FAIL", "1;31") if r.errors else c("OK", "1;32"))
            meta = " ".join(filter(None, [
                ",".join(r.profiles) or "?",
                ("v" + "/".join(r.declared_versions)) if r.declared_versions else None,
                "/".join(r.schemas) if r.schemas else None,
                r.location_system, _human(r.size_bytes), f"{r.seconds:.2f}s"]))
            print(f"{status} {r.name}  [{meta}]  {r.errors} errors, {r.warnings} warnings", file=stream)
            if r.fatal:
                print(f"    {r.fatal}", file=stream)
            for res in sorted_results(r):
                sev = c("E", "31") if res.severity == ERROR else c("W", "33")
                label = res.rule_id if res.rule_id.startswith("XSD") else f"{res.rule_id} – {res.title}"
                print(f"  {sev} {res.count:>7}× {label}", file=stream)
                for s in res.samples[:verbose_samples]:
                    loc = f"line {s.line}" if s.line else ""
                    ident = f" [{s.element_id}]" if s.element_id else ""
                    print(f"              {loc}{ident}: {s.message}", file=stream)
            print(file=stream)

    if conflicts:
        own = [x for x in conflicts if x.kind == globalids.OWN]
        refs = [x for x in conflicts if x.kind == globalids.REFS]
        copies = [x for x in conflicts if x.kind == globalids.COPY]
        print(c(f"{globalids.RULE} – {globalids.TITLE}", "1"), file=stream)
        print(f"  {len(own)} id(s) worden door de eigen codespace voor meer dan één object gebruikt; "
              f"{len(refs)} id(s) benoemen hetzelfde object met partitie-eigen verwijzingen; "
              f"{len(copies)} object(en) van een andere partij wijken af van het origineel", file=stream)
        for line in globalids.describe(own[:verbose_samples * 10], verbose_samples):
            print(line, file=stream)
        print(file=stream)

    # Cross-file summary.
    by_rule: dict[str, list] = defaultdict(lambda: [0, 0, ""])
    for r in reports:
        for res in r.results.values():
            agg = by_rule[res.rule_id]
            agg[0] += 1
            agg[1] += res.count
            agg[2] = res.severity
    n_fail = sum(1 for r in reports if r.errors)
    print(c("Summary", "1"), file=stream)
    print(f"  {len(reports)} documents, {n_fail} with errors, {len(reports) - n_fail} passed; "
          f"{sum(r.errors for r in reports)} errors, {sum(r.warnings for r in reports)} warnings; "
          f"{_human(sum(r.size_bytes for r in reports))} validated", file=stream)
    if conflict_total:
        print(f"  {conflict_total} id(s) not globally unique ({globalids.RULE})", file=stream)
    if by_rule:
        print(f"  {'files':>5} {'count':>9}  rule", file=stream)
        for rule_id, (files, count, sev) in sorted(by_rule.items(), key=lambda kv: (-kv[1][0], -kv[1][1])):
            mark = "E" if sev == ERROR else "W"
            print(f"  {files:>5} {count:>9}  {mark} {rule_id}", file=stream)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="netex-nl-validate",
        description="Validate NeTEx files against the NeTEx-NL 9.4.0.2 profile (XSD + profile rules).")
    ap.add_argument("paths", nargs="*", type=Path, help="files (.xml, .xml.gz, .zip) or directories")
    ap.add_argument("--fetch", action="store_true",
                    help="mirror the NDOV Loket NeTEx directory to --cache-dir first and validate everything in it")
    ap.add_argument("--prune", choices=["dry", "on"], metavar="dry|on",
                    help="with --fetch: report ('dry') or remove ('on') mirrored documents that "
                         "data.ndovloket.nl no longer publishes. The mirror otherwise only adds, "
                         "so a withdrawn delivery keeps counting towards the corpus and the scores")
    ap.add_argument("--fetch-reference", action="store_true",
                    help="also mirror the central CHB stop register (data.ndovloket.nl/haltes) into "
                         f"./{reference.REFERENCE_DIR}. Not a reference source: stops resolve "
                         f"against EPIAP in the NeTEx tree, so this is the register in its own "
                         f"format, for comparing the two")
    ap.add_argument("--base-url", default=fetch.DEFAULT_BASE_URL, help="directory listing to mirror (with --fetch)")
    ap.add_argument("--cache-dir", type=Path, default=Path("data"), help="where --fetch stores files (default: data)")
    ap.add_argument("--include", metavar="REGEX", help="only fetch/validate paths matching this regex")
    ap.add_argument("--global-ids", action=argparse.BooleanOptionalAction, default=False,
                    help="check that an id names the same object in every document. Off by default: "
                         "it compares objects by fingerprint and tells a genuine clash from the same "
                         "object delivered twice only approximately")
    ap.add_argument("--xsd-max-mb", type=float, metavar="MB",
                    help="validate documents larger than this against the rules only, skipping the "
                         "schema. A delivery that breaks the schema is slow to validate, because "
                         "libxml2 backtracks on every error, and this bounds that without leaving "
                         "the document unchecked")
    ap.add_argument("--max-size", type=float, metavar="MB",
                    help="skip documents larger than this (uncompressed MB). Validating a 200 MB "
                         "delivery against the full CEN NeTEx schema takes tens of minutes, so bound "
                         "the NeTEx pass when you want it to finish")
    ap.add_argument("--skip-test", action="store_true",
                    help="ignore test material: NDOV's test/ folder and names starting with TEST_")
    ap.add_argument("--since", metavar="WHEN",
                    help="ignore documents published before WHEN, as a date (2026-01-01) or an age "
                         "in days (365d); the mirror keeps NDOV's Last-Modified, so this is the "
                         "publication date")
    ap.add_argument("--latest", action="store_true",
                    help="validate only the most recent file of each operator/partition")
    ap.add_argument("-j", "--jobs", type=int, default=None,
                    help=f"parallel worker processes (default: CPUs, capped at 8 and at "
                         f"{GB_PER_WORKER:g} GB of available memory per worker)")
    ap.add_argument("--xsd", choices=list(xsd.LAYERS), default="netex",
                    help="'netex' (default) validates against the official CEN NeTEx schema; 'none' "
                         "skips schema validation and runs the profile rules only")
    ap.add_argument("--xsd-kind", choices=["plain", "constraints"], default="constraints",
                    help="'constraints' (default) checks structure plus the schema's own key/keyref "
                         "checks; references to centrally maintained objects are resolved against "
                         "the reference data, so load it (or use 'plain') to avoid false positives")
    ap.add_argument("--netex-version", choices=list(xsd.NETEX_BUNDLES), default=xsd.DEFAULT_NETEX,
                    help=f"official NeTEx schema version (default {xsd.DEFAULT_NETEX}, the version NL "
                         f"deliveries declare)")
    ap.add_argument("--netex-xsd", metavar="PATH",
                    help="validate against this NeTEx schema entry point instead of a bundled one")
    ap.add_argument("--reference", action="append", default=[], type=Path, metavar="PATH",
                    help="central reference data (BISON enumerations, DOVA lists, the EPIAP stop "
                         "register) to resolve references against; default: the enum/ and epiap/ "
                         "folders of the given directories")
    ap.add_argument("--no-reference", action="store_true", help="do not load central reference data")
    ap.add_argument("--stop-register", action="append", default=[], type=Path, metavar="PATH",
                    help="the TMI8 CHB export to read quay and stop place statuses from, for the "
                         f"Algemeen.Haltestatus rules; default: the haltes/ folder of "
                         f"./{reference.REFERENCE_DIR} as --fetch-reference mirrors it. EPIAP "
                         f"carries no status, so this export is the only source; without it the "
                         f"Haltestatus rules report nothing")
    ap.add_argument("--no-stop-register", action="store_true",
                    help="do not read the CHB stop statuses")
    ap.add_argument("--no-rules", action="store_true", help="only run XSD validation")
    ap.add_argument("--rule", action="append", default=[], metavar="PREFIX",
                    help="only run rules whose id starts with PREFIX (repeatable), e.g. DRG.ServiceFrame")
    ap.add_argument("--skip", action="append", default=[], metavar="PREFIX",
                    help="skip rules whose id starts with PREFIX (repeatable); 'XSD' skips schema validation")
    ap.add_argument("--samples", type=int, default=3,
                    help="example violations kept per rule per file, with line number and element "
                         "id: printed in the text report and listed in full on each finding "
                         "class's page in the HTML report (default 3)")
    ap.add_argument("--format", choices=["text", "json", "jsonl", "html"], default="text")
    ap.add_argument("--html", type=Path, metavar="DIR",
                    help="additionally write an HTML report to this folder: an index scoring each data "
                         "owner, plus one page per document under d/")
    ap.add_argument("--supersede", action="append", default=[], metavar="PREFIX",
                    help="rules starting with PREFIX come from this run only, replacing what a "
                         "--merge'd report says about them (repeatable)")
    ap.add_argument("--merge", type=Path, action="append", default=[], metavar="JSON",
                    help="fold an earlier --json report into the HTML report (repeatable), so several "
                         "passes over the same corpus become one page")
    ap.add_argument("-o", "--output", type=Path, help="write the report here instead of stdout")
    ap.add_argument("--json", type=Path, metavar="PATH", help="additionally write the full JSON report to PATH")
    ap.add_argument("--summary-only", action="store_true", help="text format: only print the cross-file summary")
    ap.add_argument("-q", "--quiet", action="store_true", help="no progress output on stderr")
    ap.add_argument("--low-memory", action="store_true",
                    help="drop indentation text nodes: ~1/3 less memory per document, but line numbers "
                         "beyond 65535 are reported as 65535 (libxml2 limitation)")
    ap.add_argument("--list-rules", action="store_true", help="print the implemented rules and exit")
    args = ap.parse_args(argv)
    if args.jobs is None:
        args.jobs = default_jobs()

    if args.list_rules:
        from .rules import RULES
        for r in sorted(RULES, key=lambda r: r.suffix):
            for profile in sorted(r.profiles):
                print(f"{profile + '.' + r.suffix:<62} {r.severity:<7} {r.title}")
        return 0

    paths = list(args.paths)
    if args.fetch:
        fetch.mirror(args.cache_dir, args.base_url, args.include, quiet=args.quiet,
                     prune_mode=args.prune)
        paths.append(args.cache_dir)
    elif args.prune:
        ap.error("--prune needs --fetch: the listing decides what is still published")
    if args.fetch_reference:
        fetch.mirror_reference(args.cache_dir.parent / reference.REFERENCE_DIR, quiet=args.quiet)
    if not paths:
        ap.error("give one or more paths, or use --fetch")
    files = discover(paths)
    if args.include:
        rx = re.compile(args.include)
        files = [f for f in files if rx.search(str(f))]
    if not files:
        print("No NeTEx files found.", file=sys.stderr)
        return 2
    if args.skip_test:
        kept = [f for f in files if not is_test_material(f)]
        if not args.quiet:
            print(f"[skip-test] {len(files) - len(kept)} test document(s) ignored", file=sys.stderr)
        files = kept
    if args.since:
        try:
            cutoff = parse_since(args.since)
        except ValueError:
            ap.error(f"--since: not a date or an age in days: {args.since!r}")
        kept = [f for f in files if published_after(f, cutoff)]
        if not args.quiet:
            print(f"[since] {len(files) - len(kept)} document(s) older than {args.since} ignored",
                  file=sys.stderr)
        files = kept
    if args.max_size:
        from .loader import uncompressed_size
        budget = args.max_size * 1024 * 1024
        within = [f for f in files if uncompressed_size(f) <= budget]
        if not args.quiet:
            print(f"[max-size] {len(within)} of {len(files)} files at most {args.max_size:g} MB",
                  file=sys.stderr)
        files = within
    if args.latest:
        selected = latest_per_delivery(files)
        if not args.quiet:
            print(f"[latest] {len(selected)} of {len(files)} files: newest per operator/partition",
                  file=sys.stderr)
        files = selected
    # Largest first so the long jobs start early and the pool drains evenly.
    files.sort(key=lambda f: f.stat().st_size, reverse=True)

    ref_paths = [] if args.no_reference else (args.reference or reference.default_reference_paths(paths))
    ref_ids = reference.load_reference_ids(ref_paths, quiet=args.quiet) if ref_paths else frozenset()
    chb_paths = ([] if args.no_stop_register
                 else (args.stop_register or reference.default_stop_register_paths(paths)))
    stops = reference.load_stop_status(chb_paths, quiet=args.quiet) if chb_paths else {}
    reference.set_reference_data(ref_ids, stops)

    opts = Options(xsd=args.xsd, xsd_kind=args.xsd_kind, netex_version=args.netex_version,
                   netex_xsd=args.netex_xsd, xsd_max_mb=args.xsd_max_mb,
                   rules=not args.no_rules,
                   only=set(args.rule), skip=set(args.skip), max_samples=max(args.samples, 1),
                   low_memory=args.low_memory)
    t0 = time.perf_counter()
    reports: list[FileReport] = []
    tty = sys.stderr.isatty()
    # Cross-file id uniqueness: on by default for a corpus, pointless for a single document.
    check_global = bool(args.global_ids) and len(files) > 1
    opts.collect_ids = check_global
    index = globalids.GlobalIdIndex() if check_global else None

    def absorb(done: list[FileReport]) -> None:
        """Move each document's ids into the on-disk index and let go of them."""
        for r in done:
            if index is not None and r.ids:
                path = Path(r.path)
                key = "/".join(delivery_key(path)[1])
                try:
                    order = path.stat().st_mtime
                except OSError:
                    order = 0.0
                index.add(r.name, key, data_owner(path), order, r.ids)
            r.ids = None
        reports.extend(done)

    def progress(i: int, f: Path, done: list[FileReport]) -> None:
        if args.quiet:
            return
        errors = sum(r.errors for r in done)
        line = f"[{i}/{len(files)}] {f}  ({sum(r.seconds for r in done):.1f}s, {errors} errors)"
        print(f"\r{line}\033[K" if tty else line, end="" if tty else "\n", file=sys.stderr, flush=True)

    if args.jobs <= 1 or len(files) == 1:
        for i, f in enumerate(files, 1):
            done = _worker(str(f), opts)
            absorb(done)
            progress(i, f, done)
    else:
        if not args.quiet:
            print(f"[validate] {len(files)} files with {args.jobs} workers", file=sys.stderr)
        with ProcessPoolExecutor(max_workers=args.jobs, initializer=reference.set_reference_data,
                                 initargs=(ref_ids, stops)) as pool:
            futs = {pool.submit(_worker, str(f), opts): f for f in files}
            for i, fut in enumerate(as_completed(futs), 1):
                try:
                    done = fut.result()
                except BrokenProcessPool:
                    print(f"\n[error] a worker died, almost certainly out of memory. Run with fewer "
                          f"workers (-j {max(1, args.jobs // 2)}) or give the container more memory; "
                          f"a 300 MB delivery needs about {GB_PER_WORKER:g} GB per worker.",
                          file=sys.stderr)
                    raise
                absorb(done)
                progress(i, futs[fut], done)
    if tty and not args.quiet:
        print("\r\033[K", end="", file=sys.stderr)
    reports.sort(key=lambda r: r.name)
    elapsed = time.perf_counter() - t0
    conflicts = index.conflicts() if index is not None else []
    conflict_total = index.total_conflicts() if index is not None else 0
    payload = {"elapsed_seconds": round(elapsed, 2),
               "documents": [r.to_dict() for r in reports]}
    # Only present when the run checked ids, so a report can tell "none found" from "not checked".
    if index is not None:
        payload["global_id_conflicts"] = {
            "total": conflict_total, "by_codespace": index.conflicts_by_codespace(),
            "conflicts": [x.to_dict() for x in conflicts]}

    if args.json:
        with open(args.json, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=1)

    def html_site(out_dir: Path) -> Path:
        extra = [json.loads(p.read_text(encoding="utf-8")) for p in args.merge]
        return htmlreport.write_site_from_payloads([payload, *extra], out_dir,
                                                   tuple(args.supersede))

    if args.html:
        # Not `index`: that name holds the GlobalIdIndex the finally block below closes.
        written = html_site(args.html)
        if not args.quiet:
            print(f"[report] {written}", file=sys.stderr)

    stream = open(args.output, "w", encoding="utf-8") if args.output else sys.stdout
    try:
        if args.format == "json":
            json.dump(payload, stream, ensure_ascii=False, indent=1)
        elif args.format == "html":
            out_dir = args.output.parent / args.output.stem if args.output else Path("report")
            stream.write(f"{html_site(out_dir)}\n")
            stream.write("\n")
        elif args.format == "jsonl":
            for r in reports:
                stream.write(json.dumps(r.to_dict(), ensure_ascii=False) + "\n")
        else:
            print_text(reports, stream, args.samples, args.summary_only, conflicts, conflict_total)
            print(f"  validated in {elapsed:.1f}s with {args.jobs} worker(s)", file=stream)
    finally:
        if args.output:
            stream.close()
        if index is not None:
            index.close()
    return 1 if (conflict_total or any(r.errors for r in reports)) else 0


if __name__ == "__main__":
    sys.exit(main())
