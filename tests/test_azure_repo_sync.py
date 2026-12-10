"""Real Git processes and disposable repositories; no service or customer data."""
from pathlib import Path
import os
import subprocess
import sys

import pytest
from scripts import azure_repo_sync

SCRIPT = Path(azure_repo_sync.__file__).resolve()
REF = azure_repo_sync.REF


def git(path, *args):
    return subprocess.check_output(["git", *args], cwd=path, text=True, stderr=subprocess.PIPE).strip()


@pytest.fixture
def repos(tmp_path, monkeypatch):
    # Fake identity; do not use any personal signing or global configuration.
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    src, dst, work, other = [tmp_path / p for p in ("source", "destination", "work", "other")]
    for p in (src, dst):
        git(tmp_path, "init", "--bare", "--initial-branch=main", str(p))
    git(tmp_path, "init", "--initial-branch=main", str(work))
    git(work, "config", "user.name", "Synthetic Sync")
    git(work, "config", "user.email", "sync@example.invalid")
    git(work, "commit", "--allow-empty", "-m", "initial")
    initial = git(work, "rev-parse", "HEAD")
    git(work, "tag", "historical")
    for p in (src, dst):
        git(work, "push", str(p), "main", "refs/tags/historical")
    git(tmp_path, "clone", str(dst), str(other))
    git(other, "config", "user.name", "Synthetic Azure")
    git(other, "config", "user.email", "azure@example.invalid")
    return src, dst, work, other, initial


def advance(work, remote, message):
    git(work, "commit", "--allow-empty", "-m", message)
    git(work, "push", str(remote), "main")
    return git(work, "rev-parse", "HEAD")


def refs(repo):
    return git(repo, "show-ref")


def invoke(repos, sha, apply=True):
    src, dst, *_ = repos
    result = subprocess.run([sys.executable, str(SCRIPT), "--fixture", str(src), str(dst),
                             "--approved-sha", sha, *(["--apply"] if apply else [])],
                            capture_output=True, text=True, check=False)
    assert not result.stderr
    return result.returncode, result.stdout.strip()


def test_equal_compare_and_retry(repos):
    src, dst, work, _, initial = repos
    assert invoke(repos, initial) == (0, "equal")
    new = advance(work, src, "approved")
    git(work, "tag", "private-source-only")
    git(work, "push", str(src), "refs/tags/private-source-only")
    git(dst, "tag", "azure-only-tag", initial)
    source_before, dest_before = refs(src), refs(dst)
    assert invoke(repos, new, False) == (0, "fast-forward-available")
    assert refs(dst) == dest_before
    assert invoke(repos, new) == (0, "fast-forward-verified")
    assert git(dst, "rev-parse", REF) == new
    assert git(dst, "rev-parse", new + "^") == initial
    assert refs(dst) == dest_before.replace(initial + " " + REF, new + " " + REF)
    assert refs(src) == source_before
    assert invoke(repos, new) == (0, "equal")


@pytest.mark.parametrize("diverge", [False, True])
def test_destination_ahead_or_divergent_unchanged(repos, diverge):
    src, dst, work, other, initial = repos
    wanted = advance(work, src, "approved") if diverge else initial
    advance(other, dst, "Azure-only")
    before = refs(src), refs(dst)
    assert invoke(repos, wanted) == (1, "destination-ahead-or-diverged")
    assert (refs(src), refs(dst)) == before


def test_stale_missing_and_invalid(repos):
    src, dst, work, _, initial = repos
    advance(work, src, "approved")
    before = refs(src), refs(dst)
    assert invoke(repos, initial) == (1, "stale-job")
    assert invoke(repos, "f" * 40) == (1, "approved-commit-missing")
    assert invoke(repos, initial[:8]) == (1, "invalid-approved-sha")
    assert (refs(src), refs(dst)) == before


def test_failed_push_retry(repos):
    src, dst, work, _, initial = repos
    wanted = advance(work, src, "approved")
    hook = dst / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\necho synthetic-private-diagnostic >&2\nexit 1\n")
    hook.chmod(0o755)
    assert invoke(repos, wanted) == (1, "push-failed")
    assert git(dst, "rev-parse", REF) == initial
    hook.unlink()
    assert invoke(repos, wanted) == (0, "fast-forward-verified")
    assert invoke(repos, wanted) == (0, "equal")


@pytest.mark.parametrize("change", [{"visibility": "public"}, {"id": 2},
                                    {"owner": {"type": "User"}}, {"default_branch": "other"},
                                    {"full_name": "other/repo"}, {"archived": True}])
def test_identity_refusal(change):
    metadata = {"id": 1, "full_name": "fixture/repo", "owner": {"type": "Organization"},
                "visibility": "private", "default_branch": "main", "archived": False}
    azure_repo_sync.verify_source(metadata, "fixture/repo", "1")
    with pytest.raises(azure_repo_sync.Refusal, match="source-identity-unverified"):
        azure_repo_sync.verify_source({**metadata, **change}, "fixture/repo", "1")


