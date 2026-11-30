"""Split markdown documents into sections and extract code references."""

from __future__ import annotations

import re

from docheal.models import DocSection

ATX = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+(.*?))?(?:[ \t]+#+)?[ \t]*$")
SETEXT = re.compile(r"^ {0,3}(=+|-+)[ \t]*$")
FENCE = re.compile(r"^[ \t]*(`{3,}|~{3,})(.*)$")


def normalise(text: str) -> str:
    return text.lstrip("\ufeff").replace("\r\n", "\n")


def slugify(heading: str) -> str:
    """GitHub-style heading anchor."""
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", heading)
    text = re.sub(r"<[^>]+>", "", text).strip().lower()
    text = re.sub(r"[^\w\- ]", "", text)
    return text.replace(" ", "-")


def find_headings(lines: list[str]) -> list[tuple[int, int, str]]:
    """(line index, level, text) for every heading outside code fences and front matter."""
    headings: list[tuple[int, int, str]] = []
    fence: str | None = None
    start = 0
    if lines and lines[0].strip() == "---":
        start = next((i + 1 for i in range(1, len(lines)) if lines[i].strip() == "---"), 0)
    for i in range(start, len(lines)):
        line = lines[i]
        match = FENCE.match(line)
        if fence:
            if match and match[1][0] == fence[0] and len(match[1]) >= len(fence) and not match[2].strip():
                fence = None
            continue
        if match:
            fence = match[1]
            continue
        atx = ATX.match(line)
        if atx:
            headings.append((i, len(atx[1]), (atx[2] or "").strip()))
            continue
        under = SETEXT.match(line)
        if under and i > start:
            prev = lines[i - 1]
            is_paragraph = prev.strip() and not re.match(r"^\s*([#>|*+\-`~<]|\d+[.)]\s)", prev)
            alone = i - 2 < start or not lines[i - 2].strip()
            if is_paragraph and alone:
                headings.append((i - 1, 1 if under[1][0] == "=" else 2, prev.strip()))
    return headings


def extract_code(content: str) -> tuple[list[str], list[str]]:
    """Return (inline code spans, fenced code block bodies)."""
    blocks: list[str] = []
    prose: list[str] = []
    fence: str | None = None
    current: list[str] = []
    for line in content.split("\n"):
        match = FENCE.match(line)
        if fence:
            if match and match[1][0] == fence[0] and len(match[1]) >= len(fence):
                blocks.append("\n".join(current))
                fence, current = None, []
            else:
                current.append(line)
        elif match:
            fence = match[1]
        else:
            prose.append(line)
    if fence:
        blocks.append("\n".join(current))
    spans = [m[1].strip() for m in re.finditer(r"(?<!`)`([^`\n]+)`(?!`)", "\n".join(prose))]
    return spans, blocks


def code_references(spans: list[str], blocks: list[str]) -> list[str]:
    """Identifiers, flags, env vars, calls and endpoint paths mentioned in code formatting."""
    text = "\n".join(spans + blocks)
    patterns = [
        r"--[a-zA-Z][\w-]*",
        r"\b[A-Z][A-Z0-9]*_[A-Z0-9_]+\b",
        r"\b([A-Za-z_][\w.]*)\s*\(",
        r"(?<![\w.])/[A-Za-z0-9_{}<>:\-]+(?:/[A-Za-z0-9_{}<>:\-]*)*",
    ]
    found: list[str] = []
    for pattern in patterns:
        found += re.findall(pattern, text)
    found += [s for s in spans if re.fullmatch(r"[A-Za-z_][\w.\-]*", s)]
    return sorted(set(found))


def parse_markdown(path: str, text: str) -> list[DocSection]:
    lines = normalise(text).split("\n")
    headings = find_headings(lines)
    bounds: list[tuple[int, int, str]] = list(headings)
    if not headings or headings[0][0] > 0:
        bounds.insert(0, (0, 0, ""))
    sections: list[DocSection] = []
    stack: list[tuple[int, str]] = []
    anchors: dict[str, int] = {}
    ids: dict[str, int] = {}
    for n, (start, level, heading) in enumerate(bounds):
        end = bounds[n + 1][0] if n + 1 < len(bounds) else len(lines)
        content = "\n".join(lines[start:end]).rstrip("\n")
        anchor = ""
        if level:
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, heading))
            anchor = slugify(heading)
            count = anchors.get(anchor, 0)
            anchors[anchor] = count + 1
            if count:
                anchor = f"{anchor}-{count}"
        if not content.strip():
            continue
        heading_path = [h for _, h in stack] if level else []
        base_id = f"{path}#{'/'.join(slugify(h) for h in heading_path)}"
        ids[base_id] = ids.get(base_id, 0) + 1
        section_id = base_id if ids[base_id] == 1 else f"{base_id}~{ids[base_id]}"
        spans, blocks = extract_code(content)
        sections.append(DocSection(
            id=section_id, path=path, heading_path=heading_path, content=content,
            start_line=start + 1, end_line=start + content.count("\n") + 1, anchor=anchor,
            code_spans=spans, code_blocks=blocks, references=code_references(spans, blocks),
        ))
    return sections


def replace_sections(text: str, replacements: list[tuple[DocSection, str]]) -> str:
    """Splice corrected sections back into a file, keeping BOM and newline style."""
    bom = "\ufeff" if text.startswith("\ufeff") else ""
    newline = "\r\n" if "\r\n" in text else "\n"
    lines = normalise(text).split("\n")
    for section, new_content in sorted(replacements, key=lambda r: r[0].start_line, reverse=True):
        current = "\n".join(lines[section.start_line - 1 : section.end_line])
        if current != section.content:
            raise ValueError(f"section moved or changed: {section.id}")
        lines[section.start_line - 1 : section.end_line] = new_content.rstrip("\n").split("\n")
    return bom + newline.join(lines)
