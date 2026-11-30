"""Phase 4 tests: action entry point, GitHub client, report formatting, CLI."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from docheal import cli, github_client, report
from docheal.models import Report, SectionResult
from tests.fakes import ScriptedLLM, approved, stale
from tests.helpers import commit, make_repo

# --------------------------------------------------------------------------- helpers


def _result(status="accurate", **kw) -> SectionResult:
    defaults = dict(
        section_id="README.md#app/connect", path="README.md", title="App > Connect",
        anchor="connect", start_line=1, end_line=3, status=status, diagnosis="d", confidence=0.9,
    )
    defaults.update(kw)
    return SectionResult(**defaults)


def _report(**kw) -> Report:
    return Report(base="b", head="h", **kw)


# --------------------------------------------------------------------------- report.py


def test_summary_line_counts_each_status():
    r = _report(results=[_result("accurate"), _result("fixed"), _result("review"), _result("error")])
    s = report.summary_line(r)
    assert "1 verified accurate" in s
    assert "1 auto-fixed" in s
    assert "1 flagged for review" in s
    assert "1 errors" in s


def test_summary_line_empty_when_nothing_happened():
    assert "No documentation" in report.summary_line(_report())


def test_pr_comment_contains_section_links_and_icons():
    r = _report(results=[_result("fixed"), _result("review", reasons=["complex change"])])
    body = report.pr_comment(r, "https://github.com/o/r", "https://github.com/o/r/pull/9")
    assert "🔧" in body and "⚠️" in body
    assert "pull/9" in body  # fix PR link
    assert "README.md" in body
    assert "complex change" in body


def test_pr_comment_truncates_long_output():
    # Each section line is ~100 chars; 800 of them exceeds the 60k comment cap.
    r = _report(results=[_result("review", diagnosis="y" * 80) for _ in range(800)])
    body = report.pr_comment(r, "https://github.com/o/r")
    assert len(body) <= 60_000
    assert "truncated" in body


def test_fix_pr_body_mentions_source_pr():
    r = _report(results=[_result("fixed", diagnosis="timeout renamed")])
    body = report.fix_pr_body(r, 42)
    assert "#42" in body
    assert "timeout renamed" in body


# --------------------------------------------------------------------------- github_client.py


def _mock_pr(number=7, fork=False):
    head_repo = SimpleNamespace(full_name="other/fork" if fork else "o/r")
    return SimpleNamespace(
        number=number, head=SimpleNamespace(ref="feat", sha="abc", repo=head_repo),
        base=SimpleNamespace(ref="main", repo=SimpleNamespace(full_name="o/r")),
        html_url="https://github.com/o/r/pull/7",
    )


def test_is_fork_pr_detects_external_repo():
    assert github_client.is_fork_pr(_mock_pr(fork=True)) is True
    assert github_client.is_fork_pr(_mock_pr(fork=False)) is False


def test_create_fix_pr_creates_branch_commits_and_pull():
    repo = MagicMock()
    source_pr = _mock_pr()
    # Existing branch -> reset; existing files -> update.
    repo.get_git_ref.return_value = MagicMock()
    existing_file = SimpleNamespace(sha="file-sha")
    repo.get_contents.return_value = existing_file

    created_pr = SimpleNamespace(number=11, html_url="https://github.com/o/r/pull/11", title="t")
    repo.create_pull.return_value = created_pr

    info = github_client.create_fix_pr(
        repo, source_pr, {"README.md": "# fixed"}, title="t", body="b"
    )
    assert info.number == 11
    assert repo.create_git_ref.called or repo.get_git_ref.return_value.edit.called
    repo.update_file.assert_called_once()
    repo.create_pull.assert_called_once()


def test_create_fix_pr_creates_new_file_when_missing():
    repo = MagicMock()
    source_pr = _mock_pr()
    repo.get_git_ref.side_effect = Exception("no such ref")
    repo.get_contents.side_effect = Exception("not found")
    repo.create_git_ref.return_value = MagicMock()
    repo.create_pull.return_value = SimpleNamespace(number=12, html_url="u", title="t")

    github_client.create_fix_pr(repo, source_pr, {"NEW.md": "x"}, title="t", body="b")
    repo.create_git_ref.assert_called_once()
    repo.create_file.assert_called_once()


def test_connect_requires_token():
    with pytest.raises(github_client.GitHubError):
        github_client.connect(token="")


# --------------------------------------------------------------------------- action.py (env parsing)


def test_settings_from_env_reads_threshold_and_globs(monkeypatch):
    from docheal import action

    monkeypatch.setenv("INPUT_THRESHOLD", "0.9")
    monkeypatch.setenv("INPUT_DOC_GLOBS", "docs/*.md, wiki/*.md")
    monkeypatch.setenv("INPUT_MAX_SECTIONS", "5")
    s = action._settings_from_env()
    assert s.confidence_threshold == 0.9
    assert s.doc_globs == ["docs/*.md", "wiki/*.md"]
    assert s.max_sections == 5


def test_action_exits_without_api_key(monkeypatch, tmp_path):
    from docheal import action

    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv("INPUT_API_KEY", "")
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(tmp_path / "event.json"))
    (tmp_path / "event.json").write_text("{}")
    with pytest.raises(SystemExit):
        action.main()


def test_action_exits_without_event_payload(monkeypatch, tmp_path):
    from docheal import action

    monkeypatch.setenv("INPUT_API_KEY", "fake")
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(tmp_path / "missing.json"))
    with pytest.raises(SystemExit):
        action.main()


# --------------------------------------------------------------------------- CLI


def test_cli_version(capsys):
    with pytest.raises(SystemExit):
        cli.main(["--version"])
    out = capsys.readouterr().out + capsys.readouterr().err
    assert "docheal" in out


def test_cli_check_offline_runs_pipeline_and_reports(tmp_path, monkeypatch):
    """A real repo + a fake LLM through the CLI, offline (no embeddings)."""
    code = "def connect(host, timeout=5):\n    return host, timeout\n"
    readme = "# App\n\n## Connect\n\n`connect(host, timeout=5)` opens a connection.\n"
    base_sha = make_repo(tmp_path, {"app.py": code, "README.md": readme})
    commit(tmp_path, {"app.py": code.replace("timeout=5", "timeout=30")})

    answers = {"verify": stale(), "repair": {
        "edits": [{"old_text": "timeout=5", "new_text": "timeout=30"}], "notes": ""
    }, "validate": approved()}
    fake = ScriptedLLM(**answers)

    monkeypatch.setenv("GEMINI_API_KEY", "fake")
    # cmd_check imports GeminiLLM from docheal.llm at call time, so patch there.
    with patch("docheal.llm.GeminiLLM", return_value=fake):
        with pytest.raises(SystemExit) as exc:
            cli.main(["check", base_sha, "HEAD", "--repo", str(tmp_path),
                      "--offline", "--threshold", "0.85"])
    assert exc.value.code == 0  # no errors -> exit 0


def test_cli_index_offline_builds_graph(tmp_path, monkeypatch):
    code = "def connect(host, timeout=5):\n    return host, timeout\n"
    readme = "# App\n\n## Connect\n\n`connect(host, timeout=5)` opens a connection.\n"
    make_repo(tmp_path, {"app.py": code, "README.md": readme})

    monkeypatch.setenv("GEMINI_API_KEY", "fake")
    cli.main(["index", "--ref", "HEAD", "--repo", str(tmp_path), "--offline"])
    graph = (tmp_path / ".docheal" / "graph.json").read_text()
    data = json.loads(graph)
    assert data["version"] == 1
    assert any(c["path"] == "app.py" for c in data["chunks"].values())
    assert any(s["path"] == "README.md" for s in data["sections"].values())


def test_cli_requires_api_key(tmp_path, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    with pytest.raises(SystemExit):
        cli.main(["check", "main", "HEAD", "--repo", str(tmp_path), "--offline"])
