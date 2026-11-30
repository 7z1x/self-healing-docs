"""GitHub API wrapper: create branches, commits, PRs and comments."""

from __future__ import annotations

import os
from dataclasses import dataclass

from github import Auth, Github
from github.PullRequest import PullRequest as GhPullRequest
from github.Repository import Repository as GhRepository


class GitHubError(RuntimeError):
    pass


@dataclass
class PRInfo:
    number: int
    url: str
    title: str


def _client(token: str | None = None) -> Github:
    token = token or os.environ.get("GITHUB_TOKEN", "")
    if not token:
        raise GitHubError("GITHUB_TOKEN is not set")
    return Github(auth=Auth.Token(token), per_page=100)


def _repo(gh: Github, name: str | None = None) -> GhRepository:
    name = name or os.environ.get("GITHUB_REPOSITORY", "")
    if not name:
        raise GitHubError("GITHUB_REPOSITORY is not set")
    return gh.get_repo(name)


def is_fork_pr(pr: GhPullRequest) -> bool:
    """A fork PR cannot receive commits from the Action."""
    if pr.head.repo is None:
        return True
    return pr.head.repo.full_name != pr.base.repo.full_name


def create_fix_pr(
    repo: GhRepository,
    source_pr: GhPullRequest,
    files: dict[str, str],
    title: str,
    body: str,
) -> PRInfo:
    """Create a branch with corrected files and open a PR targeting the source PR's branch."""
    target_branch = source_pr.head.ref
    fix_branch = f"docheal/{target_branch}"

    base_sha = source_pr.head.sha

    # Create or reset the fix branch.
    try:
        ref = repo.get_git_ref(f"heads/{fix_branch}")
        ref.edit(sha=base_sha, force=True)
    except Exception:  # noqa: BLE001
        repo.create_git_ref(f"refs/heads/{fix_branch}", base_sha)

    # Commit each changed file.
    for path, content in files.items():
        try:
            existing = repo.get_contents(path, ref=fix_branch)
            sha = existing.sha if not isinstance(existing, list) else existing[0].sha
            repo.update_file(path, f"docs: fix {path}", content, sha, branch=fix_branch)
        except Exception:  # noqa: BLE001
            repo.create_file(path, f"docs: fix {path}", content, branch=fix_branch)

    pr = repo.create_pull(
        title=title,
        body=body,
        head=fix_branch,
        base=target_branch,
    )
    return PRInfo(number=pr.number, url=pr.html_url, title=title)


def comment_on_pr(repo: GhRepository, pr_number: int, body: str) -> None:
    pr = repo.get_pull(pr_number)
    pr.create_issue_comment(body)


def get_pr(repo: GhRepository, number: int) -> GhPullRequest:
    return repo.get_pull(number)


def connect(token: str | None = None, repo_name: str | None = None) -> tuple[Github, GhRepository]:
    gh = _client(token)
    return gh, _repo(gh, repo_name)
