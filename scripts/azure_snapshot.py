"""Resolve and snapshot only the actual mounted Azure Files shares, without keys."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys


class GateError(ValueError):
    """A public-safe gate failure; never include resource identifiers or CLI stderr."""


def require(ok, message):
    if not ok:
        raise GateError(message)


def arm_id(value, provider, kind):
    match = re.fullmatch(
        rf"/subscriptions/([^/]+)/resourceGroups/([^/]+)/providers/{provider}/{kind}/([^/]+)",
        value or "", re.IGNORECASE,
    )
    require(match, "Missing or invalid Azure resource identity.")
    return match.groups()


def _unique(rows, names, label):
    selected = {}
    for name in names:
        matches = [row for row in rows if row.get("name") == name]
        require(isinstance(name, str) and name and len(matches) == 1,
                f"Missing or ambiguous {label}.")
        selected[name] = matches[0]
    return selected


def _mounted(template, definitions):
    mounts = [mount.get("volumeName") for kind in ("containers", "initContainers")
              for container in template.get(kind) or []
              for mount in container.get("volumeMounts") or []]
    volumes = _unique(template.get("volumes") or [], mounts, "mounted volume")
    file_volumes = []
    for volume in volumes.values():
        storage_type = volume.get("storageType")
        if storage_type in ("EmptyDir", "Secret"):
            require(not volume.get("storageName"), "Conflicting ephemeral volume metadata.")
            continue
        require(storage_type in ("AzureFile", "NfsAzureFile"), "Unsupported mounted volume type.")
        file_volumes.append(volume)
    by_name = _unique(definitions, [v.get("storageName") for v in file_volumes], "storage definition")
    shares = {}
    for volume in file_volumes:
        definition = by_name[volume["storageName"]].get("properties") or {}
        smb, nfs = definition.get("azureFile"), definition.get("nfsAzureFile")
        require(bool(smb) != bool(nfs), "Missing or mixed storage protocol definition.")
        if volume["storageType"] == "AzureFile":
            require(smb, "Mounted SMB volume has a different storage protocol.")
            account, share = smb.get("accountName"), smb.get("shareName")
            protocol = "SMB"
        else:
            require(nfs, "Mounted NFS volume has a different storage protocol.")
            match = re.fullmatch(r"/([a-z0-9]{3,24})/([^/]+)", nfs.get("shareName") or "")
            require(match and (nfs.get("server") or "").lower() == match.group(1) + ".file.core.windows.net",
                    "Could not verify the mounted NFS account and share.")
            account, share = match.groups()
            protocol = "NFS"
        require(re.fullmatch(r"[a-z0-9]{3,24}", account or "") and
                re.fullmatch(r"[a-z0-9](?:[a-z0-9]|-(?=[a-z0-9])){1,61}[a-z0-9]", share or ""),
                "Invalid mounted Azure Files account or share name.")
        key = (account, share)
        require(shares.get(key, protocol) == protocol, "Mixed protocols for one mounted share.")
        shares[key] = protocol
    require(shares, "No mounted Azure file share was found; refusing to deploy.")
    return shares


def mounted_shares(app: dict, definitions: list[dict]) -> list[tuple[str, str]]:
    """Resolve unique account/share pairs; ignore only known ephemeral volumes."""
    return sorted(_mounted(app.get("properties", {}).get("template", {}), definitions))


def az_json(*args: str):
    result = subprocess.run(["az", *args, "--only-show-errors", "-o", "json"],
                            capture_output=True, text=True, check=True)
    return json.loads(result.stdout)


# Project only mount metadata; do not request secret values or share keys.
TEMPLATE = "{volumes:volumes,containers:containers[].{name:name,volumeMounts:volumeMounts},initContainers:initContainers[].{name:name,volumeMounts:volumeMounts}}"
APP_QUERY = ("{id:id,environment:properties.environmentId,managed:properties.managedEnvironmentId,"
             "latest:properties.latestRevisionName,ready:properties.latestReadyRevisionName,"
             "mode:properties.configuration.activeRevisionsMode,template:properties.template." + TEMPLATE + "}")
REVISION_QUERY = "[].{name:name,active:properties.active,template:properties.template." + TEMPLATE + "}"
DEFINITIONS_QUERY = ("[].{name:name,properties:{azureFile:properties.azureFile.{accountName:accountName,shareName:shareName},"
                     "nfsAzureFile:properties.nfsAzureFile.{server:server,shareName:shareName}}}")
SHARE_QUERY = "{id:id,protocol:enabledProtocols}"


def plan(subscription, resource_group, app, storage_group=None, environment=None, *, read=None):
    """Read every target, including the serving revision, before any snapshot."""
    read = az_json if read is None else read
    def az(*args):
        return read(*args, "--subscription", subscription)

    config = az("containerapp", "show", "-g", resource_group, "-n", app, "--query", APP_QUERY)
    sub, group, name = arm_id(config.get("id"), "Microsoft.App", "containerApps")
    require((sub.lower(), group.lower(), name.lower()) ==
            (subscription.lower(), resource_group.lower(), app.lower()), "App identity changed or did not match.")
    env_id = config.get("environment") or config.get("managed")
    require(not (config.get("environment") and config.get("managed")) or
            config["environment"].lower() == config["managed"].lower(), "Conflicting app environment identities.")
    env_sub, env_group, env_name = arm_id(env_id, "Microsoft.App", "managedEnvironments")
    require(env_sub.lower() == subscription.lower(), "App environment is in a different subscription.")
    require(not environment or environment.lower() == env_name.lower(), "App environment did not match selection.")
    require(config.get("mode") == "Single" and config.get("ready") and config.get("ready") == config.get("latest"),
            "App must have one stable ready revision before snapshot.")
    revisions = az("containerapp", "revision", "list", "-g", resource_group, "-n", app, "--query", REVISION_QUERY)
    active = [r for r in revisions if r.get("active") is True]
    require(len(active) == 1 and active[0].get("name") == config["ready"], "App has ambiguous or stale active revisions.")
    definitions = az("containerapp", "env", "storage", "list", "-g", env_group, "-n", env_name,
                     "--query", DEFINITIONS_QUERY)
    declared = _mounted(config.get("template") or {}, definitions)
    serving = _mounted(active[0].get("template") or {}, definitions)
    require(declared == serving and config.get("template") == active[0].get("template"),
            "App template and active revision mounts disagree.")
    targets = []
    for (account, share), protocol in sorted(serving.items()):
        group = storage_group or resource_group
        info = az("storage", "share-rm", "show", "-g", group, "--storage-account", account,
                  "--name", share, "--query", SHARE_QUERY)
        expected = (f"/subscriptions/{subscription}/resourceGroups/{group}/providers/Microsoft.Storage/"
                    f"storageAccounts/{account}/fileServices/default/shares/{share}")
        require((info.get("id") or "").lower() == expected.lower() and info.get("protocol") == protocol,
                "Mounted share identity or protocol could not be verified.")
        targets.append((group, account, share))
    # Fingerprint only in the operator session; never publish it as evidence.
    fingerprint = hashlib.sha256(json.dumps([config, active, targets, sorted(serving.items())],
                                             sort_keys=True).encode()).hexdigest()
    return fingerprint, targets


def snapshot_all(subscription, targets, *, read=None, emit=print):
    read = az_json if read is None else read
    for index, (group, account, share) in enumerate(targets, 1):
        emit(f"Snapshot gate: mounted share {index}/{len(targets)} starting.")
        args = ("-g", group, "--storage-account", account, "--name", share, "--subscription", subscription)
        result = read("storage", "share-rm", "snapshot", *args, "--query", "{snapshot:snapshotTime}")
        stamp = result.get("snapshot")
        require(isinstance(stamp, str) and bool(stamp), "Snapshot creation did not return a snapshot time.")
        receipt = read("storage", "share-rm", "show", *args, "--snapshot", stamp, "--query", "{snapshot:snapshotTime}")
        require(receipt.get("snapshot") == stamp, "Snapshot receipt could not be verified.")
        emit(f"Snapshot gate: mounted share {index}/{len(targets)} verified.")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--subscription", required=True)
    parser.add_argument("--resource-group", required=True)
    parser.add_argument("--app", required=True)
    parser.add_argument("--environment")
    parser.add_argument("--storage-resource-group")
    parser.add_argument("--plan-only", action="store_true")
    parser.add_argument("--expected-plan")
    args = parser.parse_args()
    try:
        settings = (args.subscription, args.resource_group, args.app, args.storage_resource_group, args.environment)
        fingerprint, targets = plan(*settings)
        if args.plan_only:
            print(fingerprint)
            return 0
        require(args.expected_plan == fingerprint, "Mounted data plan changed or was not approved.")
        snapshot_all(args.subscription, targets)
        require(plan(*settings)[0] == fingerprint, "Mounted data changed during snapshots; release blocked.")
    except (ValueError, KeyError, TypeError, AttributeError, subprocess.CalledProcessError, OSError, KeyboardInterrupt) as error:
        reason = str(error) if isinstance(error, GateError) else type(error).__name__
        print(f"Snapshot gate failed: {reason}. No deployment was attempted.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
