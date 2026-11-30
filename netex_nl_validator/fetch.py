"""Mirror the NDOV Loket NeTEx directory listing to a local cache."""

from __future__ import annotations

import email.utils
import os
import re
import sys
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

DEFAULT_BASE_URL = "https://data.ndovloket.nl/netex/"
# The CHB stop register: the authoritative source for NL:CHB:Quay / StopPlace ids that deliveries
# reference. Published outside the NeTEx tree, in BISON TMI8 format.
REFERENCE_URLS = ("https://data.ndovloket.nl/haltes/",)

# The listing is served by Cherokee; each entry is an <a class="link"> in a table row.
_LINK_RE = re.compile(r'<a class="link" href="([^"]+)">')

_NETEX_SUFFIXES = (".xml", ".xml.gz", ".zip")


def mirror_reference(dest_dir: Path, urls: tuple[str, ...] = REFERENCE_URLS,
                     quiet: bool = False) -> list[Path]:
    """Mirror the central reference exports (CHB) that live outside the NeTEx tree."""
    out: list[Path] = []
    for url in urls:
        name = url.rstrip("/").rsplit("/", 1)[-1]
        out.extend(mirror(dest_dir / name, url, quiet=quiet))
    return out


def list_remote(base_url: str = DEFAULT_BASE_URL) -> list[str]:
    """Recursively list all files below base_url; returns paths relative to base_url."""
    out: list[str] = []

    def walk(rel: str) -> None:
        with urllib.request.urlopen(base_url + rel, timeout=60) as resp:
            html = resp.read().decode("utf-8", "replace")
        for href in _LINK_RE.findall(html):
            if href.startswith(("..", "/", "?")) or "://" in href:
                continue
            if href.endswith("/"):
                walk(rel + href)
            elif href.lower().endswith(_NETEX_SUFFIXES):
                out.append(rel + href)

    walk("")
    return sorted(out)


def _download(url: str, dest: Path) -> tuple[str, str]:
    req = urllib.request.Request(url)
    if dest.exists():
        req.add_header("If-Modified-Since", email.utils.formatdate(dest.stat().st_mtime, usegmt=True))
    try:
        with urllib.request.urlopen(req, timeout=300) as resp:
            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp = dest.with_name(dest.name + ".part")
            with open(tmp, "wb") as fh:
                while chunk := resp.read(1 << 20):
                    fh.write(chunk)
            os.replace(tmp, dest)
            lm = resp.headers.get("Last-Modified")
            if lm:
                ts = email.utils.parsedate_to_datetime(lm).timestamp()
                os.utime(dest, (ts, ts))
            return url, "downloaded"
    except urllib.error.HTTPError as e:
        if e.code == 304:
            return url, "up-to-date"
        return url, f"error: HTTP {e.code}"
    except Exception as e:  # noqa: BLE001 - report and continue with other files
        return url, f"error: {e}"


def stale(dest_dir: Path, rels: list[str]) -> list[Path]:
    """Mirrored documents that are no longer published.

    NDOV withdraws a delivery by dropping it from the listing, and the mirror only ever adds, so
    a withdrawn file stays on disk and keeps counting towards the corpus and the scores. This is
    what `--prune` removes: files under dest_dir with a NeTEx suffix that the listing no longer
    mentions. Nothing else is touched.
    """
    wanted = {(dest_dir / r).resolve() for r in rels}
    return sorted(p for p in dest_dir.rglob("*")
                  if p.is_file() and p.name.lower().endswith(_NETEX_SUFFIXES)
                  and p.resolve() not in wanted)


def prune(dest_dir: Path, rels: list[str], dry_run: bool = True,
          quiet: bool = False) -> list[Path]:
    """Remove (or, dry, just report) mirrored documents that are no longer published."""
    gone = stale(dest_dir, rels)
    for p in gone:
        if not quiet:
            verb = "would remove" if dry_run else "removed"
            print(f"[prune] {verb} {p}", file=sys.stderr)
        if not dry_run:
            p.unlink()
    if not dry_run:                       # tidy up directories the delete emptied
        for d in sorted((d for d in dest_dir.rglob("*") if d.is_dir()),
                        key=lambda d: len(d.parts), reverse=True):
            if not any(d.iterdir()):
                d.rmdir()
    total = sum(1 for p in dest_dir.rglob("*")
                if p.is_file() and p.name.lower().endswith(_NETEX_SUFFIXES))
    # One line even on a quiet run: what the corpus is made of belongs in the log.
    print(f"[prune] {len(gone)} no longer published, {total} mirrored, {len(rels)} published"
          + (" (dry run, nothing removed)" if dry_run else ""), file=sys.stderr)
    return gone


def mirror(dest_dir: Path, base_url: str = DEFAULT_BASE_URL, include: str | None = None,
           jobs: int = 8, quiet: bool = False, prune_mode: str | None = None) -> list[Path]:
    """Download (or refresh) all remote files into dest_dir. Returns the local paths.

    `prune_mode` is None, "dry" or "on": with a listing in hand this is the moment to notice what
    the server no longer publishes. Pruning is refused alongside `include`, because a filtered
    listing says nothing about the files it filtered out.
    """
    rels = list_remote(base_url)
    if include:
        rx = re.compile(include)
        rels = [r for r in rels if rx.search(r)]
    paths = [dest_dir / r for r in rels]
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        futs = [pool.submit(_download, base_url + r, p) for r, p in zip(rels, paths, strict=True)]
        for fut in as_completed(futs):
            url, status = fut.result()
            if not quiet or status.startswith("error"):
                print(f"[fetch] {status:<11} {url}", file=sys.stderr)
    if prune_mode:
        if include:
            print("[prune] skipped: --include means the listing is partial", file=sys.stderr)
        else:
            prune(dest_dir, rels, dry_run=prune_mode == "dry", quiet=quiet)
    return [p for p in paths if p.exists()]
