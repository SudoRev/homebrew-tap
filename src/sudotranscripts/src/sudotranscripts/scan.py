"""Discover session files under ~/.claude/projects, deny-by-default.

A project dir under ~/.claude/projects is named after its sanitized cwd (slashes -> -).
We only surface sessions whose slug matches a configured [stages] glob, so personal
projects are never opened. Also provides SudoRev-repo discovery for the POC: given a
root folder, find git repos whose remote points at the SudoRev org.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path

from .stages import slug_matches_any


@dataclass
class SessionFile:
    path: Path
    slug: str
    session_id: str  # filename stem (uuid)
    size: int


def discover_sessions(projects_root: Path, stages: dict[str, str]) -> list[SessionFile]:
    """All *.jsonl sessions whose project slug matches a [stages] glob."""
    out: list[SessionFile] = []
    if not projects_root.exists():
        return out
    for project_dir in sorted(projects_root.iterdir()):
        if not project_dir.is_dir():
            continue
        slug = project_dir.name
        if not slug_matches_any(slug, stages):
            continue
        for jsonl in sorted(project_dir.glob("*.jsonl")):
            try:
                size = jsonl.stat().st_size
            except OSError:
                continue
            out.append(
                SessionFile(path=jsonl, slug=slug, session_id=jsonl.stem, size=size)
            )
    return out


# ---- SudoRev repo discovery (POC sourcing) --------------------------------------

# Our GitHub org names, compared without regard to case. A repo counts as ours only when the
# org part of its remote is one of these exactly, so a lookalike org ("NotEarlBear/x",
# "earlbear-fork/x") does not. When the org is renamed, add the new name here beside the old
# one: clones made before the rename keep the old org in their remote.
OUR_ORGS = ("earlbear",)


def remote_org(remote: str) -> str:
    """The org (owner) part of a git remote, or "" when there is none.

    Handles git@host:Org/repo.git, https://host/Org/repo(.git) and ssh://git@host/Org/repo.
    """
    path = remote.strip().rstrip("/")
    if path.endswith(".git"):
        path = path[: -len(".git")]
    parts = [p for p in path.replace(":", "/").split("/") if p]
    return parts[-2] if len(parts) >= 2 else ""


def is_our_remote(remote: str) -> bool:
    return remote_org(remote).lower() in {org.lower() for org in OUR_ORGS}


def _git_remote(repo: Path) -> str:
    try:
        res = subprocess.run(
            ["git", "-C", str(repo), "remote", "get-url", "origin"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        return res.stdout.strip() if res.returncode == 0 else ""
    except (subprocess.SubprocessError, OSError):
        return ""


def is_company_repo(repo: Path) -> bool:
    return is_our_remote(_git_remote(repo))


def find_company_repos(root: Path, max_depth: int = 2) -> list[Path]:
    """Find git repos under `root` whose origin remote points at the SudoRev org."""
    found: list[Path] = []

    def walk(dir_path: Path, depth: int) -> None:
        if depth > max_depth:
            return
        if (dir_path / ".git").exists():
            if is_company_repo(dir_path):
                found.append(dir_path)
            return  # don't descend into a repo
        try:
            for child in sorted(dir_path.iterdir()):
                if child.is_dir() and not child.name.startswith("."):
                    walk(child, depth + 1)
        except OSError:
            return

    walk(root, 0)
    return found


def cwd_to_slug(cwd: Path) -> str:
    """Claude Code's project-dir naming: absolute path with separators replaced by '-'."""
    return str(cwd).replace("/", "-")
