"""Disposable cutover rehearsal: no live credentials, network or app data.

The workflow-shaped records exercise the storage transport, not the UI or
production fencing. The release operator must separately prove those gates.
"""
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import time

import pytest

CLI = Path(__file__).resolve().parents[1] / "scripts" / "migrate_data.py"
WORKFLOWS = ("monthly", "po", "expense")


def _run(*args, ok=True):
    result = subprocess.run([sys.executable, str(CLI), *map(str, args)],
                            capture_output=True, text=True, timeout=30)
    assert (result.returncode == 0) == ok, result.stdout + result.stderr
    return result


def _sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write(root, prefix):
    for flow in WORKFLOWS:
        folder = root / flow
        folder.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(folder / "saved.sqlite") as db:
            db.execute("CREATE TABLE IF NOT EXISTS saves(id TEXT PRIMARY KEY)")
            db.execute("INSERT INTO saves VALUES (?)", (prefix,))
        (folder / f"{prefix}.json").write_text(json.dumps({"save": prefix, "workflow": flow}))


def _read(root, expected):
    for flow in WORKFLOWS:
        folder = root / flow
        with sqlite3.connect((folder / "saved.sqlite").as_uri() + "?mode=ro", uri=True) as db:
            assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
            assert {row[0] for row in db.execute("SELECT id FROM saves")} == set(expected)
        assert {p.stem for p in folder.glob("*.json")} == set(expected)
        for label in expected:
            assert json.loads((folder / f"{label}.json").read_text()) == {"save": label, "workflow": flow}


def _archive(root, archive):
    _run("export", "--source", root, "--output", archive)
    assert Path(str(archive) + ".sha256").read_text().split()[0] == _sha(archive)
    _run("verify", "--archive", archive)
    with tarfile.open(archive, "r:gz") as tar:
        manifest = json.load(tar.extractfile("MANIFEST.json"))
    assert manifest["totals"]["files"] == len(manifest["files"])
    assert manifest["totals"]["databases"] == sum(f["kind"] == "sqlite" for f in manifest["files"])
    assert not any("removed during export" in s["reason"] for s in manifest["skipped"])
    return manifest, _sha(archive)


def _verified_transfer(source, received, expected_digest):
    shutil.copyfile(source, received)
    if _sha(received) != expected_digest:
        raise ValueError("transfer differs from approved frozen export")
    _run("verify", "--archive", received)


def _restore(archive, target, manifest, replace=False):
    args = ["restore", "--archive", archive, "--target", target]
    if replace:
        args.append("--replace-existing")
    _run(*args)
    for record in manifest["files"]:
        assert _sha(target / record["path"]) == record["sha256"]
    for link in manifest["links"]:
        assert os.path.samefile(target / link["path"], target / link["target"])


