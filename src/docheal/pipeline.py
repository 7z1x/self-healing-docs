"""End-to-end check: diff -> changes -> suspects -> verify -> repair -> validate."""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path

from docheal import gitutil, prompts, repair
from docheal.changes import detect_changes
from docheal.code_parser import ParseError, parse_file
from docheal.config import Settings, matches
from docheal.doc_parser import parse_markdown, replace_sections
from docheal.embeddings import VectorStore
from docheal.graph import Graph, build_graph, manual_links
from docheal.llm import LLM, LLMError
from docheal.models import Change, CodeChunk, DocSection, Report, SectionResult

GRAPH_PATH = ".docheal/graph.json"


def load_chunks(repo: Path, ref: str, paths: list[str]) -> tuple[list[CodeChunk], list[str]]:
    chunks, errors = [], []
    for path, text in gitutil.read_files(repo, ref, paths).items():
        try:
            chunks += parse_file(path, text)
        except ParseError as exc:
            errors.append(str(exc))
    return chunks, errors


def load_docs(repo: Path, ref: str, settings: Settings) -> tuple[list[DocSection], dict[str, str]]:
    paths = [p for p in gitutil.list_files(repo, ref) if settings.is_doc(p)]
    texts = gitutil.read_files(repo, ref, paths)
    return [s for path, text in texts.items() for s in parse_markdown(path, text)], texts


def index_repository(repo: Path, ref: str, settings: Settings, store: VectorStore | None) -> Graph:
    ref = gitutil.resolve(repo, ref)
    files = gitutil.list_files(repo, ref)
    chunks, errors = load_chunks(repo, ref, [p for p in files if settings.is_code(p)])
    for error in errors:
        print(f"warning: could not parse {error}")
    sections, _ = load_docs(repo, ref, settings)
    stored = gitutil.read_files(repo, ref, [GRAPH_PATH]).get(GRAPH_PATH)
    return build_graph(chunks, sections, settings, store, manual_links(stored))


def _test_note(path: str, settings: Settings) -> str:
    if matches(path, ["**/tests/**", "**/test/**", "**/test_*.py", "**/*_test.py", "**/conftest.py"]):
        return f"{path}: test file"
    return f"{path}: excluded path"


def find_suspects(
    changes: list[Change], graph: Graph, report: Report
) -> list[tuple[DocSection, list[Change], float]]:
    """Doc sections linked to changed chunks, strongest evidence first."""
    suspects: dict[str, list[Change]] = defaultdict(list)
    scores: dict[str, float] = defaultdict(float)
    for change in changes:
        links = [x for cid in change.ids for x in graph.links_for(cid)]
        if change.chunk.is_private:
            links = [x for x in links if x.method in ("name", "manual")]
        if change.type == "added":
            # New members matter to sections documenting the parent class.
            parent, _, _ = change.chunk.id.rpartition(".")
            if "::" in parent:
                links += graph.links_for(parent)
        if not links:
            if change.type == "added" and not change.chunk.is_private:
                report.undocumented.append(change.chunk.id)
            else:
                report.skipped_changes.append(f"{change.chunk.id}: no documentation references it")
            continue
        for link in links:
            # A name match outranks an embedding match of equal score.
            rank = link.score + (1.0 if link.method in ("name", "manual") else 0.0)
            scores[link.section_id] = max(scores[link.section_id], rank)
            if change not in suspects[link.section_id]:
                suspects[link.section_id].append(change)
    ordered = sorted(suspects, key=lambda s: (-scores[s], s))
    return [(graph.sections[s], suspects[s], scores[s]) for s in ordered]


def _clamp(value: float) -> float:
    return max(0.0, min(1.0, float(value)))


