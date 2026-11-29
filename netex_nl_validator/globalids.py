"""Cross-file id uniqueness.

A NeTEx id is meant to identify one object globally, not just within the delivery it appears in.
Operators that number objects per partition break that: EBS publishes `NL:EBS:Notice:3` as three
different notices in its IJV, VPR and ZW partitions.

Each document contributes `id -> fingerprint`, where the fingerprint summarises the object's type
and immediate content (see `context.element_fingerprint`). The same object re-published later
fingerprints identically and is not reported, since that is what a stable id is for.

Comparison is between *deliveries* (operator/partition, per `loader.delivery_key`), using the
newest file of each: an operator legitimately changes a notice's text in a later publication of the
same partition, but two partitions describing different objects under one id is the defect.

Rows go into an on-disk SQLite database rather than memory: the corpus has millions of ids.
"""

from __future__ import annotations

import sqlite3
import tempfile
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from .reference import codespace

RULE = "Algemeen.Uniekheid.Globaal"
TITLE = "Globaal unieke identificatie"


# What kind of id clash this is. They are different defects, so they are counted separately:
#   own  -- the id's own codespace publishes it twice with different content (EBS numbering its
#           notices per partition, so NL:EBS:Notice:3 is three different notices).
#   refs -- the same object delivered for two partitions, identical in substance but pointing at
#           each partition's own objects: one RouteLink, same geometry and distance, referring to
#           OperationalContext bus in one delivery and bus-nightBus in the other. Not a clash.
#   copy -- somebody embeds another party's object, as the profile allows for centrally maintained
#           data (§12.1), and their copy differs from the original -- an abridged DOVA tariff zone
#           inside an operator's delivery, say. Worth seeing, but not that publisher reusing an id.
OWN, REFS, COPY = "own", "refs", "copy"


@dataclass(slots=True)
class Conflict:
    element_id: str
    objects: int                        # number of distinct objects sharing this id
    occurrences: list[tuple[str, str]]  # (delivery, document), one per distinct object
    kind: str = OWN
    owners: tuple[str, ...] = ()        # organisations publishing a version of this object

    @property
    def codespace(self) -> str:
        return codespace(self.element_id)

    def to_dict(self) -> dict:
        return {
            "id": self.element_id,
            "objects": self.objects,
            "kind": self.kind,
            "codespace": self.codespace,
            "owners": list(self.owners),
            "deliveries": [delivery for delivery, _ in self.occurrences],
            "documents": [doc for _, doc in self.occurrences],
        }


