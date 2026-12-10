"""#1418: project-scoped originals index and authorized rehydration.
404: Not Found
Oversized photo originals are kept content-addressed at root
originals/<digest>.orig. The index binds each original to the project and
normalized derivative that used it; only that project can read the bytes
back. Cross-project and foreign-hash reads are refused, and no arbitrary
root/hash lookup is exposed.
"""
import hashlib
import json

import pytest

from app import monthly_report_image_upload as images


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    return tmp_path


def _entry(store, name):
    path = store / "monthly_reports" / "originals" / "index" / (name + ".json")
    return json.loads(path.read_bytes())


RAW = b"original-photo-bytes" * 64
SHRUNK = b"normalized-derivative-bytes" * 32


def test_project_binding_recorded_and_rehydration_returns_the_original(store):
    name = images.keep_original(RAW, used=SHRUNK, contract="USH", key="unity")
    assert name == hashlib.sha256(RAW).hexdigest() + ".orig"
    entry = _entry(store, name)
    assert entry["projects"] == [
        {"contract": "USH", "key": "unity",
         "derivative": hashlib.sha256(SHRUNK).hexdigest(),
         "linked_at": entry["projects"][0]["linked_at"]}]
    assert images.rehydrate_original(name, contract="USH", key="unity") == RAW


def test_link_original_binds_project_and_derivative_after_write(store):
    name = images.keep_original(RAW, used=SHRUNK)
    assert images.link_original(name, contract="USH", key="unity", used=SHRUNK)
    assert images.rehydrate_original(name, contract="USH", key="unity",
                                     used=SHRUNK) == RAW


def test_link_original_is_idempotent(store):
    name = images.keep_original(RAW, used=SHRUNK)
    assert images.link_original(name, contract="USH", key="unity", used=SHRUNK)
    assert images.link_original(name, contract="USH", key="unity", used=SHRUNK)
    assert len(_entry(store, name)["projects"]) == 1


def test_cross_project_read_is_refused(store):
    name = images.keep_original(RAW, used=SHRUNK, contract="USH", key="unity")
    assert images.rehydrate_original(name, contract="OTHER", key="unity") is None
    assert images.rehydrate_original(name, contract="USH", key="other") is None


def test_foreign_hash_is_refused(store):
    foreign = hashlib.sha256(b"never-stored").hexdigest() + ".orig"
    assert images.rehydrate_original(foreign, contract="USH", key="unity") is None


def test_derivative_mismatch_is_refused(store):
    name = images.keep_original(RAW, used=SHRUNK, contract="USH", key="unity")
    other = b"a-different-normalized-copy"
    assert images.rehydrate_original(name, contract="USH", key="unity",
                                     used=other) is None
    assert images.rehydrate_original(name, contract="USH", key="unity",
                                     used=SHRUNK) == RAW


def test_tampered_entry_is_refused(store):
    name = images.keep_original(RAW, used=SHRUNK, contract="USH", key="unity")
    path = store / "monthly_reports" / "originals" / "index" / (name + ".json")
    path.write_bytes(json.dumps({
        "original": "forged.orig",
        "projects": [{"contract": "USH", "key": "unity"}]}).encode())
    assert images.rehydrate_original(name, contract="USH", key="unity") is None


def test_project_identity_is_required(store):
    name = images.keep_original(RAW, used=SHRUNK, contract="USH", key="unity")
    assert images.rehydrate_original(name, contract="", key="unity") is None
    assert images.rehydrate_original(name, contract="USH", key="") is None
    assert images.link_original(name, contract="", key="unity") is False


def test_link_refuses_unknown_original(store):
    foreign = hashlib.sha256(b"never-stored").hexdigest() + ".orig"
    assert images.link_original(foreign, contract="USH", key="unity") is False


def test_path_shaped_names_are_refused(store):
    assert images.rehydrate_original("../x.orig", contract="USH", key="unity") is None
    assert images.link_original("../x.orig", contract="USH", key="unity") is False
