"""Embedding providers and a file-based ChromaDB cache."""

from __future__ import annotations

import hashlib
import math
import re
from pathlib import Path
from typing import Protocol

from docheal.retry import with_retry

DIMENSIONS = 768


class Embedder(Protocol):
    name: str

    def embed(self, texts: list[str], role: str) -> list[list[float]]:
        """role is "query" (code) or "document" (docs)."""
        ...


class GeminiEmbedder:
    def __init__(self, api_key: str, model: str, batch_size: int = 20):
        from google import genai

        self.client = genai.Client(api_key=api_key)
        self.model = model
        self.batch_size = batch_size
        self.name = f"{model}@{DIMENSIONS}"

    def _prepare(self, text: str, role: str) -> str:
        # gemini-embedding-2 takes the task as a text prefix instead of `task_type`.
        if role == "query":
            return f"task: search result | query: {text}"
        title, _, body = text.partition("\n")
        return f"title: {title or 'none'} | text: {body or title}"

    def embed(self, texts: list[str], role: str) -> list[list[float]]:
        from google.genai import types

        legacy = self.model == "gemini-embedding-001"
        vectors: list[list[float]] = []
        for i in range(0, len(texts), self.batch_size):
            batch = texts[i : i + self.batch_size]
            if legacy:
                contents = batch
                task = "RETRIEVAL_QUERY" if role == "query" else "RETRIEVAL_DOCUMENT"
                config = types.EmbedContentConfig(output_dimensionality=DIMENSIONS, task_type=task)
            else:
                # Each input needs its own Content, otherwise they are merged into one vector.
                contents = [
                    types.Content(parts=[types.Part.from_text(text=self._prepare(t, role))])
                    for t in batch
                ]
                config = types.EmbedContentConfig(output_dimensionality=DIMENSIONS)
            response = with_retry(lambda c=contents, cfg=config: self.client.models.embed_content(
                model=self.model, contents=c, config=cfg
            ))
            got = [list(e.values) for e in response.embeddings or []]
            if len(got) != len(batch):
                raise RuntimeError(f"embedding API returned {len(got)} vectors for {len(batch)} inputs")
            vectors += [_unit(v) for v in got]
        return vectors


class LocalEmbedder:
    """Offline bag-of-identifiers hashing. Lexical only (NOT semantic): for tests and demos."""

    name = "local-hash"
    suggested_threshold = 0.35

    def embed(self, texts: list[str], role: str) -> list[list[float]]:
        vectors = []
        for text in texts:
            vector = [0.0] * 256
            for word in re.findall(r"[A-Za-z][a-z0-9]+|[A-Z]+(?![a-z])", text):
                h = int(hashlib.md5(word.lower().encode()).hexdigest(), 16)
                vector[h % 256] += 1.0
            vectors.append(_unit([math.sqrt(v) for v in vector]))
        return vectors


def _unit(vector: list[float]) -> list[float]:
    norm = math.sqrt(sum(v * v for v in vector))
    if norm == 0:
        return [1.0] + [0.0] * (len(vector) - 1)
    return [v / norm for v in vector]


class VectorStore:
    """ChromaDB collection used both as an embedding cache and for similarity search."""

    def __init__(self, embedder: Embedder, directory: Path | None = None):
        import chromadb
        from chromadb.config import Settings as ChromaSettings

        settings = ChromaSettings(anonymized_telemetry=False)
        if directory:
            directory.mkdir(parents=True, exist_ok=True)
            self.client = chromadb.PersistentClient(path=str(directory), settings=settings)
        else:
            self.client = chromadb.EphemeralClient(settings=settings)
        self.embedder = embedder
        tag = hashlib.sha256(embedder.name.encode()).hexdigest()[:10]
        self.cache = self.client.get_or_create_collection(f"cache-{tag}", embedding_function=None)

    def embed(self, texts: list[str], role: str) -> list[list[float]]:
        keys = [hashlib.sha256(f"{role}\0{t}".encode("utf-8", "replace")).hexdigest() for t in texts]
        found: dict[str, list[float]] = {}
        unique = list(dict.fromkeys(keys))
        for i in range(0, len(unique), 500):
            got = self.cache.get(ids=unique[i : i + 500], include=["embeddings"])
            for key, vector in zip(got["ids"], got["embeddings"], strict=True):
                found[key] = [float(v) for v in vector]
        missing = {k: t for k, t in zip(keys, texts, strict=True) if k not in found}
        items = list(missing.items())
        # Save after every slice so a rate-limit failure does not lose paid-for work.
        for i in range(0, len(items), 100):
            part = items[i : i + 100]
            vectors = self.embedder.embed([t for _, t in part], role)
            ids = [k for k, _ in part]
            self.cache.upsert(ids=ids, embeddings=vectors)
            found.update(zip(ids, vectors, strict=True))
        return [found[k] for k in keys]

    def nearest(
        self, documents: dict[str, str], queries: dict[str, str], top_k: int
    ) -> dict[str, list[tuple[str, float]]]:
        """For each query id return up to top_k (document id, cosine similarity)."""
        if not documents or not queries:
            return {}
        try:
            self.client.delete_collection("search")
        except Exception:  # noqa: BLE001 - collection does not exist yet
            pass
        index = self.client.create_collection(
            "search", embedding_function=None, configuration={"hnsw": {"space": "cosine"}}
        )
        doc_ids = list(documents)
        doc_vectors = self.embed([documents[d] for d in doc_ids], "document")
        for i in range(0, len(doc_ids), 500):
            index.add(ids=doc_ids[i : i + 500], embeddings=doc_vectors[i : i + 500])
        query_ids = list(queries)
        query_vectors = self.embed([queries[q] for q in query_ids], "query")
        result = index.query(
            query_embeddings=query_vectors, n_results=min(top_k, len(doc_ids)), include=["distances"]
        )
        return {
            q: [(d, 1.0 - dist) for d, dist in zip(ids, distances, strict=True)]
            for q, ids, distances in zip(query_ids, result["ids"], result["distances"], strict=True)
        }
