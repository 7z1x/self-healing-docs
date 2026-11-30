"""CLI: ``docheal check``, ``docheal index``."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from docheal import __version__
from docheal.config import DEFAULT_EMBEDDING_MODEL, DEFAULT_MODEL, Settings


def _api_key() -> str:
    key = os.environ.get("GEMINI_API_KEY", "")
    if not key:
        print("Error: set GEMINI_API_KEY.", file=sys.stderr)
        sys.exit(1)
    return key


def _store(args, api_key: str):
    if args.offline:
        return None
    from docheal.embeddings import GeminiEmbedder, VectorStore

    embedder = GeminiEmbedder(api_key, args.embedding_model)
    return VectorStore(embedder, Path(args.repo) / ".docheal" / "embeddings")


def cmd_check(args) -> None:
    """Compare base..head and report stale documentation."""
    from docheal.llm import GeminiLLM
    from docheal.pipeline import run_check

    api_key = _api_key()
    settings = Settings(confidence_threshold=args.threshold, max_sections=args.max_sections)
    llm = GeminiLLM(api_key, args.model)
    store = _store(args, api_key)
    report = run_check(Path(args.repo), args.base, args.head, settings, llm, store)

    if args.json:
        print(json.dumps(report.to_dict(), indent=2, ensure_ascii=False))
    else:
        for r in report.results:
            icon = {"accurate": "✅", "fixed": "🔧", "review": "⚠️", "error": "❌"}.get(r.status, "?")
            print(f"{icon} [{r.status}] {r.section_id}")
            if r.diagnosis:
                print(f"   {r.diagnosis[:200]}")
        if report.warnings:
            for w in report.warnings:
                print(f"⚠  {w}", file=sys.stderr)
        counts = {s: len(report.by_status(s)) for s in ("accurate", "fixed", "review", "error")}
        print(f"\nTotal: {sum(counts.values())} sections checked "
              f"({counts['fixed']} fixed, {counts['review']} review, {counts['error']} errors)")
    if report.new_files and args.apply:
        for path, content in report.new_files.items():
            full = Path(args.repo) / path
            full.write_text(content, encoding="utf-8")
            print(f"  Wrote {path}")
    sys.exit(1 if report.by_status("error") else 0)


def cmd_index(args) -> None:
    """Build the code-to-docs link graph and save it."""
    from docheal.pipeline import GRAPH_PATH, index_repository

    api_key = _api_key() if not args.offline else ""
    store = _store(args, api_key) if not args.offline else None
    settings = Settings()
    repo = Path(args.repo)
    graph = index_repository(repo, args.ref, settings, store)
    out = repo / GRAPH_PATH
    graph.save(out)
    print(f"Saved {len(graph.links)} links, {len(graph.chunks)} chunks, "
          f"{len(graph.sections)} sections → {out}")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="docheal", description="Self-healing technical documentation.")
    parser.add_argument("--version", action="version", version=f"docheal {__version__}")
    sub = parser.add_subparsers(dest="command")

    # --- check ---
    p_check = sub.add_parser("check", help="Compare base..head and report stale docs.")
    p_check.add_argument("base", help="Base ref (e.g. main)")
    p_check.add_argument("head", help="Head ref (e.g. HEAD or feature-branch)")
    p_check.add_argument("--repo", default=".", help="Path to git repo (default: .)")
    p_check.add_argument("--model", default=os.environ.get("DOCHEAL_MODEL", DEFAULT_MODEL))
    p_check.add_argument("--embedding-model", default=DEFAULT_EMBEDDING_MODEL)
    p_check.add_argument("--threshold", type=float, default=0.85)
    p_check.add_argument("--max-sections", type=int, default=25)
    p_check.add_argument("--offline", action="store_true", help="Skip embeddings (name matching only).")
    p_check.add_argument("--json", action="store_true", help="Output JSON report.")
    p_check.add_argument("--apply", action="store_true", help="Write fixed files to disk.")

    # --- index ---
    p_index = sub.add_parser("index", help="Build the code-to-docs link graph.")
    p_index.add_argument("--ref", default="HEAD", help="Git ref to index (default: HEAD)")
    p_index.add_argument("--repo", default=".", help="Path to git repo (default: .)")
    p_index.add_argument("--model", default=os.environ.get("DOCHEAL_MODEL", DEFAULT_MODEL))
    p_index.add_argument("--embedding-model", default=DEFAULT_EMBEDDING_MODEL)
    p_index.add_argument("--offline", action="store_true", help="Skip embeddings.")

    args = parser.parse_args(argv)
    if not args.command:
        parser.print_help()
        sys.exit(1)

    {"check": cmd_check, "index": cmd_index}[args.command](args)


if __name__ == "__main__":
    main()
