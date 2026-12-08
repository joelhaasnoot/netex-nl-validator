"""Result types: individual issues aggregated per rule, per file."""

from __future__ import annotations

from dataclasses import dataclass, field

ERROR = "error"
WARNING = "warning"


@dataclass(slots=True)
class Sample:
    line: int | None
    element_id: str | None
    message: str

    def to_dict(self) -> dict:
        return {"line": self.line, "id": self.element_id, "message": self.message}


@dataclass(slots=True)
class RuleResult:
    """All violations of one rule (or one XSD error class) within one document."""
    rule_id: str
    severity: str
    title: str
    count: int = 0
    samples: list[Sample] = field(default_factory=list)
    source: str = "profiel"     # "profiel" (BISON), "openov" (this validator's own) or
                                # "netex" (the documentation in the NeTEx schema)

    def to_dict(self) -> dict:
        return {
            "rule": self.rule_id,
            "severity": self.severity,
            "title": self.title,
            "source": self.source,
            "count": self.count,
            "samples": [s.to_dict() for s in self.samples],
        }


@dataclass(slots=True)
class FileReport:
    path: str
    member: str | None = None           # entry name when the source is a zip archive
    profiles: list[str] = field(default_factory=list)
    declared_versions: list[str] = field(default_factory=list)
    location_system: str | None = None
    schemas: list[str] = field(default_factory=list)   # schemas the document was validated against
    # id -> (substance, substance+refs) fingerprints, for the cross-file uniqueness check
    ids: dict[str, tuple[int, int]] | None = None
    size_bytes: int = 0
    seconds: float = 0.0
    published: str | None = None        # when NDOV published it (ISO date)
    valid_from: str | None = None       # the delivery's own ValidBetween, widest span of its frames
    valid_to: str | None = None
    fatal: str | None = None            # unreadable / not well-formed
    results: dict[str, RuleResult] = field(default_factory=dict)

    @property
    def name(self) -> str:
        return f"{self.path}!{self.member}" if self.member else self.path

    @property
    def errors(self) -> int:
        n = sum(r.count for r in self.results.values() if r.severity == ERROR)
        return n + (1 if self.fatal else 0)

    @property
    def warnings(self) -> int:
        return sum(r.count for r in self.results.values() if r.severity == WARNING)

    def to_dict(self) -> dict:
        return {
            "file": self.name,
            "profiles": self.profiles,
            "declared_versions": self.declared_versions,
            "location_system": self.location_system,
            "schemas": self.schemas,
            "size_bytes": self.size_bytes,
            "seconds": round(self.seconds, 3),
            "published": self.published,
            "valid_from": self.valid_from,
            "valid_to": self.valid_to,
            "fatal": self.fatal,
            "errors": self.errors,
            "warnings": self.warnings,
            "results": [r.to_dict() for r in sorted_results(self)],
        }


def sorted_results(report: FileReport) -> list[RuleResult]:
    return sorted(report.results.values(), key=lambda r: (r.severity != ERROR, -r.count, r.rule_id))


class Collector:
    """Accumulates issues into per-rule buckets, keeping a bounded number of samples."""

    def __init__(self, report: FileReport, max_samples: int):
        self.report = report
        self.max_samples = max_samples

    def wants_sample(self, rule_id: str) -> bool:
        res = self.report.results.get(rule_id)
        return res is None or len(res.samples) < self.max_samples

    def add(self, rule_id: str, severity: str, title: str, message: str,
            line: int | None = None, element_id: str | None = None,
            source: str = "profiel") -> None:
        res = self.report.results.get(rule_id)
        if res is None:
            res = self.report.results[rule_id] = RuleResult(rule_id, severity, title, source=source)
        res.count += 1
        if len(res.samples) < self.max_samples:
            res.samples.append(Sample(line, element_id, message))
