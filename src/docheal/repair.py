"""Apply LLM edits safely and run deterministic quality guards."""

from __future__ import annotations

import itertools
import re

from docheal.doc_parser import find_headings


class EditError(ValueError):
    pass


def apply_edits(content: str, edits: list[dict]) -> str:
    """Apply exact replacements. Every old_text must match exactly once, without overlaps."""
    spans: list[tuple[int, int, str]] = []
    for edit in edits:
        old, new = edit["old_text"], edit["new_text"]
        if not old:
            raise EditError("an edit has empty old_text")
        first = content.find(old)
        if first < 0:
            raise EditError(f"old_text not found: {old[:60]!r}")
        if content.find(old, first + 1) >= 0:
            raise EditError(f"old_text is ambiguous: {old[:60]!r}")
        if old != new:
            spans.append((first, first + len(old), new))
    if not spans:
        raise EditError("the model proposed no change")
    spans.sort()
    for left, right in itertools.pairwise(spans):
        if right[0] < left[1]:
            raise EditError("edits overlap")
    for start, end, new in reversed(spans):
        content = content[:start] + new + content[end:]
    return content


URL = re.compile(r"""(?:https?:|ftp:|data:|javascript:|(?<![\w/])//)[^\s)\]>"'`]*""", re.IGNORECASE)
LINK_TARGET = re.compile(r"\]\(\s*<?([^)\s>]+)|^\s*\[[^\]]+\]:\s*(\S+)", re.MULTILINE)
HTML_TAG = re.compile(r"<(?:!--|/?[a-zA-Z][\w-]*(?=[\s/>]))[^>]*>?")


def guard(original: str, corrected: str) -> list[str]:
    """Reasons a correction must not be applied automatically (independent of the LLM)."""
    problems = []
    old_lines, new_lines = original.split("\n"), corrected.split("\n")
    if [(h[1], h[2]) for h in find_headings(old_lines)] != [(h[1], h[2]) for h in find_headings(new_lines)]:
        problems.append("headings changed (anchors could break)")
    if _fences(original) != _fences(corrected):
        problems.append("code fences changed")
    # Protect against injected content: nothing new that links out or renders HTML.
    for label, pattern in (("URL", URL), ("link target", LINK_TARGET), ("HTML", HTML_TAG)):
        if set(pattern.findall(corrected)) - set(pattern.findall(original)):
            problems.append(f"adds new {label}")
    if "TODO" in corrected and corrected.count("TODO") > original.count("TODO"):
        problems.append("contains TODO markers")
    if len(original) > 200 and not 0.6 <= len(corrected) / len(original) <= 1.6:
        problems.append("section size changed a lot")
    kept = len(set(old_lines) & set(new_lines))
    if len(set(old_lines)) >= 8 and kept / len(set(old_lines)) < 0.5:
        problems.append("more than half of the lines were rewritten")
    return problems


def _fences(text: str) -> list[str]:
    return [line.strip() for line in text.split("\n") if re.match(r"^\s*(```|~~~)", line)]


def add_todo_marker(content: str, note: str) -> str:
    """Put a visible review marker under the heading of a draft."""
    note = " ".join(note.split())[:300]
    lines = content.split("\n")
    at = 1 if lines and lines[0].startswith("#") else 0
    marker = ["", f"> **TODO (docheal):** review before merging. {note}"]
    return "\n".join(lines[:at] + marker + lines[at:])
