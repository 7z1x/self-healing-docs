"""The code-to-docs link graph."""

from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from pathlib import Path

from docheal.config import Settings
from docheal.embeddings import VectorStore
from docheal.models import CodeChunk, DocSection, Link

GRAPH_VERSION = 1
MAX_SHARED_NAME = 3


def _is_distinctive(name: str) -> bool:
    """Safe to match in plain prose (not a common English word)."""
    if len(name) < 4:
        return False
    return bool("_" in name or "." in name or re.search(r"[a-z][A-Z]", name) or name.startswith("--"))


def _pattern(name: str) -> re.Pattern[str]:
    left = r"(?<![\w-])" if name.startswith("-") else r"(?<![\w])"
    if name.startswith("/") or " /" in name:
        return re.compile(re.escape(name) + r"(?![\w/{<-])")
    return re.compile(left + re.escape(name) + r"(?![\w-])")


def _is_generic_member(name: str, chunk: CodeChunk) -> bool:
    """A one-word method name such as `run`, `name` or `exit`."""
    return chunk.kind == "method" and name == chunk.name and not _is_distinctive(name)


def name_score(section: DocSection, chunk: CodeChunk, owners: dict[str, int]) -> float:
    """How strongly the section's text names this chunk (0 = no mention).

    Inline code or the heading is the strongest signal, a fenced example is weaker (examples
    define their own `main`, `User`, ...), and plain prose only counts for distinctive names.
    """
    spans = "\n".join(section.code_spans + section.heading_path[-1:])
    blocks = "\n".join(section.code_blocks)
    mentions_file = chunk.path in section.content
    best = 0.0
    for name in chunk.names:
        if len(name) < 2:
            continue
        shared = owners.get(name, 1)
        # A name defined in many places says nothing unless the section points at this file.
        if shared > MAX_SHARED_NAME and not mentions_file:
            continue
        pattern = _pattern(name)
        if _is_generic_member(name, chunk) and not mentions_file:
            # `.exit()` or `name` alone is too vague: require the class or a call on an object.
            owner = chunk.qualname.rsplit(".", 2)[-2]
            called = re.search(rf"\.{re.escape(name)}\(", section.content)
            if not (called and _pattern(owner).search(section.content)):
                continue
        if pattern.search(spans):
            score = 1.0
        elif pattern.search(blocks):
            score = 0.9
        elif pattern.search(section.content) and (
            _is_distinctive(name)
            or name.startswith("/")
            or " /" in name
            or re.search(rf"(?<![\w.]){re.escape(name)}\(", section.content)
        ):
            score = 0.85
        else:
            continue
        if shared > 1 and not mentions_file:
            score *= max(0.4, 1.0 / shared**0.5)
        best = max(best, round(score, 3))
    return best


def embedding_text(item: CodeChunk | DocSection) -> str:
    if isinstance(item, CodeChunk):
        return f"{item.kind} {item.qualname}\n{item.signature}\n{item.docstring}\n{item.source[:5000]}"
    return f"{item.title}\n{item.content[:6000]}"


class Graph:
    def __init__(self, chunks: dict[str, CodeChunk], sections: dict[str, DocSection], links: list[Link]):
        self.chunks = chunks
        self.sections = sections
        self.links = links
        self.by_chunk: dict[str, list[Link]] = defaultdict(list)
        for link in links:
            self.by_chunk[link.chunk_id].append(link)

    def links_for(self, chunk_id: str) -> list[Link]:
        return self.by_chunk.get(chunk_id, [])

    def to_json(self) -> dict:
        return {
            "version": GRAPH_VERSION,
            "chunks": {
                c.id: {"kind": c.kind, "path": c.path, "signature": c.signature, "fingerprint": c.fingerprint}
                for c in sorted(self.chunks.values(), key=lambda c: c.id)
            },
            "sections": {
                s.id: {
                    "path": s.path, "heading_path": s.heading_path, "references": s.references,
                    "content_hash": hashlib.sha256(s.content.encode()).hexdigest()[:20],
                }
                for s in sorted(self.sections.values(), key=lambda s: s.id)
            },
            "links": [
                {"section": x.section_id, "chunk": x.chunk_id, "score": round(x.score, 3), "method": x.method}
                for x in sorted(self.links, key=lambda x: (x.section_id, x.chunk_id))
            ],
        }

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.to_json(), indent=2) + "\n", encoding="utf-8")


def manual_links(stored: str | None) -> list[Link]:
    """Hand-written links (`"method": "manual"`) survive rebuilds."""
    if not stored:
        return []
    try:
        data = json.loads(stored)
        return [
            Link(x["section"], x["chunk"], 1.0, "manual")
            for x in data.get("links", []) if x.get("method") == "manual"
        ]
    except (ValueError, KeyError, TypeError, AttributeError):
        return []


def build_graph(
    chunks: list[CodeChunk],
    sections: list[DocSection],
    settings: Settings,
    store: VectorStore | None,
    manual: list[Link] | None = None,
) -> Graph:
    chunk_map = {c.id: c for c in chunks}
    section_map = {s.id: s for s in sections}
    owners: dict[str, int] = defaultdict(int)
    for chunk in chunk_map.values():
        for name in chunk.names:
            owners[name] += 1

    links: dict[tuple[str, str], Link] = {}
    for link in manual or []:
        if link.chunk_id in chunk_map and link.section_id in section_map:
            links[(link.section_id, link.chunk_id)] = link

    for chunk in chunk_map.values():
        for section in section_map.values():
            if not any(n in section.content for n in chunk.names):
                continue  # cheap pre-filter
            score = name_score(section, chunk, owners)
            if score >= 0.4:
                links.setdefault((section.id, chunk.id), Link(section.id, chunk.id, score, "name"))

    if store:
        # Private helpers are only linked by explicit mention.
        queries = {c.id: embedding_text(c) for c in chunk_map.values() if not c.is_private}
        documents = {s.id: embedding_text(s) for s in section_map.values()}
        for chunk_id, hits in store.nearest(documents, queries, settings.embedding_top_k).items():
            for section_id, similarity in hits:
                if similarity >= settings.similarity_threshold:
                    links.setdefault(
                        (section_id, chunk_id), Link(section_id, chunk_id, similarity, "embedding")
                    )
    return Graph(chunk_map, section_map, list(links.values()))
