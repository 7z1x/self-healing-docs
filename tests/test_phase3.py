import pytest

from docheal.config import Settings
from docheal.llm import LLMError
from docheal.pipeline import run_check
from docheal.repair import EditError, add_todo_marker, apply_edits, guard
from tests.fakes import ScriptedLLM, accurate, approved, edit, stale
from tests.helpers import commit, make_repo

README = """# App

## Connect

Use `connect(host, timeout=5)` to open a connection.

The default timeout is `5` seconds. Hosts must be reachable.

```python
connect("db", timeout=5)
```

## Other

Hi.
"""
CODE = "def connect(host, timeout=5):\n    return host, timeout\n"
FIX = [
    {"old_text": "`connect(host, timeout=5)`", "new_text": "`connect(host, timeout=30)`"},
    {"old_text": "is `5` seconds", "new_text": "is `30` seconds"},
    {"old_text": 'connect("db", timeout=5)', "new_text": 'connect("db", timeout=30)'},
]


NEW_CODE = CODE.replace("timeout=5", "timeout=30")


def run(tmp_path, llm, new_code=NEW_CODE, readme=README, **settings):
    base = make_repo(tmp_path, {"app.py": CODE, "README.md": readme})
    commit(tmp_path, {"app.py": new_code})
    return run_check(tmp_path, base, "HEAD", Settings(**settings), llm, None)


def good_llm(**overrides):
    answers = {"verify": stale(), "repair": {"edits": FIX, "notes": ""}, "validate": approved()}
    return ScriptedLLM(**{**answers, **overrides})


def test_simple_change_is_auto_fixed_and_rest_untouched(tmp_path):
    llm = good_llm()
    report = run(tmp_path, llm)
    assert llm.tasks == ["verify", "repair", "validate"]
    assert report.results[0].status == "fixed" and report.results[0].confidence == 0.95
    assert report.new_files == {"README.md": README.replace("=5", "=30").replace("`5`", "`30`")}


@pytest.mark.parametrize("overrides, reason", [
    ({"verify": stale(complexity="complex")}, "complex change"),
    ({"validate": approved(confidence=0.6)}, "below 0.85"),
    ({"verify": stale(confidence=0.5)}, "below 0.85"),
    ({"validate": approved(accurate=False, issues=["still says 5"])}, "not fully accurate"),
    ({"validate": approved(preserved_correct_content=False)}, "correct content was altered"),
    ({"repair": edit("not in the doc", "x")}, "could not be applied"),
    ({"repair": edit("Hosts must be reachable.", "See https://evil.example/x.")}, "new URL"),
])
def test_anything_doubtful_goes_to_review(tmp_path, overrides, reason):
    report = run(tmp_path, good_llm(**overrides))
    result = report.results[0]
    assert result.status == "review" and report.new_files == {}
    assert reason in " ".join(result.reasons)


def test_removed_function_is_always_review_with_todo(tmp_path):
    report = run(tmp_path, good_llm(), new_code="X = 1\n")
    result = report.results[0]
    assert result.status == "review" and "> **TODO (docheal):**" in result.new_content
    assert result.new_content.startswith("## Connect\n")


@pytest.mark.parametrize("task", ["verify", "repair", "validate"])
def test_llm_failure_never_counts_as_accurate(tmp_path, task):
    report = run(tmp_path, good_llm(**{task: LLMError("quota exhausted")}))
    assert report.results[0].status == "error" and report.new_files == {}


def test_unsure_accurate_verdict_is_flagged(tmp_path):
    report = run(tmp_path, ScriptedLLM(verify=accurate(confidence=0.3)))
    assert report.results[0].status == "review"


def test_truncated_input_is_never_edited(tmp_path):
    llm = good_llm()
    report = run(tmp_path, llm, readme=README + "x" * 25_000 + "\n")
    long = [r for r in report.results if "truncated" in " ".join(r.reasons)]
    # The long text belongs to "## Other", which does not mention connect.
    assert not long and llm.tasks.count("repair") == 1
    llm = good_llm()
    report = run(tmp_path / "b", llm, readme=README.replace("Hosts", "y" * 25_000 + " Hosts"))
    assert report.results[0].status == "review" and llm.tasks == ["verify"]


def test_two_sections_in_one_file_are_fixed_together(tmp_path):
    readme = README + "\n## More\n\n`connect(host, timeout=5)` again.\n"
    llm = good_llm(
        verify=[stale(), stale()],
        repair=[{"edits": FIX, "notes": ""}, edit("timeout=5", "timeout=30")],
        validate=[approved(), approved()],
    )
    # Sections are processed best-match first; both name matches score equally, so order by id.
    report = run(tmp_path, llm, readme=readme)
    assert [r.status for r in report.results] == ["fixed", "fixed"]
    assert "timeout=5" not in report.new_files["README.md"]


def test_apply_edits_rules():
    assert apply_edits("a b c", [{"old_text": "b", "new_text": "B"}]) == "a B c"
    for edits in (
        [], [{"old_text": "", "new_text": "x"}], [{"old_text": "z", "new_text": "x"}],
        [{"old_text": "a", "new_text": "a"}],
        [{"old_text": "a b", "new_text": "x"}, {"old_text": "b c", "new_text": "y"}],
    ):
        with pytest.raises(EditError):
            apply_edits("a b c", edits)
    with pytest.raises(EditError, match="ambiguous"):
        apply_edits("aaa", [{"old_text": "aa", "new_text": "x"}])


@pytest.mark.parametrize("new, reason", [
    ("## B\n\ntext [a](http://ok.example)", "headings"),
    ("## A\n\ntext [a](http://ok.example)\n```\n", "code fences"),
    ("## A\n\ntext [a](http://evil.example)", "new URL"),
    ("## A\n\ntext [a](http://ok.example) [b](//evil.example)", "new URL"),
    ("## A\n\ntext [a](../secrets)", "link target"),
    ("## A\n\ntext [a](http://ok.example) <img src=x>", "HTML"),
    ("## A\n\ntext [a](http://ok.example) <!-- hidden", "HTML"),
])
def test_guard(new, reason):
    assert reason in " ".join(guard("## A\n\ntext [a](http://ok.example)", new))


def test_guard_accepts_small_edit_and_todo_marker_placement():
    assert guard("## A\n\n`f(<id>, 5)` see <br>", "## A\n\n`f(<id>, 9)` see <br>") == []
    assert add_todo_marker("## A\n\ntext", "why").split("\n")[:3] == [
        "## A", "", "> **TODO (docheal):** review before merging. why",
    ]
