"""Detect meaningful code changes by comparing chunks, not raw diff lines."""

from __future__ import annotations

import ast
import re
from collections import defaultdict

from docheal.code_parser import digest
from docheal.models import Change, CodeChunk


def _identity(chunk: CodeChunk) -> str | None:
    """Fingerprint with the chunk's own name removed, to recognise renames."""
    if chunk.kind in ("config", "constant") or not chunk.path.endswith(".py"):
        return None
    try:
        tree = ast.parse(_dedent(chunk.source))
    except (SyntaxError, ValueError):
        return None
    node = tree.body[0] if tree.body else None
    if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return None
    body = node.body
    if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
        body = body[1:]
    # Trivial bodies (`pass`, `return x`) are too common to prove a rename.
    if len(ast.dump(ast.Module(body=body, type_ignores=[]))) < 120:
        return None
    node.name = "_"
    node.body = body or [ast.Pass()]
    return digest(ast.dump(node))


def _dedent(source: str) -> str:
    """Remove the first line's indentation (textwrap.dedent breaks on multi-line strings)."""
    first = source.split("\n", 1)[0]
    indent = len(first) - len(first.lstrip())
    if not indent:
        return source
    return re.sub(rf"(?m)^[ \t]{{{indent}}}", "", source)


def _details(old: CodeChunk, new: CodeChunk) -> list[str]:
    if old.kind in ("constant", "config") and "\n" not in old.signature:
        return ["value"]
    return ["signature"] if old.signature != new.signature else ["body"]


def detect_changes(
    old_chunks: list[CodeChunk], new_chunks: list[CodeChunk]
) -> tuple[list[Change], list[str]]:
    """Compare all chunks of the changed files. Returns (changes, skipped notes)."""
    old = {c.id: c for c in old_chunks}
    new = {c.id: c for c in new_chunks}
    changes: list[Change] = []
    skipped: list[str] = []

    for chunk_id in old.keys() & new.keys():
        a, b = old[chunk_id], new[chunk_id]
        if a.fingerprint != b.fingerprint:
            changes.append(Change("modified", a, b, _details(a, b)))
        elif a.source != b.source:
            skipped.append(f"{chunk_id}: comments, formatting, docstring or local names only")

    removed = [old[i] for i in sorted(old.keys() - new.keys())]
    added = [new[i] for i in sorted(new.keys() - old.keys())]

    def pair(key, change_type: str) -> None:
        groups: dict[object, list[CodeChunk]] = defaultdict(list)
        for chunk in added:
            groups[key(chunk)].append(chunk)
        counts: dict[object, int] = defaultdict(int)
        for chunk in removed:
            counts[key(chunk)] += 1
        for chunk in list(removed):
            k = key(chunk)
            if k is not None and counts[k] == 1 and len(groups.get(k, [])) == 1:
                target = groups[k][0]
                if target in added:
                    changes.append(Change(change_type, chunk, target))
                    removed.remove(chunk)
                    added.remove(target)

    pair(lambda c: (c.qualname, c.fingerprint), "moved")
    pair(lambda c: (c.path, c.kind, i) if (i := _identity(c)) else None, "renamed")

    changes += [Change("removed", c, None) for c in removed]
    changes += [Change("added", None, c) for c in added]
    changes.sort(key=lambda c: c.chunk.id)
    return changes, sorted(skipped)
