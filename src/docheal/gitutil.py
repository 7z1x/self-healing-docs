"""Read-only git access. All file contents come from git objects, never the working tree."""

from __future__ import annotations

import subprocess
from pathlib import Path

MAX_FILE_BYTES = 1_000_000


class GitError(RuntimeError):
    pass


def git(repo: Path, *args: str, input_bytes: bytes | None = None) -> bytes:
    cmd = ["git", "-c", f"safe.directory={Path(repo).resolve()}", "-c", "core.quotepath=false", *args]
    proc = subprocess.run(cmd, cwd=repo, input=input_bytes, capture_output=True)
    if proc.returncode != 0:
        raise GitError(f"git {' '.join(args)} failed: {proc.stderr.decode(errors='replace').strip()}")
    return proc.stdout


def resolve(repo: Path, ref: str) -> str:
    if ref.startswith("-"):
        raise GitError(f"invalid ref: {ref}")
    return git(repo, "rev-parse", "--verify", f"{ref}^{{commit}}").decode().strip()


def merge_base(repo: Path, base: str, head: str) -> str:
    return git(repo, "merge-base", base, head).decode().strip()


def list_files(repo: Path, ref: str) -> list[str]:
    """Regular files only (symlinks and submodules are skipped)."""
    out = git(repo, "ls-tree", "-r", "-z", "--full-tree", ref)
    files = []
    for entry in out.split(b"\0"):
        if not entry:
            continue
        meta, path = entry.split(b"\t", 1)
        if meta.split()[0] in (b"100644", b"100755"):
            files.append(path.decode("utf-8", errors="surrogateescape"))
    return files


def read_files(repo: Path, ref: str, paths: list[str]) -> dict[str, str]:
    """Read many files in one `git cat-file --batch` call. Binary/huge files are skipped."""
    paths = [p for p in paths if "\n" not in p]
    if not paths:
        return {}
    request = "".join(f"{ref}:{p}\n" for p in paths).encode("utf-8", errors="surrogateescape")
    data = git(repo, "cat-file", "--batch", input_bytes=request)
    result, pos = {}, 0
    for path in paths:
        newline = data.index(b"\n", pos)
        header = data[pos:newline].split()
        pos = newline + 1
        if header[-1] == b"missing":
            continue
        size = int(header[-1])
        blob = data[pos : pos + size]
        pos += size + 1
        if size > MAX_FILE_BYTES or b"\0" in blob:
            continue
        try:
            result[path] = blob.decode("utf-8")
        except UnicodeDecodeError:
            continue
    return result


def changed_files(repo: Path, base: str, head: str) -> list[tuple[str, str | None, str | None]]:
    """Return (status, old_path, new_path) tuples with rename detection."""
    out = git(repo, "diff", "--no-ext-diff", "--no-textconv", "--name-status", "-z", "-M", base, head)
    parts = [p.decode("utf-8", errors="surrogateescape") for p in out.split(b"\0") if p]
    changes, i = [], 0
    while i < len(parts):
        status = parts[i][0]
        if status in "RC":
            old, new = parts[i + 1], parts[i + 2]
            changes.append(("A", None, new) if status == "C" else ("R", old, new))
            i += 3
            continue
        path = parts[i + 1]
        old = None if status == "A" else path
        new = None if status == "D" else path
        changes.append((status, old, new))
        i += 2
    return changes