def test_freeze_transfer_restore_and_post_write_rollback(tmp_path):
    render, azure, isolated = (tmp_path / n for n in ("render", "azure", "isolated"))
    for root in (render, azure, isolated):
        root.mkdir()
    _write(render, "base")
    stale = tmp_path / "stale.tgz"
    _archive(render, stale)
    _write(render, "render-final")
    _write(azure, "base")
    _write(azure, "azure-before")
    original = render / "monthly" / "original.bin"
    original.write_bytes(b"synthetic original bytes")
    os.link(original, render / "monthly" / "original-link.bin")
    # Both writers now frozen by the test (no more calls to _write until open).
    # Preserve both stores before choosing the Render-authoritative data set.
    preserved = tmp_path / "azure-before.tgz"
    before_manifest, before_sha = _archive(azure, preserved)
    final = tmp_path / "render-final.tgz"
    manifest, digest = _archive(render, final)
    assert (manifest["totals"]["files"], manifest["totals"]["databases"], manifest["totals"]["links"]) == (10, 3, 1)
    received = tmp_path / "received.tgz"
    # A stale archive can pass internal verification; require expected outer SHA.
    _run("verify", "--archive", stale)
    with pytest.raises(ValueError, match="frozen export"):
        _verified_transfer(stale, received, digest)
    partial = tmp_path / "partial.tgz"
    partial.write_bytes(final.read_bytes()[:len(final.read_bytes()) // 2])
    with pytest.raises(ValueError, match="frozen export"):
        _verified_transfer(partial, received, digest)
    _run("restore", "--archive", partial, "--target", azure, "--replace-existing", ok=False)
    _read(azure, {"base", "azure-before"})
    _verified_transfer(final, received, digest)
    _run("restore", "--archive", received, "--target", azure, ok=False)
    _read(azure, {"base", "azure-before"})
    _restore(received, isolated, manifest)
    _read(isolated, {"base", "render-final"})
    # Synthetic owner decision: retain Azure-only edits separately, not discard.
    _restore(received, azure, manifest, replace=True)
    _read(azure, {"base", "render-final"})
    stashes = list(azure.glob(".pre-restore-*"))
    assert len(stashes) == 1
    _read(stashes[0], {"base", "azure-before"})
    assert _sha(preserved) == before_sha
    # Simulate sole Azure writer acknowledging new saves, then an incident.
    _write(azure, "azure-after")
    rollback_start = time.monotonic()
    # Both frozen again. Detect split-brain rather than blindly replacing.
    _read(render, {"base", "render-final"})
    _read(azure, {"base", "render-final", "azure-after"})
    # A code/image rollback cannot supply the missing Azure saves on Render.
    assert not (render / "monthly" / "azure-after.json").exists()
    back = tmp_path / "azure-back.tgz"
    back_manifest, back_sha = _archive(azure, back)
    returned = tmp_path / "returned.tgz"
    _verified_transfer(back, returned, back_sha)
    _restore(returned, render, back_manifest, replace=True)
    _read(render, {"base", "render-final", "azure-after"})
    _read(azure, {"base", "render-final", "azure-after"})
    assert _sha(final) == digest and _sha(preserved) == before_sha
    assert _sha(back) == back_sha
    # Prior Azure and Render data remain available in separately checked copies.
    recovered = tmp_path / "recovered-before"
    recovered.mkdir()
    _restore(preserved, recovered, before_manifest)
    _read(recovered, {"base", "azure-before"})
    assert len(list(render.glob(".pre-restore-*"))) >= 1
    print(f"Synthetic restore receipt: {manifest['totals']}; rollback elapsed {time.monotonic() - rollback_start:.3f}s; lost acknowledged saves=0")


def test_split_brain_preserves_both_branches_and_aborts_automatic_rollback(tmp_path):
    render, azure = (tmp_path / n for n in ("render", "azure"))
    for root in (render, azure):
        root.mkdir()
        _write(root, "base")
    # Deliberately inject the exact condition an exclusive writer fence must
    # prevent: both stores acknowledged new work after the shared base.
    _write(render, "render-unexpected")
    _write(azure, "azure-after")
    r_archive, a_archive = (tmp_path / n for n in ("render-conflict.tgz", "azure-conflict.tgz"))
    r_manifest, r_sha = _archive(render, r_archive)
    a_manifest, a_sha = _archive(azure, a_archive)
    # An automatic reverse replacement would lose the unexpected Render save.
    # The simulated gate therefore remains closed on both hosts; neither is
    # overwritten. This is not a generic application reconciliation algorithm.
    for flow in WORKFLOWS:
        r_saves = {p.stem for p in (render / flow).glob("*.json")}
        a_saves = {p.stem for p in (azure / flow).glob("*.json")}
        assert r_saves - a_saves == {"render-unexpected"}
        assert a_saves - r_saves == {"azure-after"}
    partial = tmp_path / "failed-return.tgz"
    partial.write_bytes(a_archive.read_bytes()[:len(a_archive.read_bytes()) // 2])
    with pytest.raises(ValueError, match="frozen export"):
        _verified_transfer(partial, tmp_path / "received.tgz", a_sha)
    _run("restore", "--archive", partial, "--target", render, "--replace-existing", ok=False)
    _read(render, {"base", "render-unexpected"})
    _read(azure, {"base", "azure-after"})
    # Both histories can be independently restored for a named data owner's
    # reconciliation. Neither a digest match nor an image rollback resolves it.
    for archive, manifest, digest, expected, name in (
        (r_archive, r_manifest, r_sha, {"base", "render-unexpected"}, "r-recovery"),
        (a_archive, a_manifest, a_sha, {"base", "azure-after"}, "a-recovery"),
    ):
        assert _sha(archive) == digest
        target = tmp_path / name
        target.mkdir()
        _restore(archive, target, manifest)
        _read(target, expected)
