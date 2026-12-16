"""Fast-forward one verified public main commit to an Azure Repos main.

This script does not deploy, create credentials, or fetch Azure-only objects.
The calling workflow must first establish that the exact commit passed its
required main-branch checks and supply a narrowly scoped identity.
"""
from __future__ import annotations

import os
from pathlib import Path
import re
import subprocess
from urllib.parse import unquote, urlsplit


SHA = re.compile(r"[0-9a-f]{40}\Z")
MAIN = "refs/heads/main"


class SyncError(ValueError):
    """A fixed, non-sensitive reason for refusing a synchronization."""


def azure_url(value: str) -> str:
    """Accept only a credential-free, explicit Azure Repos HTTPS URL."""
    if not isinstance(value, str) or any(ord(ch) < 33 or ord(ch) == 127 for ch in value):
        raise SyncError("The Azure Repos destination is invalid.")
    parts = urlsplit(value)
    segments = parts.path.split("/")
    def valid_segment(segment):
        if not segment or re.search(r"%(?![0-9a-fA-F]{2})", segment):
            return False
        decoded = unquote(segment)
        return (decoded not in (".", "..") and not any(
            ch in "/\\" or ord(ch) < 32 or ord(ch) == 127 for ch in decoded))

    if (parts.scheme != "https" or parts.netloc.lower() != "dev.azure.com"
            or parts.username or parts.password or parts.query or parts.fragment
            or len(segments) != 5 or segments[0] != "" or segments[3] != "_git"
            or any(not valid_segment(segment) for segment in (segments[1], segments[2], segments[4]))):
        raise SyncError("The Azure Repos destination is invalid.")
    return value


def _git(repo: Path, *args: str, check=True):
    # A URL may identify a private project. Never include command arguments or
    # remote stderr in workflow logs; credentials are provided out of band.
    result = subprocess.run(("git", "-C", str(repo), *args),
                            text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
    if check and result.returncode:
        raise SyncError("A Git synchronization step failed; neither history nor credentials were printed.")
    return result


def _remote_main(repo: Path, remote: str) -> str:
    result = _git(repo, "ls-remote", "--exit-code", remote, MAIN)
    rows = result.stdout.strip().splitlines()
    if len(rows) != 1:
        raise SyncError("The source or destination main branch is unavailable or ambiguous.")
    fields = rows[0].split()
    if len(fields) != 2 or not SHA.fullmatch(fields[0]) or fields[1] != MAIN:
        raise SyncError("The source or destination main branch is unavailable or ambiguous.")
    return fields[0]


def _sync(repo: Path, destination: str, expected: str):
    """Push only an exact current, already-tested GitHub main; never force.

    The public entry point validates the destination. This internal seam also
    permits isolated bare repositories in tests.
    """
    repo = Path(repo)
    if not SHA.fullmatch(expected):
        raise SyncError("A full validated commit SHA is required.")
    if _git(repo, "rev-parse", "HEAD").stdout.strip() != expected:
        raise SyncError("The checked-out commit does not match the validated commit.")
    if _remote_main(repo, "origin") != expected:
        raise SyncError("GitHub main advanced; wait for checks on its current commit.")
    remote = _remote_main(repo, destination)
    # Never fetch Azure history to the GitHub runner. If the target has any
    # unknown/Azure-only commit, stop before negotiation or push.
    if _git(repo, "cat-file", "-e", remote + "^{commit}", check=False).returncode:
        raise SyncError("Azure main contains an unknown commit; investigate divergence before syncing.")
    if _git(repo, "merge-base", "--is-ancestor", remote, expected, check=False).returncode:
        raise SyncError("Azure main is not an ancestor of the tested GitHub commit; no push was made.")
    if _remote_main(repo, "origin") != expected:
        raise SyncError("GitHub main advanced; wait for checks on its current commit.")
    if remote != expected:
        _git(repo, "push", destination, expected + ":" + MAIN)
    if _remote_main(repo, destination) != expected:
        raise SyncError("Azure main changed during synchronization; inspect both repositories.")
    if _remote_main(repo, "origin") != expected:
        raise SyncError("GitHub main advanced during synchronization; wait for its checks.")
    return expected


def sync(repo: Path, destination: str, expected: str):
    return _sync(repo, azure_url(destination), expected)


def main():
    destination = os.environ.get("AZURE_REPOS_SYNC_URL", "")
    expected = os.environ.get("VALIDATED_SHA", "")
    try:
        synced = sync(Path.cwd(), destination, expected)
    except SyncError as exc:
        raise SystemExit(str(exc)) from None
    except (ValueError, OSError):
        # A generic failure avoids leaking a private URL or tool output.
        raise SystemExit("Azure Repos sync stopped. Check the guarded-sync job and both branch histories.")
    print("Azure Repos main matches validated GitHub commit " + synced)


if __name__ == "__main__":
    main()
