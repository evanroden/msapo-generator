"""Synchronize one approved main commit; run only in a trusted private job."""
from __future__ import annotations

import argparse
import base64
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
from urllib.request import HTTPRedirectHandler, Request, build_opener

REF = "refs/heads/main"
SHA = re.compile(r"[0-9a-f]{40}\Z")
GITHUB = re.compile(r"https://github\.com/([A-Za-z0-9-]+)/([A-Za-z0-9_.-]+)\.git\Z")
AZURE = re.compile(r"https://dev\.azure\.com/([A-Za-z0-9][A-Za-z0-9-]*)/"
                   r"([A-Za-z0-9](?:[A-Za-z0-9._-]|%20)*)/_git/"
                   r"([A-Za-z0-9](?:[A-Za-z0-9._-]|%20)*)\Z")
GUID = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}\Z")


class Refusal(Exception):
    """A public-safe status, never raw Git output or private identifiers."""


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def verify_source(metadata, slug, repo_id):
    if not (str(metadata.get("id")) == repo_id
            and metadata.get("full_name", "").lower() == slug.lower()
            and metadata.get("owner", {}).get("type") == "Organization"
            and metadata.get("visibility") == "private"
            and metadata.get("default_branch") == "main"
            and not metadata.get("archived")):
        raise Refusal("source-identity-unverified")


def verify_target(metadata, project, repo_id, project_id):
    if not (str(metadata.get("id", "")).lower() == repo_id.lower()
            and str(metadata.get("project", {}).get("id", "")).lower() == project_id.lower()
            and metadata.get("defaultBranch") == REF
            and not metadata.get("isDisabled")
            and str(project.get("id", "")).lower() == project_id.lower()
            and project.get("visibility") == "private"):
        raise Refusal("destination-identity-unverified")


def api_get(url, token):
    request = Request(url, headers={"Authorization": "Bearer " + token,
                                    "Accept": "application/json"})
    with build_opener(NoRedirect()).open(request, timeout=30) as response:
        return json.load(response)


def live_config():
    source = os.environ.get("MSAPO_SYNC_GITHUB_URL", "")
    target = os.environ.get("MSAPO_SYNC_AZURE_URL", "")
    repo_id = os.environ.get("MSAPO_SYNC_GITHUB_REPO_ID", "")
    target_id = os.environ.get("MSAPO_SYNC_AZURE_REPO_ID", "")
    project_id = os.environ.get("MSAPO_SYNC_AZURE_PROJECT_ID", "")
    github_token = os.environ.get("MSAPO_SYNC_GITHUB_TOKEN", "")
    azure_token = os.environ.get("MSAPO_SYNC_AZURE_TOKEN", "")
    match = GITHUB.fullmatch(source)
    target_match = AZURE.fullmatch(target)
    if not (match and target_match and repo_id.isdecimal()
            and GUID.fullmatch(target_id) and GUID.fullmatch(project_id)
            and all(re.fullmatch(r"[!-~]+", t) for t in (github_token, azure_token))):
        raise Refusal("invalid-live-configuration")
    slug = "/".join(match.groups())
    if slug.lower() == "evanroden/msapo-generator":
        raise Refusal("public-source-forbidden")
    try:
        verify_source(api_get("https://api.github.com/repos/" + slug, github_token), slug, repo_id)
    except Refusal:
        raise
    except Exception:
        raise Refusal("source-identity-unverified") from None
    org, project, repo = target_match.groups()
    root = "https://dev.azure.com/" + org
    try:
        metadata = api_get(root + "/" + project + "/_apis/git/repositories/" + repo + "?api-version=7.1",
                           azure_token)
        project_metadata = api_get(root + "/_apis/projects/" + project_id + "?api-version=7.1", azure_token)
        verify_target(metadata, project_metadata, target_id, project_id)
    except Refusal:
        raise
    except Exception:
        raise Refusal("destination-identity-unverified") from None
    basic = base64.b64encode(("x-access-token:" + github_token).encode()).decode()
    return (source, "Authorization: Basic " + basic), (target, "Authorization: Bearer " + azure_token)


