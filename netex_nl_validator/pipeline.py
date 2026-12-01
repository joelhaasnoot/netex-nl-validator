"""The nightly run: refresh the mirror, validate it, publish an HTML report.

One pass over each document: the official CEN NeTEx schema, including its key/keyref constraints,
plus every profile rule. `--netex-max-mb` bounds the *schema* by document size -- a document over
it is still checked against every rule -- and defaults to no bound, because a conforming delivery
validates quickly. A delivery that breaks the schema is slow, since libxml2 backtracks through its
content models on every error, so a corpus in a bad state is where the bound earns its keep.

The cross-file id check is off: it compares objects by fingerprint, which tells a real clash from
the same object delivered for two partitions only approximately, so it is run by hand
(`--global-ids`) rather than published.

The report is written under a dated folder with `latest` pointing at it.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from . import fetch as fetch_module
from . import htmlreport
from .cli import main as validate
from .reference import REFERENCE_DIR



# Examples kept per rule per file. The counts are complete whatever this is; this bounds the
# *locations* a reader gets, which is what a finding class's page lists. Three is enough to see
# what a finding looks like and too few to work from: fifty is a morning's worth of fixes for the
# worst class in the worst file, and still keeps findings.json in the tens of megabytes and the
# biggest class page well under a megabyte. Raise it with SAMPLES where that is not enough.
SAMPLES = 50


def _env(name: str, default: str) -> str:
    return os.environ.get(name, default)


def run(data_dir: Path, out_dir: Path, *, jobs: int | None, netex_max_mb: float | None,
        fetch: bool = True, keep: int = 14, quiet: bool = False, since: str = "365d",
        samples: int = SAMPLES) -> Path:
    """Do one nightly run. Returns the folder holding this run's report."""
    started = time.perf_counter()
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    run_dir = out_dir / stamp
    run_dir.mkdir(parents=True, exist_ok=True)
    findings_json = run_dir / "findings.json"
    common = ["--quiet"] if quiet else []
    # A nightly health check is about what operators publish now: NDOV's test folder holds dozens
    # of historical copies of the national export, and a 2018 conversion says nothing about today.
    common += ["--skip-test", "--since", since]
    if jobs:
        common += ["-j", str(jobs)]

    if fetch:
        _log("fetching", f"{data_dir} + CHB reference data")
        # Prune: NDOV's listing is a rolling window, and a mirror that only adds keeps scoring
        # deliveries nobody publishes any more. The corpus is exactly what is live.
        mirrored = fetch_module.mirror(data_dir, quiet=True, prune_mode="on")
        reference = fetch_module.mirror_reference(data_dir.parent / REFERENCE_DIR, quiet=True)
        _log("fetched", f"{len(mirrored)} documents (everything data.ndovloket.nl publishes), "
                        f"{len(reference)} reference files")

    bound = ["--xsd-max-mb", str(netex_max_mb)] if netex_max_mb else []
    _log("validating", "CEN NeTEx schema + profile rules, all documents"
         + (f" (schema only up to {netex_max_mb:g} MB; larger ones still get every rule)"
            if netex_max_mb else ""))
    validate([str(data_dir), *common, "--xsd", "netex", "--samples", str(samples), *bound,
              "--json", str(findings_json), "--summary-only", "-o", str(run_dir / "summary.txt")])

    payloads = [json.loads(findings_json.read_text(encoding="utf-8"))] if findings_json.exists() else []
    htmlreport.write_site_from_payloads(payloads, run_dir / "site")
    _link_latest(out_dir, stamp)
    _prune(out_dir, keep)
    _log("done", f"{run_dir / 'site' / 'index.html'} in {(time.perf_counter() - started) / 60:.0f} min")
    return run_dir


def _log(stage: str, message: str) -> None:
    print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {stage}: {message}", flush=True)


def _link_latest(out_dir: Path, stamp: str) -> None:
    latest = out_dir / "latest"
    if latest.is_symlink() or latest.exists():
        latest.unlink() if latest.is_symlink() else shutil.rmtree(latest, ignore_errors=True)
    try:
        latest.symlink_to(stamp, target_is_directory=True)
    except OSError:           # a volume that cannot do symlinks: copy the site instead
        shutil.copytree(out_dir / stamp / "site", latest / "site")


def _prune(out_dir: Path, keep: int) -> None:
    runs = sorted((p for p in out_dir.iterdir() if p.is_dir() and p.name[:4].isdigit()),
                  key=lambda p: p.name, reverse=True)
    for old in runs[keep:]:
        shutil.rmtree(old, ignore_errors=True)
        _log("pruned", str(old))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="netex-nl-nightly",
        description="Mirror data.ndovloket.nl, validate everything, write an HTML report.")
    ap.add_argument("--data-dir", type=Path, default=Path(_env("DATA_DIR", "/data")),
                    help="where the NDOV mirror is kept (default: $DATA_DIR or /data)")
    ap.add_argument("--out-dir", type=Path, default=Path(_env("OUT_DIR", "/reports")),
                    help="where reports are written (default: $OUT_DIR or /reports)")
    ap.add_argument("-j", "--jobs", type=int, default=int(_env("JOBS", "0")) or None,
                    help="worker processes (default: let the validator decide from CPU and memory)")
    ap.add_argument("--netex-max-mb", type=float, default=float(_env("NETEX_MAX_MB", "0")) or None,
                    help="skip documents larger than this in the NeTEx pass (default: no bound)")
    ap.add_argument("--since", default=_env("SINCE", "365d"), metavar="WHEN",
                    help="ignore documents published before WHEN, a date or an age in days "
                         "(default 365d); test material is always ignored")
    ap.add_argument("--no-fetch", action="store_true", help="validate the mirror as it is")
    ap.add_argument("--keep", type=int, default=int(_env("KEEP_RUNS", "14")),
                    help="how many dated runs to keep (default 14)")
    ap.add_argument("--samples", type=int, default=int(_env("SAMPLES", str(SAMPLES))),
                    help=f"example findings kept per rule per file, listed per finding class in "
                         f"the report (default {SAMPLES}, or $SAMPLES)")
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args(argv)

    try:
        run(args.data_dir, args.out_dir, jobs=args.jobs, netex_max_mb=args.netex_max_mb,
            fetch=not args.no_fetch, keep=args.keep, quiet=args.quiet, since=args.since,
            samples=args.samples)
    except Exception as e:  # noqa: BLE001 - a nightly job reports its failure and exits non-zero
        _log("failed", f"{type(e).__name__}: {e}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
