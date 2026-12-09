"""The release snapshot must cover the app's actual data, without keys."""
import pytest

from scripts import azure_snapshot
from scripts.azure_snapshot import mounted_shares


def app(*volumes, mounts=None):
    return {"properties": {"template": {"volumes": list(volumes), "containers": [
        {"volumeMounts": [{"volumeName": v} for v in (mounts or [])]}
    ]}}}


def test_nfs_mount_is_selected_not_unmounted_backup():
    config = app({"name": "data", "storageName": "data", "storageType": "NfsAzureFile"},
                 mounts=["data"])
    definitions = [
        {"name": "backup", "properties": {"azureFile": {"accountName": "backupacct", "shareName": "archive"}}},
        {"name": "data", "properties": {"nfsAzureFile": {"server": "dataacct.file.core.windows.net", "shareName": "/dataacct/live"}}},
    ]
    assert mounted_shares(config, definitions) == [("dataacct", "live")]


def test_smb_mount_is_selected_and_deduplicated():
    config = app({"name": "one", "storageName": "same", "storageType": "AzureFile"},
                 {"name": "two", "storageName": "same", "storageType": "AzureFile"},
                 mounts=["one", "two"])
    definitions = [{"name": "same", "properties": {"azureFile": {"accountName": "dataacct", "shareName": "live"}}}]
    assert mounted_shares(config, definitions) == [("dataacct", "live")]


@pytest.mark.parametrize("definition", [None, {"nfsAzureFile": {"server": "other.file.core.windows.net", "shareName": "/dataacct/live"}},
                                        {"nfsAzureFile": {"server": "dataacct.file.core.windows.net", "shareName": "/dataacct/live/subdir"}}])
def test_unresolvable_mount_fails_closed(definition):
    config = app({"name": "data", "storageName": "data", "storageType": "NfsAzureFile"}, mounts=["data"])
    definitions = [] if definition is None else [{"name": "data", "properties": definition}]
    with pytest.raises(ValueError):
        mounted_shares(config, definitions)


def test_no_file_mount_fails_closed():
    with pytest.raises(ValueError):
        mounted_shares(app({"name": "tmp", "storageType": "EmptyDir"}, mounts=["tmp"]), [])


def test_snapshot_uses_management_plane_and_only_the_mounted_share(monkeypatch):
    config = app({"name": "data", "storageName": "data", "storageType": "NfsAzureFile"}, mounts=["data"])
    definitions = [{"name": "data", "properties": {"nfsAzureFile": {"server": "dataacct.file.core.windows.net", "shareName": "/dataacct/live"}}}]
    calls = []

    def fake_az(*args):
        calls.append(args)
        if args[:2] == ("containerapp", "show"):
            return config
        if args[:4] == ("containerapp", "env", "storage", "list"):
            return definitions
        return {"snapshot": "2026-01-01T00:00:00Z"}

    monkeypatch.setattr(azure_snapshot, "az_json", fake_az)
    monkeypatch.setattr("sys.argv", ["snapshot", "--resource-group", "group", "--app", "app", "--environment", "env"])
    assert azure_snapshot.main() == 0
    assert calls[-1][:3] == ("storage", "share-rm", "snapshot")
    assert "dataacct" in calls[-1] and "live" in calls[-1]
    assert all("key" not in part for call in calls for part in call)


def test_missing_snapshot_time_stops_release(monkeypatch):
    config = app({"name": "data", "storageName": "data", "storageType": "AzureFile"}, mounts=["data"])
    definitions = [{"name": "data", "properties": {"azureFile": {"accountName": "dataacct", "shareName": "live"}}}]
    outputs = iter([config, definitions, {}])
    monkeypatch.setattr(azure_snapshot, "az_json", lambda *args: next(outputs))
    monkeypatch.setattr("sys.argv", ["snapshot", "--resource-group", "group", "--app", "app", "--environment", "env"])
    assert azure_snapshot.main() == 1