@pytest.mark.parametrize("change", [{"defaultBranch": "refs/heads/other"}, {"id": "wrong"},
                                    {"project": {"id": "wrong"}}, {"isDisabled": True}])
def test_destination_identity_refusal(change):
    metadata = {"id": "repo", "project": {"id": "project"}, "defaultBranch": REF}
    project = {"id": "project", "visibility": "private"}
    azure_repo_sync.verify_target(metadata, project, "repo", "project")
    with pytest.raises(azure_repo_sync.Refusal, match="destination-identity-unverified"):
        azure_repo_sync.verify_target({**metadata, **change}, project, "repo", "project")
    with pytest.raises(azure_repo_sync.Refusal, match="destination-identity-unverified"):
        azure_repo_sync.verify_target(metadata, {**project, "visibility": "public"}, "repo", "project")


def test_live_identity_and_credentials_are_endpoint_bound(monkeypatch):
    rid = "00000000-0000-0000-0000-000000000001"
    pid = "00000000-0000-0000-0000-000000000002"
    settings = {"GITHUB_URL": "https://github.com/fixture/repo.git", "GITHUB_REPO_ID": "1",
                "GITHUB_TOKEN": "fake-github-token", "AZURE_URL": "https://dev.azure.com/fixture/project/_git/repo",
                "AZURE_REPO_ID": rid, "AZURE_PROJECT_ID": pid, "AZURE_TOKEN": "fake-azure-token"}
    for key, value in settings.items():
        monkeypatch.setenv("MSAPO_SYNC_" + key, value)
    calls = []

    def metadata(url, token):
        calls.append((url, token))
        if url.startswith("https://api.github.com/"):
            return {"id": 1, "full_name": "fixture/repo", "owner": {"type": "Organization"},
                    "visibility": "private", "default_branch": "main"}
        if "/_apis/git/" in url:
            return {"id": rid, "project": {"id": pid}, "defaultBranch": REF}
        return {"id": pid, "visibility": "private"}

    monkeypatch.setattr(azure_repo_sync, "api_get", metadata)
    source, dest = azure_repo_sync.live_config()
    assert source[0] == settings["GITHUB_URL"] and source[1].startswith("Authorization: Basic ")
    assert dest == (settings["AZURE_URL"], "Authorization: Bearer fake-azure-token")
    assert [token for _, token in calls] == ["fake-github-token", "fake-azure-token", "fake-azure-token"]
    monkeypatch.setenv("MSAPO_SYNC_AZURE_URL", "https://github.com/fixture/repo.git")
    with pytest.raises(azure_repo_sync.Refusal, match="invalid-live-configuration"):
        azure_repo_sync.live_config()
    monkeypatch.setenv("MSAPO_SYNC_AZURE_URL", settings["AZURE_URL"])
    monkeypatch.setenv("MSAPO_SYNC_GITHUB_URL", "https://github.com/evanroden/msapo-generator.git")
    with pytest.raises(azure_repo_sync.Refusal, match="public-source-forbidden"):
        azure_repo_sync.live_config()
    assert len(calls) == 3


def test_concurrent_divergence_rejected_by_receiver(repos, monkeypatch):
    src, dst, work, other, _ = repos
    wanted = advance(work, src, "approved")
    original = azure_repo_sync.git
    race = []

    def racing_git(path, args, **kwargs):
        if args[0] == "push":
            race.append(advance(other, dst, "concurrent Azure-only"))
        return original(path, args, **kwargs)

    monkeypatch.setattr(azure_repo_sync, "git", racing_git)
    with pytest.raises(azure_repo_sync.Refusal, match="push-failed"):
        azure_repo_sync.sync((str(src), None), (str(dst), None), wanted, apply=True, fixture=True)
    assert git(dst, "rev-parse", REF) == race[0]
    assert git(src, "rev-parse", REF) == wanted


def test_source_advances_after_push_stops_release(repos, monkeypatch):
    src, dst, work, _, _ = repos
    wanted = advance(work, src, "approved")
    original = azure_repo_sync.git
    race = []

    def racing_git(path, args, **kwargs):
        result = original(path, args, **kwargs)
        if args[0] == "push":
            race.append(advance(work, src, "new approved"))
        return result

    monkeypatch.setattr(azure_repo_sync, "git", racing_git)
    with pytest.raises(azure_repo_sync.Refusal, match="stale-after-push"):
        azure_repo_sync.sync((str(src), None), (str(dst), None), wanted, apply=True, fixture=True)
    assert git(dst, "rev-parse", REF) == wanted
    assert git(src, "rev-parse", REF) == race[0]
    monkeypatch.setattr(azure_repo_sync, "git", original)
    assert invoke(repos, race[0]) == (0, "fast-forward-verified")
