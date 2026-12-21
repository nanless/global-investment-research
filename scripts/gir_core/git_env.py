"""Sanitized Git subprocess environment and dynamic GitHub Pages URL derivation."""

from __future__ import annotations

import os
from pathlib import Path
import re
import subprocess
from typing import Iterable, Mapping
from urllib.parse import urlsplit

DEFAULT_PAGES_BASE_URL = "https://nanless.github.io/global-investment-research"

STRIPPED_GIT_ENV_VARS: tuple[str, ...] = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_COMMON_DIR",
    "GIT_INDEX_FILE",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_PREFIX",
    "GIT_SUPER_PREFIX",
    "GIT_TERMINAL_PROMPT",
)

STRIPPED_GITHUB_AUTH_VARS: tuple[str, ...] = (
    "GITHUB_TOKEN",
    "GH_TOKEN",
    "GH_REPO",
)

_GITHUB_REMOTE_PATTERNS: tuple[str, ...] = (
    r"(?i:https://)(?:[^/@\s]+@)?(?i:github\.com)(?::443)?/([\w.-]+/[\w.-]+?)(?:\.git)?/?",
    r"(?i:ssh://)(?:[\w.-]+@)?(?i:github\.com)(?::22)?/([\w.-]+/[\w.-]+?)(?:\.git)?/?",
    r"(?:[\w.-]+@)?(?i:github\.com):([\w.-]+/[\w.-]+?)(?:\.git)?/?",
)

_GITHUB_SSH_ALIAS_PATTERNS: tuple[str, ...] = (
    r"(?i:ssh://)(?:[\w.-]+@)?[^/:\s]*github[^/:\s]*(?::\d+)?/([\w.-]+/[\w.-]+?)(?:\.git)?/?",
    r"(?:[\w.-]+@)?[^/:\s]*github[^/:\s]*:([\w.-]+/[\w.-]+?)(?:\.git)?/?",
)


def clean_git_env(
    base_env: Mapping[str, str] | None = None,
    *,
    extra_strip: Iterable[str] = (),
    strip_github_auth: bool = False,
) -> dict[str, str]:
    """Return a sanitized subprocess environment isolated from inherited Git overrides."""
    env = dict(os.environ if base_env is None else base_env)
    for key in STRIPPED_GIT_ENV_VARS:
        env.pop(key, None)
    if strip_github_auth:
        for key in STRIPPED_GITHUB_AUTH_VARS:
            env.pop(key, None)
        env["GH_PROMPT_DISABLED"] = "1"
    for key in extra_strip:
        env.pop(key, None)
    env["GIT_TERMINAL_PROMPT"] = "0"
    return env


def github_repository_from_remote(url: str, *, allow_ssh_aliases: bool = False) -> str:
    """Parse `owner/repo` from standard GitHub HTTPS/SSH/SCP remote URLs.

    By default only canonical `github.com` hosts are accepted (preventing enterprise
    GitHub hosts from being rewritten to public `*.github.io` Pages URLs). Callers
    that intentionally support `~/.ssh/config` aliases (e.g. `git@github-work:...`)
    may opt in with `allow_ssh_aliases=True`.
    """
    text = (url or "").strip()
    patterns = _GITHUB_REMOTE_PATTERNS + (_GITHUB_SSH_ALIAS_PATTERNS if allow_ssh_aliases else ())
    for pattern in patterns:
        match = re.fullmatch(pattern, text, flags=re.ASCII)
        if match:
            return match[1]
    raise ValueError("Publication requires an origin URL that identifies a github.com repository.")


def pages_base_url_for_repository(repository: str) -> str:
    """Compute canonical GitHub Pages base URL (without trailing slash) for `owner/repo`."""
    parts = repository.strip().split("/")
    if len(parts) != 2 or not parts[0] or not parts[1]:
        raise ValueError(f"Invalid GitHub repository slug: {repository!r}")
    owner, repo = parts
    host = f"https://{owner.lower()}.github.io"
    if repo.casefold() == f"{owner.casefold()}.github.io":
        return host
    return f"{host}/{repo}"


def _valid_https_base_url(raw: str) -> str | None:
    cleaned = raw.strip().rstrip("/")
    if not cleaned.startswith("https://") or any(ch.isspace() for ch in cleaned):
        return None
    parsed = urlsplit(cleaned)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or not parsed.netloc
        or "@" in parsed.netloc
        or parsed.query
        or parsed.fragment
    ):
        return None
    try:
        _ = parsed.port
    except ValueError:
        return None
    return cleaned


def pages_base_url(
    repo_root: Path | str | None = None,
    *,
    default: str = DEFAULT_PAGES_BASE_URL,
) -> str:
    """Derive GitHub Pages base URL from `GIR_PAGES_BASE_URL` or `git remote get-url origin`."""
    override = _valid_https_base_url(os.environ.get("GIR_PAGES_BASE_URL", ""))
    if override is not None:
        return override
    cwd = Path(repo_root) if repo_root is not None else Path.cwd()
    if (cwd / ".git").exists():
        try:
            proc = subprocess.run(
                ["git", "remote", "get-url", "origin"],
                cwd=cwd,
                env=clean_git_env(),
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                repo = github_repository_from_remote(proc.stdout.strip())
                return pages_base_url_for_repository(repo)
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
    return default.rstrip("/")


__all__ = [
    "DEFAULT_PAGES_BASE_URL",
    "STRIPPED_GITHUB_AUTH_VARS",
    "STRIPPED_GIT_ENV_VARS",
    "clean_git_env",
    "github_repository_from_remote",
    "pages_base_url",
    "pages_base_url_for_repository",
]
