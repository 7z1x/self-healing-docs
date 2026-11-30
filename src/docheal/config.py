"""Runtime settings and path matching."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import lru_cache

DEFAULT_MODEL = "gemini-3.5-flash"  # ganti lewat input `model` atau env DOCHEAL_MODEL
DEFAULT_EMBEDDING_MODEL = "gemini-embedding-2"

DEFAULT_DOC_GLOBS = ["*.md", "docs/**/*.md"]
# Changelogs describe history: "fixing" them would be wrong.
DEFAULT_DOC_EXCLUDE = [
    "**/CHANGELOG*.md", "**/HISTORY*.md", "**/RELEASE*.md", "**/node_modules/**",
]
DEFAULT_CODE_GLOBS = ["**/*.py"]
DEFAULT_CONFIG_GLOBS = [
    "**/.env.example", "**/config*.yml", "**/config*.yaml", "**/config*.json",
    "**/config*.toml", "**/settings*.yml", "**/settings*.yaml", "**/settings*.json",
    "**/settings*.toml",
]
DEFAULT_CODE_EXCLUDE = [
    "**/tests/**", "**/test/**", "**/test_*.py", "**/*_test.py", "**/conftest.py",
    "**/node_modules/**", "**/.venv/**", "**/venv/**", "**/build/**", "**/dist/**",
    ".github/**", ".docheal/**",
]


@dataclass
class Settings:
    doc_globs: list[str] = field(default_factory=lambda: list(DEFAULT_DOC_GLOBS))
    doc_exclude: list[str] = field(default_factory=lambda: list(DEFAULT_DOC_EXCLUDE))
    code_globs: list[str] = field(default_factory=lambda: list(DEFAULT_CODE_GLOBS))
    config_globs: list[str] = field(default_factory=lambda: list(DEFAULT_CONFIG_GLOBS))
    code_exclude: list[str] = field(default_factory=lambda: list(DEFAULT_CODE_EXCLUDE))
    confidence_threshold: float = 0.85
    similarity_threshold: float = 0.70
    embedding_top_k: int = 3
    max_sections: int = 25  # cost / rate-limit guard per run

    def is_doc(self, path: str) -> bool:
        return matches(path, self.doc_globs) and not matches(path, self.doc_exclude)

    def is_excluded_code(self, path: str) -> bool:
        return matches(path, self.code_exclude)

    def is_code(self, path: str) -> bool:
        wanted = matches(path, self.code_globs) or matches(path, self.config_globs)
        return wanted and not self.is_excluded_code(path)


def split_globs(value: str) -> list[str]:
    return [part.strip() for part in re.split(r"[,\n]", value or "") if part.strip()]


@lru_cache(maxsize=512)
def glob_to_regex(pattern: str) -> re.Pattern[str]:
    """`*` stays inside one directory, `**/` matches zero or more directories."""
    out, i = [], 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return re.compile("".join(out) + r"\Z")


def matches(path: str, patterns: list[str]) -> bool:
    return any(glob_to_regex(p).match(path) for p in patterns)
