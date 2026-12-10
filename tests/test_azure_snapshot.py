"""All Azure inputs and outputs here are synthetic; no Azure process is started."""
import copy
import subprocess

import pytest

from scripts import azure_snapshot as snap

SUB = "00000000-0000-0000-0000-000000000001"
APP_RG, ENV_RG, DATA_RG = "group-app", "group-env", "group-data"
APP, ENV = "app-example", "env-example"
BASE = f"/subscriptions/{SUB}/resourceGroups/"
APP_ID = BASE + APP_RG + "/providers/Microsoft.App/containerApps/" + APP
ENV_ID = BASE + ENV_RG + "/providers/Microsoft.App/managedEnvironments/" + ENV
STAMP = "2026-01-01T00:00:00Z"
VOLUMES = [
    {"name": "data", "storageName": "data", "storageType": "NfsAzureFile"},
    {"name": "other", "storageName": "other", "storageType": "AzureFile"},
    {"name": "tmp", "storageType": "EmptyDir"},
    {"name": "unmounted", "storageName": "unrelated", "storageType": "AzureFile"},
]
DEFINITIONS = [
    {"name": "data", "properties": {"nfsAzureFile": {"server": "dataacct.file.core.windows.net", "shareName": "/dataacct/live"}}},
    {"name": "other", "properties": {"azureFile": {"accountName": "otheracct", "shareName": "files"}}},
    {"name": "unrelated", "properties": {"azureFile": {"accountName": "backupacct", "shareName": "archive"}}},
]


def template(*mounts):
    return {"volumes": copy.deepcopy(VOLUMES), "containers": [{"volumeMounts": [{"volumeName": name} for name in mounts]}]}


class World:
    def __init__(self):
        self.app = {"id": APP_ID, "environment": ENV_ID, "latest": "rev-example", "ready": "rev-example", "mode": "Single", "template": template("data", "other", "tmp", "data")}
        self.revisions = [{"name": "rev-example", "active": True, "template": copy.deepcopy(self.app["template"])}]
        self.defs = copy.deepcopy(DEFINITIONS)
        self.calls = []
        self.fail = None
        self.created = []

    def __call__(self, *args):
        self.calls.append(args)
        assert args[args.index("--subscription") + 1] == SUB
        assert not any("key" in item.lower() for item in args)
        if args[:2] == ("containerapp", "show"):
            return self.app
        if args[:3] == ("containerapp", "revision", "list"):
            return self.revisions
        if args[:4] == ("containerapp", "env", "storage", "list"):
            assert args[args.index("-g") + 1] == ENV_RG
            return self.defs
        assert args[:2] == ("storage", "share-rm")
        assert args[args.index("-g") + 1] == DATA_RG
        account = args[args.index("--storage-account") + 1]
        share = args[args.index("--name") + 1]
        if self.fail == (args[2], account):
            raise subprocess.CalledProcessError(1, args, stderr="private error")
        if args[2] == "snapshot":
            self.created.append((account, share))
            return {"snapshot": STAMP}
        if "--snapshot" in args:
            assert (account, share) in self.created
            return {"snapshot": STAMP}
        return {"id": BASE + DATA_RG + f"/providers/Microsoft.Storage/storageAccounts/{account}/fileServices/default/shares/{share}", "protocol": "NFS" if account == "dataacct" else "SMB"}

    def plan(self):
        return snap.plan(SUB, APP_RG, APP, DATA_RG, read=self)


def test_nfs_and_smb_only_mounted_deduplicated_and_init_mounts():
    t = template("data", "tmp", "data")
    t["initContainers"] = [{"volumeMounts": [{"volumeName": "other"}]}]
    assert snap.mounted_shares({"properties": {"template": t}}, DEFINITIONS) == [("dataacct", "live"), ("otheracct", "files")]


