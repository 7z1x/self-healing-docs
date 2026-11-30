import json

import pytest

from docheal.code_parser import ParseError, parse_file
from docheal.config import Settings, matches
from docheal.doc_parser import parse_markdown, replace_sections
from docheal.embeddings import LocalEmbedder, VectorStore
from docheal.graph import build_graph, manual_links
from docheal.models import Link

CODE = '''
import os
import click

DEFAULT_TIMEOUT = 30


class AppConfig:
    """Settings."""
    retry_limit: int = 3


class Client:
    def fetch_user(self, user_id: str) -> dict:
        """Get a user."""
        return {"id": user_id, "token": os.getenv("API_TOKEN")}

    @property
    def name(self):
        return self._name

    @name.setter
    def name(self, value):
        self._name = value


@app.get("/users/{user_id}")
def read_user(user_id: str):
    return user_id


@click.command("sync-data")
@click.option("--dry-run", is_flag=True)
def sync(dry_run):
    pass
'''

DOC = """Intro text.

# Guide

## Client

Call `fetch_user(user_id)`.

```bash
# not a heading
tool sync-data --dry-run
```

## HTTP API

GET /users/{user_id} returns a user.

## Client

Duplicate heading.
"""


def chunks_by_name():
    return {c.qualname: c for c in parse_file("app/main.py", CODE)}


def test_python_chunks_and_kinds():
    chunks = chunks_by_name()
    assert chunks["Client.fetch_user"].kind == "method"
    assert chunks["read_user"].kind == "endpoint"
    assert chunks["sync"].kind == "cli_command"
    assert chunks["AppConfig"].kind == "config"
    assert chunks["DEFAULT_TIMEOUT"].kind == "constant"
    assert chunks["Client.fetch_user"].id == "app/main.py::Client.fetch_user"
    assert "API_TOKEN" in chunks["Client.fetch_user"].names
    assert "GET /users/{user_id}" in chunks["read_user"].names
    assert {"sync-data", "--dry-run"} <= set(chunks["sync"].names)
    assert "retry_limit" in chunks["AppConfig"].names
    assert "setter" in chunks["Client.name"].source  # property + setter share one id


def test_fingerprint_ignores_comments_docstrings_and_local_names():
    old = 'def f(a):\n    """x"""\n    total = a + 1\n    return total\n'
    new = 'def f(a):\n    """changed"""\n    # note\n    result = a + 1\n\n    return result\n'
    changed = "def f(a):\n    total = a + 2\n    return total\n"
    fp = [parse_file("m.py", s)[0].fingerprint for s in (old, new, changed)]
    assert fp[0] == fp[1] != fp[2]


def test_config_files():
    env = {c.qualname for c in parse_file(".env.example", "A_KEY=1\nexport B_KEY=2\n")}
    assert env == {"A_KEY", "B_KEY"}
    nested = parse_file("config.yaml", "server:\n  port: 80\n  host: x\n")
    assert {c.qualname for c in nested} == {"server.port", "server.host"}
    assert nested[0].start_line == 2
    with pytest.raises(ParseError):
        parse_file("config.json", "{bad")
    with pytest.raises(ParseError):
        parse_file("bad.py", "def (:\n")


def test_markdown_sections():
    sections = parse_markdown("README.md", DOC)
    assert [s.title for s in sections] == [
        "(introduction)", "Guide", "Guide > Client", "Guide > HTTP API", "Guide > Client",
    ]
    assert sections[2].anchor == "client" and sections[4].anchor == "client-1"
    assert len({s.id for s in sections}) == 5
    assert "fetch_user" in sections[2].references and "--dry-run" in sections[2].references


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_replace_sections_preserves_everything_else(newline):
    text = "﻿" + DOC.replace("\n", newline)
    section = parse_markdown("README.md", text)[2]
    out = replace_sections(text, [(section, section.content.replace("user_id)", "uid)"))])
    assert out == text.replace("fetch_user(user_id)", "fetch_user(uid)")


def test_graph_links_and_storage(tmp_path):
    chunks = parse_file("app/main.py", CODE)
    sections = parse_markdown("README.md", DOC)
    graph = build_graph(chunks, sections, Settings(), None)
    pairs = {(x.chunk_id.split("::")[1], x.section_id) for x in graph.links}
    assert ("Client.fetch_user", "README.md#guide/client") in pairs
    assert ("read_user", "README.md#guide/http-api") in pairs
    assert ("sync", "README.md#guide/client") in pairs

    path = tmp_path / "graph.json"
    graph.links.append(Link("README.md#guide", "app/main.py::sync", 1.0, "manual"))
    graph.save(path)
    assert json.loads(path.read_text())["version"] == 1
    assert [x.chunk_id for x in manual_links(path.read_text())] == ["app/main.py::sync"]
    assert manual_links("not json") == []


def test_vector_store_persists_and_caches(tmp_path):
    class Counting(LocalEmbedder):
        calls = 0

        def embed(self, texts, role):
            Counting.calls += len(texts)
            return super().embed(texts, role)

    docs = {"a": "fetch user token", "b": "database migration schema"}
    for _ in range(2):  # second store reads the on-disk cache
        store = VectorStore(Counting(), tmp_path / "chroma")
        hits = store.nearest(docs, {"q": "fetch the user"}, 2)
    assert hits["q"][0][0] == "a"
    assert Counting.calls == 3


def test_globs():
    assert matches("README.md", ["*.md"]) and not matches("a/b.md", ["*.md"])
    assert matches("docs/a/b.md", ["docs/**/*.md"]) and matches("docs/b.md", ["docs/**/*.md"])
    assert matches("tests/x.py", ["**/tests/**"]) and Settings().is_code("src/a.py")
    assert not Settings().is_code("tests/test_a.py")


def test_widely_shared_names_need_a_file_mention():
    chunks = [c for i in range(5) for c in parse_file(f"ex{i}.py", "def main():\n    pass\n")]
    plain = parse_markdown("a.md", "# A\n\nRun `main`.\n")
    pointed = parse_markdown("b.md", "# B\n\nSee ex3.py: `main`.\n")
    graph = build_graph(chunks, plain + pointed, Settings(), None)
    assert [(x.section_id, x.chunk_id) for x in graph.links] == [("b.md#b", "ex3.py::main")]


def test_generic_method_names_need_their_class():
    chunks = parse_file("s.py", "class Server:\n    def run(self):\n        pass\n")
    sections = parse_markdown("a.md", "# A\n\nUse `run`.\n\n# B\n\nCall `Server().run()`.\n")
    graph = build_graph(chunks, sections, Settings(), None)
    assert {x.section_id for x in graph.links if x.chunk_id == "s.py::Server.run"} == {"a.md#b"}
