"""Disposable end-to-end runner for the checked-in manual shell entry point."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from test_azure_snapshot import APP, APP_ID, APP_RG, DATA_RG, DEFINITIONS, ENV_ID, SUB, STAMP, template

ROOT = Path(__file__).resolve().parents[1]
HEAD, CONTROL = "a" * 40, "b" * 40
OLD = "registryexample.azurecr.io/web@sha256:" + "1" * 64
NEW = "registryexample.azurecr.io/web@sha256:" + "2" * 64
JOB = "job-example"

# Each fake command reads/writes a private disposable state file. No real
# executable with these names is invoked. All data are invented placeholders.
FAKE = r'''
import json, os, pathlib, signal, sys
p = pathlib.Path(os.environ["FAKE_STATE"])
s = json.loads(p.read_text())
a = sys.argv[1:]
cmd = pathlib.Path(sys.argv[0]).name
mode = s["mode"]
q = a[a.index("--query") + 1] if "--query" in a else ""
s["calls"].append([cmd, *a])
def save(): p.write_text(json.dumps(s))
def finish(value=None, code=0):
    save()
    if value is not None:
        if "-o" in a and a[a.index("-o") + 1] == "tsv":
            print("\n".join(value) if isinstance(value, list) else value)
        else: print(json.dumps(value))
    sys.exit(code)
if cmd == "sleep": finish()
if cmd == "git":
    if "rev-parse" in a:
        save(); print(s["control"] if a[1] == s["root"] else s["head"]); sys.exit()
    if "clone" in a: pathlib.Path(a[-1]).mkdir()
    finish()
if cmd == "curl":
    if "/compare/" in a[-1]: finish({"status": "ahead"})
    if "/actions/workflows/" in a[-1]: finish({"total_count": 0 if mode == "untested" else 1})
    save(); print("401", end=""); sys.exit()
assert cmd == "az"
assert a[a.index("--subscription")+1] == s["sub"]
if a[:2] == ["containerapp", "show"]:
    if q.startswith("{id:id,"):
        finish({"id": s["app_id"], "environment": s["env_id"], "latest": s["ready"], "ready": s["ready"], "mode": "Single", "template": s["template"]})
    values = {"properties.environmentId || properties.managedEnvironmentId": s["env_id"], "length(properties.template.containers)": "1", "properties.template.containers[0].image": s["app_image"], "properties.latestReadyRevisionName": s["ready"], "properties.configuration.ingress.fqdn": "app-example.example.test", "properties.template.containers[0].probes[].type": ["Liveness", "Readiness"], "properties.template.scale.minReplicas": "1", "properties.template.scale.maxReplicas": "1"}
    finish(values[q])
if a[:3] == ["containerapp", "job", "show"]:
    values = {"properties.environmentId || properties.managedEnvironmentId": s["env_id"] if mode != "wrong-job" else "wrong", "properties.configuration.triggerType": "Schedule", "length(properties.template.containers)": "1", "properties.template.containers[0].image": s["job_image"]}
    finish(values[q])
if a[:3] == ["containerapp", "auth", "show"]:
    auth = {"platform": {"enabled": mode != "auth-off"},
            "globalValidation": {"unauthenticatedClientAction": "RedirectToLoginPage",
                                 "redirectToProvider": "azureactivedirectory"},
            "identityProviders": {"azureActiveDirectory": {
                "registration": {"clientId": "12345678-1234-1234-1234-123456789abc",
                                 "openIdIssuer": "https://login.example.test/tenant/v2.0"}}}}
    if mode == "provider-off":
        auth["identityProviders"]["azureActiveDirectory"]["enabled"] = False
    if mode == "missing-registration":
        auth["identityProviders"]["azureActiveDirectory"].pop("registration")
    if mode == "allow-anonymous":
        auth["globalValidation"]["unauthenticatedClientAction"] = "AllowAnonymous"
    finish({"properties": auth} if mode == "wrapped-auth" else auth)
if a[:3] == ["containerapp", "revision", "list"]:
    finish([{"name": s["ready"], "active": True, "template": s["template"]}])
if a[:4] == ["containerapp", "env", "storage", "list"]:
    finish(s["definitions"])
if a[:2] == ["storage", "share-rm"]:
    account = a[a.index("--storage-account")+1]; share = a[a.index("--name")+1]
    assert a[a.index("-g")+1] == s["data_rg"]
    if a[2] == "snapshot":
        if mode == "second-snapshot" and account == "otheracct": finish(code=1)
        s["snapshots"].append(account)
        if mode == "interrupt" and account == "dataacct":
            save(); os.kill(os.getppid(), signal.SIGINT); finish(code=130)
        finish({"snapshot": s["stamp"]})
    if "--snapshot" in a: finish({"snapshot": s["stamp"]})
    if mode == "denied" and account == "otheracct": finish(code=1)
    finish({"id": f'/subscriptions/{s["sub"]}/resourceGroups/{s["data_rg"]}/providers/Microsoft.Storage/storageAccounts/{account}/fileServices/default/shares/{share}', "protocol": "NFS" if account == "dataacct" else "SMB"})
if a[:3] == ["containerapp", "job", "start"]:
    s["backups"] += 1; finish("job-example-execution")
if a[:4] == ["containerapp", "job", "execution", "show"]:
    finish("Failed" if mode == "backup-fail" or (mode == "post-backup-fail" and s["backups"] == 2) else "Succeeded")
if a[:2] == ["acr", "build"]:
    assert "APP_GIT_COMMIT=" + s["head"] in a
    finish()
if a[:3] == ["acr", "repository", "show"]: finish(s["new"].split("@")[1])
if a[:2] == ["containerapp", "update"]:
    s["app_image"] = a[a.index("--image")+1]
    s["ready"] = s["app"] + "--" + a[a.index("--revision-suffix")+1]
    finish(code=1 if mode == "app-partial" and s["app_image"] == s["new"] else 0)
if a[:3] == ["containerapp", "revision", "show"]:
    finish([True, "Provisioned", "Healthy", "Running", 100, 1])
if a[:3] == ["containerapp", "job", "update"]:
    if mode == "job-fail": finish(code=1)
    s["job_image"] = a[a.index("--image")+1]
    finish()
raise AssertionError(a)
'''


@pytest.fixture
def runner(tmp_path):
    fake = tmp_path / "commands"
    fake.mkdir()
    script = fake / "runner"
    script.write_text(f"#!{sys.executable} -S\n" + FAKE)
    script.chmod(0o755)
    for name in ("az", "curl", "git", "sleep"):
        (fake / name).symlink_to(script)
    # The helper and fake commands need only the standard library. Avoid
    # importing the app test environment on every disposable CLI call.
    python = fake / "python3"
    python.write_text(f'#!/usr/bin/env bash\nexec "{sys.executable}" -S "$@"\n')
    python.chmod(0o755)
    state_path = tmp_path / "state.json"
    env = dict(os.environ, PATH=f"{fake}:{os.environ['PATH']}", FAKE_STATE=str(state_path),
               AZURE_SUBSCRIPTION=SUB, AZURE_RESOURCE_GROUP=APP_RG, AZURE_APP=APP,
               AZURE_BACKUP_JOB=JOB, AZURE_DATA_RESOURCE_GROUP=DATA_RG, AZURE_RELEASE_SCRIPT_SHA=CONTROL)
    def run(mode, *, fresh=True, omit_job=False):
        if fresh:
            state = dict(mode=mode, control=CONTROL, head=HEAD, root=str(ROOT), sub=SUB,
                         app=APP, app_id=APP_ID, env_id=ENV_ID, data_rg=DATA_RG, stamp=STAMP,
                         app_image=OLD, job_image=OLD, new=NEW, ready="app-example--old",
                         template=template("data", "other", "tmp"), definitions=DEFINITIONS,
                         calls=[], snapshots=[], backups=0)
        else:
            state = json.loads(state_path.read_text()); state["mode"] = mode; state["calls"] = []
        state_path.write_text(json.dumps(state))
        selected = dict(env)
        if omit_job:
            selected.pop("AZURE_BACKUP_JOB")
        result = subprocess.run(["bash", str(ROOT / "scripts/azure_release_cloud_shell.sh"), HEAD],
                                input="yes\nverified\n", text=True, capture_output=True, env=selected, timeout=180)
        return result, json.loads(state_path.read_text())
    return run


def operations(state, *prefix):
    return [call for call in state["calls"] if call[:len(prefix)] == list(prefix)]


def test_manual_success_protects_every_share_then_builds_and_updates(runner):
    result, state = runner("ok")
    assert result.returncode == 0, result.stdout + result.stderr
    assert state["snapshots"] == ["dataacct", "otheracct"] and state["backups"] == 2
    assert state["app_image"] == state["job_image"] == NEW
    calls = state["calls"]
    assert calls.index(operations(state, "az", "storage", "share-rm", "snapshot")[-1]) < calls.index(operations(state, "az", "acr", "build")[0])
    assert calls.index(operations(state, "az", "containerapp", "job", "start")[0]) < calls.index(operations(state, "az", "acr", "build")[0])
    assert "Release accepted" in result.stdout


@pytest.mark.parametrize("mode,step", [("untested", "approved-commits"), ("wrong-job", "app-and-backup-selection"), ("auth-off", "pre-release-security"), ("provider-off", "pre-release-security"), ("missing-registration", "pre-release-security"), ("allow-anonymous", "pre-release-security"), ("denied", "mount-plan"), ("second-snapshot", "snapshot"), ("interrupt", "snapshot"), ("backup-fail", "pre-release-backup")])
def test_manual_negative_gate_blocks_build_and_update(runner, mode, step):
    result, state = runner(mode)
    assert result.returncode != 0 and f"Release blocked at {step}" in result.stderr
    assert not operations(state, "az", "acr", "build")
    assert not operations(state, "az", "containerapp", "update")
    assert not operations(state, "az", "containerapp", "job", "update")
    if mode in ("second-snapshot", "interrupt"):
        assert state["snapshots"] == ["dataacct"]
        # Explicit operator retry after inspecting partial state; fresh gate, never an automatic retry.
        retry, state = runner("ok", fresh=False)
        assert retry.returncode == 0, retry.stdout + retry.stderr
        assert state["snapshots"] == ["dataacct", "dataacct", "otheracct"]


def test_explicit_job_selector_required(runner):
    result, state = runner("ok", omit_job=True)
    assert result.returncode != 0 and "AZURE_BACKUP_JOB" in result.stderr
    assert not state["calls"]


def test_app_update_that_partially_succeeds_rolls_back_once(runner):
    result, state = runner("app-partial")
    assert result.returncode != 0 and "previous image verified serving" in result.stderr
    assert state["app_image"] == state["job_image"] == OLD
    assert len(operations(state, "az", "containerapp", "update")) == 2
    assert not operations(state, "az", "containerapp", "job", "update")


def test_job_update_failure_preserves_evidence_and_blocks_blind_retry(runner):
    result, state = runner("job-fail")
    assert result.returncode != 0 and "backup job state is unverified" in result.stderr
    assert state["app_image"] == NEW and state["job_image"] == OLD
    retry, state = runner("ok", fresh=False)
    assert retry.returncode != 0 and "Reconcile the previous partial release" in retry.stderr
    assert not operations(state, "az", "acr", "build")


def test_failed_post_release_backup_is_not_accepted(runner):
    result, state = runner("post-backup-fail")
    assert result.returncode != 0 and "Release blocked at post-release-backup" in result.stderr
    assert state["app_image"] == state["job_image"] == NEW and state["backups"] == 2
    assert "Release accepted" not in result.stdout


def test_wrapped_auth_response_also_passes(runner):
    result, state = runner("wrapped-auth")
    assert result.returncode == 0, result.stdout + result.stderr
    assert state["app_image"] == state["job_image"] == NEW