class GlobalIdIndex:
    """Collects ids across documents and reports those naming more than one object."""

    def __init__(self, directory: Path | None = None):
        self._tmp = None if directory else tempfile.TemporaryDirectory(prefix="netex-ids-")
        base = directory or Path(self._tmp.name)
        base.mkdir(parents=True, exist_ok=True)
        self.path = base / "ids.sqlite"
        self.db = sqlite3.connect(self.path)
        self.db.executescript("""
            PRAGMA journal_mode = OFF;
            PRAGMA synchronous = OFF;
            CREATE TABLE ids (element_id TEXT NOT NULL, fingerprint INTEGER NOT NULL,
                              core INTEGER NOT NULL, document TEXT NOT NULL, delivery TEXT NOT NULL,
                              owner TEXT NOT NULL, ord REAL NOT NULL);
        """)
        self.documents = 0
        self._ready = False

    def add(self, document: str, delivery: str, owner: str, order: float,
            ids: dict[str, tuple[int, int]]) -> None:
        """Add one document's ids, each mapped to its (substance, substance+refs) fingerprints.

        `order` ranks documents of the same delivery, newest last.
        """
        self.db.executemany("INSERT INTO ids VALUES (?, ?, ?, ?, ?, ?, ?)",
                            ((i, full, core, document, delivery, owner, order)
                             for i, (core, full) in ids.items()))
        self._ready = False
        self.documents += 1

    # The newest file of each delivery, which is the state the id currently names there.
    _LATEST = "latest"
    _SELECT_LATEST = """
        SELECT element_id, fingerprint, core, document, delivery, owner FROM (
            SELECT element_id, fingerprint, core, document, delivery, owner,
                   ROW_NUMBER() OVER (PARTITION BY element_id, delivery ORDER BY ord DESC) AS rn
            FROM ids)
        WHERE rn = 1
    """

    def _prepare(self) -> None:
        """Materialise the newest row per (id, delivery) once.

        Querying the window function per conflicting id re-scans the whole table each time, which
        on a corpus of tens of millions of ids never finishes; one temp table and an index on it
        turn the per-id lookups into index seeks.
        """
        if self._ready:
            return
        self.db.commit()
        self.db.execute("CREATE INDEX IF NOT EXISTS ids_by_id ON ids (element_id, delivery)")
        self.db.executescript(f"""
            DROP TABLE IF EXISTS latest;
            CREATE TABLE latest AS {self._SELECT_LATEST};
            CREATE INDEX latest_by_id ON latest (element_id);
        """)
        self._ready = True

    def conflicts(self, limit: int | None = None) -> list[Conflict]:
        """Ids naming different objects in different deliveries, worst (most objects) first."""
        self._prepare()
        rows = self.db.execute(f"""
            SELECT element_id, COUNT(DISTINCT fingerprint) AS objects,
                   COUNT(DISTINCT core) AS substances
            FROM {self._LATEST} GROUP BY element_id HAVING objects > 1
            ORDER BY substances DESC, objects DESC, element_id
        """ + (f" LIMIT {int(limit)}" if limit else "")).fetchall()
        out = []
        for element_id, objects, substances in rows:
            occurrences = self.db.execute(f"""
                SELECT delivery, document, owner, MIN(fingerprint) FROM {self._LATEST}
                WHERE element_id = ? GROUP BY fingerprint ORDER BY delivery
            """, (element_id,)).fetchall()
            owners = tuple(dict.fromkeys(o for _, _, o, _ in occurrences))
            space = codespace(element_id)
            if any(o != space for o in owners):
                kind = COPY
            elif substances > 1:
                kind = OWN
            else:
                kind = REFS       # same object, pointed at each partition's own context
            out.append(Conflict(element_id, objects, [(d, doc) for d, doc, _, _ in occurrences],
                                kind, owners))
        return out

    def conflicts_by_codespace(self) -> dict[str, int]:
        """Per codespace, the ids it publishes itself under more than one object (kind 'own')."""
        self._prepare()
        rows = self.db.execute(f"""
            SELECT element_id, COUNT(DISTINCT owner) AS owners, MIN(owner) AS only_owner
            FROM {self._LATEST} GROUP BY element_id
            HAVING COUNT(DISTINCT core) > 1
        """).fetchall()
        out: dict[str, int] = {}
        for element_id, owners, only_owner in rows:
            space = codespace(element_id)
            if owners == 1 and only_owner == space:
                out[space] = out.get(space, 0) + 1
        return out

    def total_conflicts(self) -> int:
        """Ids whose objects differ in substance, not merely in which partition they point at."""
        self._prepare()
        (n,) = self.db.execute(f"""
            SELECT COUNT(*) FROM (SELECT element_id FROM {self._LATEST} GROUP BY element_id
                                  HAVING COUNT(DISTINCT core) > 1)
        """).fetchone()
        return n

    def close(self) -> None:
        self.db.close()
        if self._tmp is not None:
            self._tmp.cleanup()

    def __enter__(self) -> GlobalIdIndex:
        return self

    def __exit__(self, *exc) -> None:
        self.close()


def describe(conflicts: list[Conflict], samples: int = 3) -> Iterator[str]:
    """Lines for the text report."""
    for c in conflicts:
        yield (f"  E {c.objects:>7}× {c.element_id} benoemt {c.objects} verschillende objecten"
               + (f" (kopieën bij {', '.join(c.owners)})" if c.kind == COPY else ""))
        for delivery, doc in c.occurrences[:samples]:
            yield f"              {delivery}: {doc}"
        if len(c.occurrences) > samples:
            yield f"              … en {len(c.occurrences) - samples} andere"