@pytest.mark.parametrize("problem", ["no-mount", "no-definition", "duplicate-definition", "duplicate-volume", "mixed-definition", "wrong-protocol", "wrong-server", "nested-share", "missing-volume", "unknown-type"])
def test_unresolved_mount_fails_closed(problem):
    t, defs = template("data"), copy.deepcopy(DEFINITIONS)
    if problem == "no-mount":
        t = template("tmp")
    elif problem == "no-definition":
        defs.pop(0)
    elif problem == "duplicate-definition":
        defs.append(copy.deepcopy(defs[0]))
    elif problem == "duplicate-volume":
        t["volumes"].append(copy.deepcopy(t["volumes"][0]))
    elif problem == "mixed-definition":
        defs[0]["properties"]["azureFile"] = defs[1]["properties"]["azureFile"]
    elif problem == "wrong-protocol":
        t["volumes"][0]["storageType"] = "AzureFile"
    elif problem == "wrong-server":
        defs[0]["properties"]["nfsAzureFile"]["server"] = "dataacct.example.test"
    elif problem == "nested-share":
        defs[0]["properties"]["nfsAzureFile"]["shareName"] += "/subdir"
    elif problem == "missing-volume":
        t = template("absent")
    elif problem == "unknown-type":
        t["volumes"][0]["storageType"] = "Unknown"
    with pytest.raises(snap.GateError):
        snap.mounted_shares({"properties": {"template": t}}, defs)


@pytest.mark.parametrize("problem", ["wrong-app", "mixed-env", "stale-ready", "multiple-active", "stale-template", "missing-rights"])
def test_plan_preflights_all_targets_before_mutations(problem):
    w = World()
    if problem == "wrong-app":
        w.app["id"] += "wrong"
    elif problem == "mixed-env":
        w.app["managed"] = ENV_ID + "wrong"
    elif problem == "stale-ready":
        w.app["latest"] = "new"
    elif problem == "multiple-active":
        w.revisions.append(copy.deepcopy(w.revisions[0]))
    elif problem == "stale-template":
        w.revisions[0]["template"] = template("data")
    elif problem == "missing-rights":
        w.fail = ("show", "otheracct")
    with pytest.raises((snap.GateError, subprocess.CalledProcessError)):
        w.plan()
    assert not w.created


def test_management_plane_receipts_for_each_distinct_share(capsys):
    w = World()
    fingerprint, targets = w.plan()
    assert len(fingerprint) == 64
    assert targets == [(DATA_RG, "dataacct", "live"), (DATA_RG, "otheracct", "files")]
    snap.snapshot_all(SUB, targets, read=w)
    assert w.created == [("dataacct", "live"), ("otheracct", "files")]
    assert capsys.readouterr().out.count("verified") == 2


def test_second_snapshot_failure_does_not_report_completion_and_retry_is_fresh(capsys):
    w = World()
    _, targets = w.plan()
    w.fail = ("snapshot", "otheracct")
    with pytest.raises(subprocess.CalledProcessError):
        snap.snapshot_all(SUB, targets, read=w)
    assert w.created == [("dataacct", "live")]
    out = capsys.readouterr().out
    assert "1/2 verified" in out and "2/2 starting" in out and "2/2 verified" not in out
    w.fail = None  # operator verified the prior partial state before approving a fresh attempt
    _, fresh = w.plan()
    snap.snapshot_all(SUB, fresh, read=w)
    assert w.created == [("dataacct", "live"), ("dataacct", "live"), ("otheracct", "files")]


def test_receipt_failure_blocks_snapshot_gate():
    w = World()
    _, targets = w.plan()
    def missing(*args):
        if "--snapshot" in args:
            return {}
        return w(*args)
    with pytest.raises(snap.GateError, match="receipt"):
        snap.snapshot_all(SUB, targets, read=missing)
    assert len(w.created) == 1


def test_main_rejects_stale_approval_and_redacts_cli_error(monkeypatch, capsys):
    w = World()
    monkeypatch.setattr(snap, "az_json", w)
    argv = ["snapshot", "--subscription", SUB, "--resource-group", APP_RG, "--app", APP, "--storage-resource-group", DATA_RG]
    monkeypatch.setattr("sys.argv", [*argv, "--expected-plan", "stale"])
    assert snap.main() == 1 and not w.created
    fingerprint, _ = w.plan()
    w.fail = ("snapshot", "otheracct")
    monkeypatch.setattr("sys.argv", [*argv, "--expected-plan", fingerprint])
    assert snap.main() == 1
    output = capsys.readouterr()
    assert "No deployment was attempted" in output.err
    assert "private error" not in output.err and "otheracct" not in output.err
