"""Exercise one-way sync against disposable, synthetic Git repositories."""
from pathlib import Path
import os
import subprocess

import pytest

from scripts.azure_repos_sync import _sync, azure_url


def git(repo, *args, check=True, env=None):
    return subprocess.run(("git", "-C", str(repo), *args), check=check,
                          text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)


@pytest.fixture
def repos(tmp_path):
    origin, azure, work = (tmp_path / name for name in ("origin.git", "azure.git", "work"))
    for directory in (origin, azure):
        subprocess.run(("git", "init", "--bare", "--initial-branch=main", str(directory)),
                       check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    subprocess.run(("git", "clone", str(origin), str(work)), check=True,
                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    git(work, "config", "user.name", "Synthetic Test")
    git(work, "config", "user.email", "synthetic@example.invalid")
    (work / "synthetic.txt").write_text("first\n")
    git(work, "add", "synthetic.txt")
    git(work, "commit", "-m", "synthetic first")
    first = git(work, "rev-parse", "HEAD").stdout.strip()
    git(work, "push", "origin", "HEAD:refs/heads/main")
    git(work, "push", str(azure), "HEAD:refs/heads/main")
    return origin, azure, work, first


def commit(work, text):
    (work / "synthetic.txt").write_text(text)
    git(work, "add", "synthetic.txt")
    git(work, "commit", "-m", "synthetic change")
    return git(work, "rev-parse", "HEAD").stdout.strip()


def remote(work, repo):
    return git(work, "ls-remote", str(repo), "refs/heads/main").stdout.split()[0]


def test_sync_fast_forwards_exact_head_and_is_idempotent(repos):
    origin, azure, work, first = repos
    second = commit(work, "second\n")
    git(work, "push", "origin", "HEAD:refs/heads/main")
    assert remote(work, azure) == first
    assert _sync(work, str(azure), second) == second
    assert remote(work, azure) == remote(work, origin) == second
    assert _sync(work, str(azure), second) == second


def test_stale_github_main_never_pushes(repos):
    origin, azure, work, first = repos
    second = commit(work, "second\n")
    git(work, "push", "origin", "HEAD:refs/heads/main")
    git(work, "checkout", "--detach", first)
    with pytest.raises(ValueError, match="GitHub main advanced"):
        _sync(work, str(azure), first)
    assert remote(work, azure) == first
    assert remote(work, origin) == second


def test_github_main_advancing_before_push_never_updates_azure(repos, monkeypatch):
    from scripts import azure_repos_sync as sync

    origin, azure, work, first = repos
    second = commit(work, "second\n")
    git(work, "push", "origin", "HEAD:refs/heads/main")
    original = sync._remote_main
    source_reads = 0

    def changing_source(repo, ref):
        nonlocal source_reads
        if ref == "origin":
            source_reads += 1
            if source_reads == 2:
                return "f" * 40  # Simulate a newer GitHub main between checks.
        return original(repo, ref)

    monkeypatch.setattr(sync, "_remote_main", changing_source)
    with pytest.raises(ValueError, match="GitHub main advanced"):
        sync._sync(work, str(azure), second)
    assert remote(work, azure) == first


def test_command_does_not_print_private_url_or_credentials(repos):
    _, _, work, first = repos
    script = Path(__file__).resolve().parents[1] / "scripts" / "azure_repos_sync.py"
    secret_url = "https://user:private-token@dev.azure.com/org/project/_git/repo"
    result = subprocess.run(("python", str(script)), cwd=work, text=True,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            env={**os.environ, "AZURE_REPOS_SYNC_URL": secret_url,
                                 "VALIDATED_SHA": first})
    assert result.returncode != 0
    assert secret_url not in result.stdout + result.stderr
    assert "private-token" not in result.stdout + result.stderr


def test_unknown_azure_only_commit_is_not_fetched_or_overwritten(repos, tmp_path):
    origin, azure, work, first = repos
    other = tmp_path / "other"
    subprocess.run(("git", "clone", str(azure), str(other)), check=True,
                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    git(other, "config", "user.name", "Synthetic Test")
    git(other, "config", "user.email", "synthetic@example.invalid")
    azure_only = commit(other, "azure-only synthetic change\n")
    git(other, "push", "origin", "HEAD:refs/heads/main")
    assert git(work, "cat-file", "-e", azure_only + "^{commit}", check=False).returncode
    with pytest.raises(ValueError, match="unknown commit"):
        _sync(work, str(azure), first)
    assert remote(work, azure) == azure_only
    assert git(work, "cat-file", "-e", azure_only + "^{commit}", check=False).returncode


def test_known_divergent_azure_commit_is_not_overwritten(repos):
    origin, azure, work, first = repos
    second = commit(work, "github synthetic change\n")
    git(work, "push", "origin", "HEAD:refs/heads/main")
    git(work, "checkout", "--detach", first)
    alternative = commit(work, "different synthetic change\n")
    git(work, "push", str(azure), "HEAD:refs/heads/main")
    git(work, "checkout", "--detach", second)
    with pytest.raises(ValueError, match="not an ancestor"):
        _sync(work, str(azure), second)
    assert remote(work, azure) == alternative


@pytest.mark.parametrize("url", [
    "http://dev.azure.com/org/project/_git/repo",
    "https://user:secret@dev.azure.com/org/project/_git/repo",
    "https://dev.azure.com/org/project/_git/repo?secret=value",
    "https://dev.azure.com/org/project/_git/repo#fragment",
    "https://dev.azure.com/org/project/_git/../other",
    "https://dev.azure.com/org/project/_git/%2e%2e",
    "https://dev.azure.com/org/project/_git/x%2fy",
    "https://github.com/org/project/_git/repo",
])
def test_destination_rejects_credentials_other_hosts_and_unsafe_paths(url):
    with pytest.raises(ValueError):
        azure_url(url)


def test_destination_accepts_encoded_project_names():
    value = "https://dev.azure.com/org/My%20Project/_git/report-generator"
    assert azure_url(value) == value


def test_azure_bearer_configuration_does_not_match_github(repos):
    _, _, work, _ = repos
    env = {**os.environ, "GIT_CONFIG_COUNT": "1",
           "GIT_CONFIG_KEY_0": "http.https://dev.azure.com/.extraheader",
           "GIT_CONFIG_VALUE_0": "AUTHORIZATION: bearer synthetic-token"}
    azure = git(work, "config", "--get-urlmatch", "http.extraheader",
                "https://dev.azure.com/org/project/_git/repo", env=env)
    github = git(work, "config", "--get-urlmatch", "http.extraheader",
                 "https://github.com/org/repo", check=False, env=env)
    assert azure.stdout.strip() == "AUTHORIZATION: bearer synthetic-token"
    assert github.returncode != 0 and not github.stdout