def git(work, args, *, header=None, fixture=False, failure="git-failed", allowed=(0,)):
    # No inherited Git config, credential helpers, tracing, or cross-endpoint headers.
    env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "MSAPO_SYNC_"))}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
               GIT_TERMINAL_PROMPT="0", GIT_CONFIG_COUNT="1" if header else "0")
    if header:
        env.update(GIT_CONFIG_KEY_0="http.extraHeader", GIT_CONFIG_VALUE_0=header)
    protocol = "file" if fixture else "https"
    try:
        result = subprocess.run(["git", "-c", "protocol.allow=never", "-c",
                                 f"protocol.{protocol}.allow=always", "-c",
                                 "http.followRedirects=false", "-c", "credential.helper=",
                                 *args], cwd=work, env=env, capture_output=True,
                                text=True, timeout=300, check=False)
    except (OSError, subprocess.TimeoutExpired, UnicodeError):
        raise Refusal(failure) from None
    if result.returncode not in allowed:
        raise Refusal(failure)
    return result


def sync(source, target, approved, *, apply=False, fixture=False):
    """Return a redacted result; only an ordinary one-ref push can write."""
    if not SHA.fullmatch(approved):
        raise Refusal("invalid-approved-sha")
    with tempfile.TemporaryDirectory(prefix="msapo-sync-") as work:
        def run(args, **kw):
            return git(work, args, fixture=fixture, **kw)

        def remote(endpoint, args, failure, **kw):
            url, header = endpoint
            return run([*args, url, REF], header=header, failure=failure, **kw)

        def tip(endpoint, name):
            result = remote(endpoint, ["ls-remote", "--exit-code", "--refs"],
                            name + "-read-failed", allowed=(0, 2))
            if result.returncode == 2:
                raise Refusal(name + "-main-missing")
            fields = result.stdout.split()
            if len(fields) != 2 or not SHA.fullmatch(fields[0]) or fields[1] != REF:
                raise Refusal(name + "-ref-invalid")
            return fields[0]

        def fetch(endpoint, name):
            remote(endpoint, ["fetch", "--no-tags", "--no-recurse-submodules"], name + "-fetch-failed")
            return run(["rev-parse", "--verify", "FETCH_HEAD^{commit}"]).stdout.strip()

        run(["init", "--bare", "--object-format=sha1", "--template="])
        current = fetch(source, "source")
        if current != approved:
            present = run(["cat-file", "-e", approved + "^{commit}"], allowed=(0, 1, 128))
            raise Refusal("stale-job" if present.returncode == 0 else "approved-commit-missing")
        old = fetch(target, "destination")
        if tip(source, "source") != approved:
            raise Refusal("stale-job")
        if tip(target, "destination") != old:
            raise Refusal("destination-changed")
        if old == approved:
            return "equal"
        ancestor = run(["merge-base", "--is-ancestor", old, approved], allowed=(0, 1))
        if ancestor.returncode:
            raise Refusal("destination-ahead-or-diverged")
        if not apply:
            return "fast-forward-available"
        # No force, leases, --mirror, tags, deletions, or pushes to source.
        # The receiver's non-fast-forward policy also protects a racing writer.
        run(["push", "--no-follow-tags", "--recurse-submodules=no",
             target[0], approved + ":" + REF], header=target[1], failure="push-failed")
        if tip(target, "destination") != approved:
            raise Refusal("destination-verification-failed")
        if tip(source, "source") != approved:
            raise Refusal("stale-after-push")
        return "fast-forward-verified"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--approved-sha", required=True)
    parser.add_argument("--apply", action="store_true", help="otherwise compare only")
    parser.add_argument("--fixture", nargs=2, metavar=("SOURCE", "DEST"),
                        help="two disposable local bare repositories; never network")
    args = parser.parse_args()
    try:
        if args.fixture:
            try:
                paths = [Path(p).resolve(strict=True) for p in args.fixture]
            except OSError:
                raise Refusal("invalid-fixture") from None
            if paths[0] == paths[1] or not all(p.is_dir() and (p / "objects").is_dir() for p in paths):
                raise Refusal("invalid-fixture")
            source, target = [(str(p), None) for p in paths]
        else:
            source, target = live_config()
        print(sync(source, target, args.approved_sha, apply=args.apply, fixture=bool(args.fixture)))
        return 0
    except Refusal as exc:
        print(str(exc))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
