"""Core data structures shared by every pipeline stage."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field


@dataclass
class CodeChunk:
    """A semantic unit of code (function, class, endpoint, config key, ...)."""

    id: str  # "<path>::<qualified name>" - stable across line moves
    path: str
    qualname: str
    kind: str  # function | method | class | endpoint | cli_command | config | constant
    signature: str
    docstring: str
    source: str
    start_line: int
    end_line: int
    fingerprint: str  # ignores comments, whitespace, docstrings and local variable names
    names: list[str] = field(default_factory=list)  # strings a doc might use to refer to it

    @property
    def name(self) -> str:
        return self.qualname.rsplit(".", 1)[-1]

    @property
    def is_private(self) -> bool:
        if self.kind in ("config", "endpoint", "cli_command"):
            return False
        return any(p.startswith("_") and not p.startswith("__") for p in self.qualname.split("."))


@dataclass
class DocSection:
    """A markdown section: one heading plus the text up to the next heading."""

    id: str  # "<path>#<slug>/<slug>"
    path: str
    heading_path: list[str]
    content: str  # exact text (LF newlines), including the heading line
    start_line: int  # 1-based, inclusive
    end_line: int
    anchor: str
    code_spans: list[str] = field(default_factory=list)
    code_blocks: list[str] = field(default_factory=list)
    references: list[str] = field(default_factory=list)

    @property
    def title(self) -> str:
        return " > ".join(self.heading_path) or "(introduction)"


@dataclass
class Link:
    section_id: str
    chunk_id: str
    score: float
    method: str  # name | embedding | manual


@dataclass
class Change:
    """A meaningful difference between the base and head version of a code chunk."""

    type: str  # added | removed | modified | renamed | moved
    old: CodeChunk | None
    new: CodeChunk | None
    details: list[str] = field(default_factory=list)  # signature | body | value

    @property
    def chunk(self) -> CodeChunk:
        chunk = self.new or self.old
        assert chunk is not None
        return chunk

    @property
    def ids(self) -> set[str]:
        return {c.id for c in (self.old, self.new) if c}

    def describe(self) -> str:
        if self.type in ("renamed", "moved") and self.old and self.new:
            return f"{self.type}: `{self.old.id}` -> `{self.new.id}`"
        detail = f" ({', '.join(self.details)})" if self.details else ""
        return f"{self.type}{detail}: `{self.chunk.id}`"


@dataclass
class SectionResult:
    """Outcome for one suspect documentation section."""

    section_id: str
    path: str
    title: str
    anchor: str
    start_line: int
    end_line: int
    status: str  # accurate | fixed | review | error
    diagnosis: str = ""
    confidence: float = 0.0
    reasons: list[str] = field(default_factory=list)  # why a human is needed
    changes: list[str] = field(default_factory=list)
    old_content: str = ""
    new_content: str = ""  # corrected text (status=fixed) or draft (status=review)

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Report:
    base: str
    head: str
    results: list[SectionResult] = field(default_factory=list)
    changes: list[Change] = field(default_factory=list)
    skipped_changes: list[str] = field(default_factory=list)
    undocumented: list[str] = field(default_factory=list)
    unchecked: list[str] = field(default_factory=list)  # suspects over the cost limit
    warnings: list[str] = field(default_factory=list)
    new_files: dict[str, str] = field(default_factory=dict)  # path -> corrected file text

    def by_status(self, status: str) -> list[SectionResult]:
        return [r for r in self.results if r.status == status]

    def to_dict(self) -> dict:
        return {
            "base": self.base,
            "head": self.head,
            "changes": [c.describe() for c in self.changes],
            "skipped_changes": self.skipped_changes,
            "undocumented": self.undocumented,
            "unchecked": self.unchecked,
            "warnings": self.warnings,
            "results": [r.to_dict() for r in self.results],
            "fixed_files": sorted(self.new_files),
        }
