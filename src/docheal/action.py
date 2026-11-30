"""GitHub Action entry point: read inputs, run pipeline, post results."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from docheal import github_client, report
from docheal.config import DEFAULT_MODEL, Settings, split_globs
from docheal.embeddings import GeminiEmbedder, VectorStore
from docheal.llm import GeminiLLM
from docheal.pipeline import run_check


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _output(key: str, value: str) -> None:
    """Write to $GITHUB_OUTPUT (multi-line safe)."""
    path = _env("GITHUB_OUTPUT")
    if not path:
        return
    delim = "EOF_DOCHEAL"
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(f"{key}<<{delim}\n{value}\n{delim}\n")


def _settings_from_env() -> Settings:
    kwargs: dict = {}
    if v := _env("INPUT_THRESHOLD"):
        kwargs["confidence_threshold"] = float(v)
    if v := _env("INPUT_DOC_GLOBS"):
        kwargs["doc_globs"] = split_globs(v)
    if v := _env("INPUT_CODE_GLOBS"):
        kwargs["code_globs"] = split_globs(v)
    if v := _env("INPUT_MAX_SECTIONS"):
        kwargs["max_sections"] = int(v)
    return Settings(**kwargs)


def main() -> None:
    api_key = _env("INPUT_API_KEY") or _env("GEMINI_API_KEY")
    if not api_key:
        print("::error::api_key input or GEMINI_API_KEY env var is required.")
        sys.exit(1)

    model = _env("INPUT_MODEL") or _env("DOCHEAL_MODEL") or DEFAULT_MODEL
    auto_fix = _env("INPUT_AUTO_FIX", "true").lower() in ("true", "1", "yes")
    repo_path = Path(_env("GITHUB_WORKSPACE", "."))
    token = _env("INPUT_GITHUB_TOKEN") or _env("GITHUB_TOKEN")

    event_path = _env("GITHUB_EVENT_PATH")
    if not event_path or not Path(event_path).exists():
        print("::error::Not running inside a GitHub Actions PR event.")
        sys.exit(1)

    with open(event_path, encoding="utf-8") as fh:
        event = json.load(fh)

    pr_data = event.get("pull_request", {})
    pr_number = pr_data.get("number")
    base_ref = pr_data.get("base", {}).get("sha", "")
    head_ref = pr_data.get("head", {}).get("sha", "")

    if not pr_number or not base_ref or not head_ref:
        print("::error::Could not read PR info from event payload.")
        sys.exit(1)

    settings = _settings_from_env()
    llm = GeminiLLM(api_key, model)

    embedder = GeminiEmbedder(api_key, "gemini-embedding-2")
    store = VectorStore(embedder, repo_path / ".docheal" / "embeddings")

    print(f"Checking docs: base={base_ref[:10]} head={head_ref[:10]} model={model}")
    result = run_check(repo_path, base_ref, head_ref, settings, llm, store)

    stale_ids = [r.section_id for r in result.results if r.status != "accurate"]
    _output("stale_sections", json.dumps(stale_ids))
    _output("summary", report.summary_line(result))

    if not token:
        print("No GITHUB_TOKEN; skipping PR operations.")
        print(report.summary_line(result))
        return

    gh, gh_repo = github_client.connect(token)
    source_pr = github_client.get_pr(gh_repo, pr_number)
    repo_url = f"https://github.com/{gh_repo.full_name}"
    fix_pr_url: str | None = None

    if result.new_files and auto_fix and not github_client.is_fork_pr(source_pr):
        try:
            fix = github_client.create_fix_pr(
                gh_repo, source_pr, result.new_files,
                title=f"docs: fix stale documentation (#{pr_number})",
                body=report.fix_pr_body(result, pr_number),
            )
            fix_pr_url = fix.url
            print(f"Created fix PR: {fix.url}")
        except Exception as exc:
            result.warnings.append(f"Could not create fix PR: {str(exc)[:200]}")
            print(f"::warning::Could not create fix PR: {exc}")

    comment = report.pr_comment(result, repo_url, fix_pr_url)
    try:
        github_client.comment_on_pr(gh_repo, pr_number, comment)
        print("Posted summary comment on PR.")
    except Exception as exc:
        print(f"::warning::Could not comment on PR: {exc}")

    print(report.summary_line(result))
    if result.by_status("error"):
        sys.exit(1)


if __name__ == "__main__":
    main()
