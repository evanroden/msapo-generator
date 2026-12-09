"""Snapshot only Azure file shares mounted by a Container App before a release.

Azure Files NFS definitions use nfsAzureFile, not azureFile. Never inspect or
print storage account keys; management-plane snapshots work for both types.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys


def mounted_shares(app: dict, definitions: list[dict]) -> list[tuple[str, str]]:
    """Resolve mounted storage definitions to account/share pairs, or fail closed."""
    template = app.get("properties", {}).get("template", {})
    mounts = {
        mount.get("volumeName")
        for container in template.get("containers") or []
        for mount in container.get("volumeMounts") or []
    }
    all_volumes = template.get("volumes") or []
    if not mounts <= {volume.get("name") for volume in all_volumes}:
        raise ValueError("A mounted volume is missing from the app configuration.")
    volumes = [v for v in all_volumes if v.get("name") in mounts]
    by_name = {d.get("name"): d.get("properties", {}) for d in definitions}
    shares: set[tuple[str, str]] = set()
    for volume in volumes:
        if volume.get("storageType") not in ("AzureFile", "NfsAzureFile"):
            continue
        definition = by_name.get(volume.get("storageName"))
        if not definition:
            raise ValueError("A mounted Azure file storage definition is missing.")
        if volume["storageType"] == "AzureFile":
            item = definition.get("azureFile") or {}
            account, share = item.get("accountName"), item.get("shareName")
        else:
            item = definition.get("nfsAzureFile") or {}
            server, path = item.get("server", ""), item.get("shareName", "")
            match = re.fullmatch(r"/([a-z0-9]{3,24})/([^/]+)", path)
            if not match or not server.lower().startswith(match.group(1) + "."):
                raise ValueError("Could not verify the mounted NFS account and share.")
            account, share = match.groups()
        if not account or not share or "/" in share:
            raise ValueError("A mounted Azure file account or share is missing.")
        shares.add((account, share))
    if not shares:
        raise ValueError("No mounted Azure file share was found; refusing to deploy.")
    return sorted(shares)


def az_json(*args: str):
    result = subprocess.run(["az", *args, "-o", "json"], capture_output=True, text=True, check=True)
    return json.loads(result.stdout)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--resource-group", required=True)
    parser.add_argument("--app", required=True)
    parser.add_argument("--environment", required=True)
    parser.add_argument("--storage-resource-group", help="Defaults to the app resource group")
    args = parser.parse_args()
    try:
        # Restrict the query to volume metadata, so no environment or key values are read.
        app_template = az_json("containerapp", "show", "-g", args.resource_group, "-n", args.app,
                               "--query", "{properties:{template:properties.template.{volumes:volumes,containers:containers[].{volumeMounts:volumeMounts}}}}")
        definitions = az_json("containerapp", "env", "storage", "list", "-g", args.resource_group,
                              "-n", args.environment, "--query",
                              "[].{name:name,properties:{azureFile:properties.azureFile.{accountName:accountName,shareName:shareName},nfsAzureFile:properties.nfsAzureFile.{server:server,shareName:shareName}}}")
        for account, share in mounted_shares(app_template, definitions):
            result = az_json("storage", "share-rm", "snapshot", "-g",
                             args.storage_resource_group or args.resource_group,
                             "--storage-account", account, "--name", share,
                             "--query", "{snapshot:snapshotTime}")
            if not result.get("snapshot"):
                raise ValueError("Snapshot creation did not return a snapshot time.")
            print("Created a snapshot for a mounted data share.")
    except (ValueError, KeyError, TypeError, json.JSONDecodeError, subprocess.CalledProcessError) as error:
        print(f"Snapshot failed; no deployment was attempted: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
