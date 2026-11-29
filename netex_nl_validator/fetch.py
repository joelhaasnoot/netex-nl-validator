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


def mirror(dest_dir: Path, base_url: str = DEFAULT_BASE_URL, include: str | None = None,
           jobs: int = 8, quiet: bool = False) -> list[Path]:
    """Download (or refresh) all remote files into dest_dir. Returns the local paths."""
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
    return [p for p in paths if p.exists()]