def check_section(section: DocSection, changes: list[Change], llm: LLM, settings: Settings) -> SectionResult:
    result = SectionResult(
        section_id=section.id, path=section.path, title=section.title, anchor=section.anchor,
        start_line=section.start_line, end_line=section.end_line, status="error",
        changes=[c.describe() for c in changes], old_content=section.content,
    )
    try:
        # Pass 1: is it really stale?
        p = prompts.verify_prompt(section, changes)
        verdict = llm.complete_json("verify", p.system, p.text(), prompts.VERIFY_SCHEMA)
        result.diagnosis = verdict["diagnosis"]
        result.confidence = _clamp(verdict["confidence"])
        truncated = p.truncated
        if not verdict["is_stale"]:
            if truncated or result.confidence < 0.6:
                result.status = "review"
                result.reasons.append("model was unsure that this section is still accurate")
            else:
                result.status = "accurate"
            return result

        result.status = "review"
        complex_change = verdict["complexity"] == "complex" or any(
            c.type in ("added", "removed") for c in changes
        )
        if complex_change:
            result.reasons.append("complex change (new, removed or redesigned behaviour)")
        if truncated:
            result.reasons.append("input was too large and had to be truncated")
            return result  # edits based on partial input are not trustworthy

        # Pass 2: targeted rewrite.
        p = prompts.repair_prompt(section, changes, result.diagnosis)
        proposal = llm.complete_json("repair", p.system, p.text(), prompts.REPAIR_SCHEMA)
        try:
            corrected = repair.apply_edits(section.content, proposal["edits"])
        except repair.EditError as exc:
            result.reasons.append(f"proposed edits could not be applied: {exc}")
            return result
        result.new_content = corrected
        result.reasons += repair.guard(section.content, corrected)

        # Pass 3: independent quality gate.
        p = prompts.validate_prompt(section, changes, corrected)
        check = llm.complete_json("validate", p.system, p.text(), prompts.VALIDATE_SCHEMA)
        result.confidence = min(result.confidence, _clamp(check["confidence"]))
        for key, label in (
            ("accurate", "validator: correction is not fully accurate"),
            ("preserved_correct_content", "validator: correct content was altered"),
            ("style_consistent", "validator: style differs from the original"),
        ):
            if not check[key]:
                result.reasons.append(label)
        if result.reasons:
            result.reasons += [f"validator: {issue}" for issue in check["issues"][:3]]
        if result.confidence < settings.confidence_threshold:
            result.reasons.append(
                f"confidence {result.confidence:.2f} is below {settings.confidence_threshold:.2f}"
            )
        if not result.reasons:
            result.status = "fixed"
        else:
            result.new_content = repair.add_todo_marker(corrected, result.diagnosis)
    except LLMError as exc:
        # Never report a section as accurate when we could not check it.
        result.status = "error"
        result.reasons.append(str(exc))
    return result


def run_check(
    repo: Path, base: str, head: str, settings: Settings, llm: LLM, store: VectorStore | None
) -> Report:
    head = gitutil.resolve(repo, head)
    base = gitutil.merge_base(repo, gitutil.resolve(repo, base), head)
    report = Report(base=base, head=head)

    old_paths, new_paths = [], []
    for _, old, new in gitutil.changed_files(repo, base, head):
        for path, bucket in ((old, old_paths), (new, new_paths)):
            if path is None:
                continue
            if settings.is_code(path):
                bucket.append(path)
            elif settings.is_excluded_code(path) and path.endswith(".py"):
                note = _test_note(path, settings)
                if note not in report.skipped_changes:
                    report.skipped_changes.append(note)
    if not old_paths and not new_paths:
        return report

    old_chunks, old_errors = load_chunks(repo, base, old_paths)
    new_chunks, new_errors = load_chunks(repo, head, new_paths)
    # A file that fails to parse must not look like "everything was removed".
    broken = {e.split(": ", 1)[0] for e in old_errors + new_errors}
    report.warnings += [f"could not parse, NOT checked: {e}" for e in old_errors + new_errors]
    old_chunks = [c for c in old_chunks if c.path not in broken]
    new_chunks = [c for c in new_chunks if c.path not in broken]

    changes, skipped = detect_changes(old_chunks, new_chunks)
    report.changes, report.skipped_changes = changes, report.skipped_changes + skipped
    if not changes:
        return report

    # Graph over base + head code (so removed symbols keep their links) and head docs.
    base_files = [p for p in gitutil.list_files(repo, base) if settings.is_code(p)]
    all_chunks = {c.id: c for c in load_chunks(repo, base, base_files)[0]}
    all_chunks.update({c.id: c for c in new_chunks})
    sections, doc_texts = load_docs(repo, head, settings)
    stored = gitutil.read_files(repo, head, [GRAPH_PATH]).get(GRAPH_PATH)
    try:
        graph = build_graph(list(all_chunks.values()), sections, settings, store, manual_links(stored))
    except Exception as exc:
        if store is None:
            raise
        report.warnings.append(f"embedding links unavailable, used name matching only: {str(exc)[:200]}")
        graph = build_graph(list(all_chunks.values()), sections, settings, None, manual_links(stored))

    suspects = find_suspects(changes, graph, report)
    report.unchecked = [s.id for s, _, _ in suspects[settings.max_sections :]]
    fixes: dict[str, list[tuple[DocSection, str]]] = defaultdict(list)
    for section, related, _ in suspects[: settings.max_sections]:
        result = check_section(section, related, llm, settings)
        report.results.append(result)
        if result.status == "fixed":
            fixes[section.path].append((section, result.new_content))
    for path, replacements in fixes.items():
        report.new_files[path] = replace_sections(doc_texts[path], replacements)
    return report
