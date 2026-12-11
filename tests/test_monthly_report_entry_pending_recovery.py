"""Primary Starting Report picker: staging outcomes always surface (#471 S1.4).

Served evidence (2026-12-08): a 42 MiB DOCX through the first-use picker
finished with no review and no rejection, while the alternate picker
surfaced both. The first-use staging shared its script run with the full
editor render and kept its result only in session state, so a run that did
not complete discarded the upload silently. These tests drive the real
staged upload/ZIP parsing at a size crossing the 32 MiB artwork-view budget
(the served file's regime) and assert the review or the named rejection
surfaces across the staging run boundary and across session loss.
"""
from io import BytesIO
import hashlib
import os
import zipfile

import pytest

from streamlit.testing.v1 import AppTest

from app import monthly_report_entry_pending as pending
from app import monthly_report_entry_upload as entry
from app import monthly_report_import_ui as import_ui
from test_monthly_report_start_import import report_file

TOKEN = "81818181818181818181818181818181"

APP = """
import streamlit as st
from app.monthly_report_entry_upload import render_first_upload
from app.monthly_report_section_ui import render_section_setup
from app.monthly_report_model import ReportPeriod, synthetic_profiles
from app.monthly_report_ui import _field
profile = synthetic_profiles()[0]
upload, stage, contracts = render_first_upload(
    _field, (profile.contract,), "81818181818181818181818181818181")
st.session_state["entry_stage_present"] = stage is not None
if stage is not None:
    render_section_setup(profile.contract, ReportPeriod(2026, 9), "QA Operator", _field,
                         identity=profile, entry_upload=upload, entry_stage=stage,
                         entry_active=True)
"""


def _uploaded(raw, name="synthetic-start.docx"):
    stream = BytesIO(raw)
    stream.name, stream.size = name, len(raw)
    return stream


def _large_docx(tmp_path):
    """A supported DOCX above the 32 MiB artwork-view budget, like the
    served 42 MiB file: real sections and a real picture, plus one large
    stored media member."""
    source = report_file(tmp_path, photo=True)
    target = tmp_path / "synthetic-large.docx"
    with zipfile.ZipFile(source) as archive:
        parts = {name: archive.read(name) for name in archive.namelist()}
    source.unlink()
    with zipfile.ZipFile(target, "w", zipfile.ZIP_STORED) as archive:
        for name, data in parts.items():
            archive.writestr(name, data)
        archive.writestr("word/media/padding.png", os.urandom(33 * 1024 * 1024))
    raw = target.read_bytes()
    target.unlink()
    return raw


def _over_budget_docx(tmp_path):
    """A small DOCX whose contents expand past the 512 MiB parsing limit."""
    source = report_file(tmp_path)
    target = tmp_path / "synthetic-over-budget.docx"
    with zipfile.ZipFile(source) as archive:
        parts = {name: archive.read(name) for name in archive.namelist()}
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as archive:
        for name, data in parts.items():
            archive.writestr(name, data)
        archive.writestr("word/media/padding.png", b"\x00" * (520 * 1024 * 1024))
    return target.read_bytes()


def _app(monkeypatch, tmp_path, supplied, stage_calls=None):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "runtime"))
    monkeypatch.setattr(entry.st, "file_uploader",
                        lambda *a, **k: supplied["upload"])
    if stage_calls is not None:
        native_stage = import_ui._stage

        def counted_stage(upload, **kwargs):
            stage_calls.append(upload.getvalue())
            return native_stage(upload, **kwargs)

        monkeypatch.setattr(entry, "_stage", counted_stage)
    app = AppTest.from_string(APP, default_timeout=120)
    app.run()
    assert not app.exception
    return app


def _review_surfaced(app):
    return (app.session_state["entry_stage_present"]
            and any("Loaded file" in node.value for node in app.markdown)
            and any(b.label == "Continue to this month’s updates" for b in app.button))


def test_large_entry_upload_review_survives_session_loss(monkeypatch, tmp_path):
    raw = _large_docx(tmp_path)
    assert len(raw) > 32 * 1024 * 1024
    stage_calls = []
    supplied = {"upload": _uploaded(raw, "synthetic-large.docx")}
    app = _app(monkeypatch, tmp_path, supplied, stage_calls)
    assert _review_surfaced(app)
    assert stage_calls == [raw]
    record = pending.read_pending(TOKEN)
    assert record and record["digest"] == hashlib.sha256(raw).hexdigest()
    assert record["filename"] == "synthetic-large.docx"

    # A fresh session (lost run/process) with no widget bytes re-offers the
    # same review from the durable record instead of an empty picker.
    supplied["upload"] = None
    recovered = _app(monkeypatch, tmp_path, supplied, stage_calls)
    assert _review_surfaced(recovered)
    assert stage_calls == [raw], "Recovery re-inspects the staged original; it does not restage an upload."
    assert any("Recovered your unfinished starting-report review" in node.value
               for node in recovered.caption)
    assert any("Loaded file" in node.value and "synthetic" in node.value
               for node in recovered.markdown)


def test_entry_staging_ends_its_run_before_downstream_render(monkeypatch, tmp_path):
    raw = _large_docx(tmp_path)
    supplied = {"upload": _uploaded(raw, "synthetic-large.docx")}
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "runtime"))
    monkeypatch.setattr(entry.st, "file_uploader", lambda *a, **k: supplied["upload"])
    stage_calls = []
    native_stage = import_ui._stage

    def counted_stage(upload, **kwargs):
        stage_calls.append(upload.getvalue())
        return native_stage(upload, **kwargs)

    monkeypatch.setattr(entry, "_stage", counted_stage)
    app = AppTest.from_string("""
import streamlit as st
from app.monthly_report_entry_upload import render_first_upload
from app.monthly_report_model import synthetic_profiles
from app.monthly_report_ui import _field
passes = st.session_state.setdefault("passes", [])
passes.append(len(passes) + 1)
profile = synthetic_profiles()[0]
upload, stage, contracts = render_first_upload(
    _field, (profile.contract,), "81818181818181818181818181818181")
st.session_state.setdefault("downstream", []).append(
    (passes[-1], stage is not None))
""", default_timeout=120)
    app.run()
    assert not app.exception
    # The staging pass never reaches downstream rendering; the review pass
    # starts with the stage already committed, like the alternate picker.
    assert app.session_state["downstream"] == [(2, True)]
    assert stage_calls == [raw]


def test_over_budget_entry_rejection_surfaces_and_survives_session_loss(monkeypatch, tmp_path):
    raw = _over_budget_docx(tmp_path)
    supplied = {"upload": _uploaded(raw, "synthetic-over-budget.docx")}
    app = _app(monkeypatch, tmp_path, supplied)
    warnings = [node.value for node in app.warning if "512 MiB" in node.value]
    assert len(warnings) == 1
    assert "original file and existing report were not changed" in warnings[0]
    assert any(b.label == "Retry report analysis" for b in app.button)
    assert not app.session_state["entry_stage_present"]

    # Session loss must not turn the named rejection into silence.
    supplied["upload"] = None
    recovered = _app(monkeypatch, tmp_path, supplied)
    warnings = [node.value for node in recovered.warning if "512 MiB" in node.value]
    assert len(warnings) == 1
    assert any(b.label == "Dismiss this rejection" for b in recovered.button)
    next(b for b in recovered.button if b.label == "Dismiss this rejection").click().run()
    assert not recovered.exception
    assert not any("512 MiB" in node.value for node in recovered.warning)
    assert pending.read_pending(TOKEN) is None


def test_deliberate_picker_clear_retires_pending_review(monkeypatch, tmp_path):
    raw = _large_docx(tmp_path)
    supplied = {"upload": _uploaded(raw, "synthetic-large.docx")}
    app = _app(monkeypatch, tmp_path, supplied)
    assert _review_surfaced(app)
    supplied["upload"] = None
    app.session_state[entry.ENTRY_CHANGED] = True
    app.run()
    assert not app.exception
    assert not app.session_state["entry_stage_present"]
    assert pending.read_pending(TOKEN) is None
    # And it does not resurrect on the next session.
    recovered = _app(monkeypatch, tmp_path, supplied)
    assert not recovered.session_state["entry_stage_present"]


def test_valid_large_picture_preview_renders_and_invalid_bytes_are_named(monkeypatch, tmp_path):
    from app.monthly_report_import import inspect_docx, read_import_image

    valid = report_file(tmp_path, photo=True)
    inspection = inspect_docx(valid)
    picture = next(item for item in inspection.items if item.kind == "image")
    preview = read_import_image(valid, picture, preview=True)
    assert preview.data[:8] == b"\x89PNG\r\n\x1a\n"

    # The served fixture's members are random bytes with image names: the
    # preview failure is the invalid bytes, surfaced by name in the review.
    damaged_dir = tmp_path / "damaged"
    damaged_dir.mkdir()
    damaged = report_file(damaged_dir, photo=True)
    with zipfile.ZipFile(damaged) as archive:
        parts = {name: archive.read(name) for name in archive.namelist()}
    media = next(name for name in parts if name.startswith("word/media/"))
    parts[media] = os.urandom(len(parts[media]))
    with zipfile.ZipFile(damaged, "w") as archive:
        for name, data in parts.items():
            archive.writestr(name, data)
    inspection = inspect_docx(damaged)
    picture = next(item for item in inspection.items if item.kind == "image")
    try:
        read_import_image(damaged, picture, preview=True)
    except (ValueError, OSError):
        pass
    else:
        raise AssertionError("Invalid image bytes must not produce a preview.")

    supplied = {"upload": _uploaded(damaged.read_bytes(), "synthetic-damaged.docx")}
    app = _app(monkeypatch, tmp_path, supplied)
    assert _review_surfaced(app)
    surfaced = [node.value for node in (*app.caption, *app.warning)]
    assert any("could not be displayed" in value for value in surfaced)


def _variant_docx(tmp_path, name, padding):
    source = report_file(tmp_path)
    with zipfile.ZipFile(source) as archive:
        parts = {member: archive.read(member) for member in archive.namelist()}
    source.unlink()
    target = tmp_path / name
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        for member, data in parts.items():
            archive.writestr(member, data)
        archive.writestr("customXml/padding.bin", padding)
    raw = target.read_bytes()
    target.unlink()
    return raw


def test_replacing_a_staged_upload_keeps_the_new_original_and_its_recovery(monkeypatch, tmp_path):
    """Codex P1 on #1364: a replacement under the same browser token must not
    be deleted when the prior stage is retired."""
    first = _variant_docx(tmp_path, "first.docx", b"first")
    second = _variant_docx(tmp_path, "second.docx", b"second")
    assert first != second
    supplied = {"upload": _uploaded(first, "first.docx")}
    app = _app(monkeypatch, tmp_path, supplied)
    assert _review_surfaced(app)
    old_stage = app.session_state[entry.ENTRY_STAGE]
    old_path = old_stage[1]

    supplied["upload"] = _uploaded(second, "second.docx")
    app.run()
    assert not app.exception
    assert _review_surfaced(app)
    stage = app.session_state[entry.ENTRY_STAGE]
    assert stage[1].is_file(), "The replacement's staged original must survive retiring the prior stage."
    assert hashlib.sha256(stage[1].read_bytes()).hexdigest() == hashlib.sha256(second).hexdigest()
    assert not old_path.exists(), "The prior stage is retired after the replacement is installed."
    record = pending.read_pending(TOKEN)
    assert record and record["digest"] == hashlib.sha256(second).hexdigest()
    assert pending.pending_source(TOKEN, record) == stage[1]

    # Session loss after a replacement re-offers the replacement's review.
    supplied["upload"] = None
    recovered = _app(monkeypatch, tmp_path, supplied)
    assert _review_surfaced(recovered)
    assert recovered.session_state[entry.ENTRY_STAGE][2].sha256 == hashlib.sha256(second).hexdigest()


def test_rejected_replacement_is_not_bypassed_when_the_uploader_loses_its_bytes(monkeypatch, tmp_path):
    """Codex P2 on #1364: a staged report followed by a rejected replacement
    must not re-offer the earlier report under the replacement's name."""
    first = _variant_docx(tmp_path, "first.docx", b"first")
    supplied = {"upload": _uploaded(first, "first.docx")}
    app = _app(monkeypatch, tmp_path, supplied)
    assert _review_surfaced(app)

    supplied["upload"] = _uploaded(_over_budget_docx(tmp_path), "rejected.docx")
    app.run()
    assert not app.exception
    assert any("512 MiB" in node.value for node in app.warning)

    # The uploader loses its bytes without a deliberate clear.
    supplied["upload"] = None
    app.run()
    assert not app.exception
    assert not app.session_state["entry_stage_present"]
    assert any("512 MiB" in node.value for node in app.warning)
    assert not any("Loaded file" in node.value for node in app.markdown)

    # Dismissing the rejection retires the earlier stage with the record.
    next(b for b in app.button if b.label == "Dismiss this rejection").click().run()
    assert not app.exception
    assert not app.session_state["entry_stage_present"]
    assert entry.ENTRY_STAGE not in app.session_state
    assert pending.read_pending(TOKEN) is None


def test_successful_import_retires_the_pending_record(monkeypatch, tmp_path):
    """Codex P2 on #1364: after the staged source is committed, a fresh
    session must not try to recover it."""
    raw = _variant_docx(tmp_path, "first.docx", b"first")
    supplied = {"upload": _uploaded(raw, "first.docx")}
    app = _app(monkeypatch, tmp_path, supplied)
    assert _review_surfaced(app)
    assert pending.pending_exists(TOKEN)
    next(b for b in app.button if b.label == "Continue to this month’s updates").click().run()
    assert not app.exception
    assert app.session_state["report_entry_committed_digest"] == hashlib.sha256(raw).hexdigest()
    assert not pending.pending_exists(TOKEN)

    supplied["upload"] = None
    fresh = _app(monkeypatch, tmp_path, supplied)
    assert not fresh.session_state["entry_stage_present"]
    assert not any("could not be recovered" in node.value for node in fresh.warning)


def test_concurrent_pending_writes_each_use_their_own_temporary_file(monkeypatch, tmp_path):
    """Codex P2 on #1364: two tabs writing the record at once must not
    collide on one temporary file."""
    import threading

    directory = tmp_path / "pending"
    directory.mkdir()
    errors = []
    barrier = threading.Barrier(2)

    def write(n):
        barrier.wait()
        try:
            for i in range(200):
                pending._write_record(directory, {"writer": n, "i": i})
        except Exception as exc:  # pragma: no cover - the failure being tested
            errors.append(exc)

    threads = [threading.Thread(target=write, args=(n,)) for n in (1, 2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    assert sorted(p.name for p in directory.iterdir()) == ["pending.json"]


def test_reselecting_the_retained_report_replaces_the_durable_rejection(monkeypatch, tmp_path):
    """Codex P2 on #1364: staging A, rejecting B, then choosing A again must
    leave A's review as the durable record, not B's rejection."""
    first = _variant_docx(tmp_path, "first.docx", b"first")
    supplied = {"upload": _uploaded(first, "first.docx")}
    app = _app(monkeypatch, tmp_path, supplied)
    assert _review_surfaced(app)

    supplied["upload"] = _uploaded(_over_budget_docx(tmp_path), "rejected.docx")
    app.run()
    assert pending.read_pending(TOKEN)["notice"]

    supplied["upload"] = _uploaded(first, "first.docx")
    app.run()
    assert not app.exception
    assert _review_surfaced(app)
    record = pending.read_pending(TOKEN)
    assert record["digest"] == hashlib.sha256(first).hexdigest()
    assert record["notice"] is None and record["filename"] == "first.docx"
    assert pending.pending_source(TOKEN, record).read_bytes() == first

    # A fresh session recovers A's review, never B's rejection.
    supplied["upload"] = None
    fresh = _app(monkeypatch, tmp_path, supplied)
    assert not fresh.exception
    assert fresh.session_state["entry_stage_present"]
    assert not any("512 MiB" in node.value for node in fresh.warning)


def test_retirement_never_deletes_a_record_published_after_its_read(monkeypatch, tmp_path):
    """Codex P2 on #1364: another tab's newer record, written between the
    retirement's read and its delete, must survive."""
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(pending, "enabled", lambda token: True)
    stage = pending.stage_directory(TOKEN)
    source = stage / "source.docx"
    source.write_bytes(b"old")
    pending.record_staged(TOKEN, digest="a" * 64, filename="old.docx", source=source)

    original_read = pending.read_pending
    published = []

    def racing_read(token):
        record = original_read(token)
        if not published:
            import threading
            # The other tab tries to publish while the retirement holds the
            # lock; it can only finish after the retirement completes.
            writer = threading.Thread(target=pending.record_rejected, args=(token,),
                kwargs=dict(digest="b" * 64, filename="new.docx", notice="Synthetic rejection."))
            writer.start()
            writer.join(timeout=0.3)
            published.append(writer)
        return record

    monkeypatch.setattr(pending, "read_pending", racing_read)
    pending.retire_committed(TOKEN, "a" * 64, source)
    published[0].join(timeout=5)
    monkeypatch.setattr(pending, "read_pending", original_read)
    record = pending.read_pending(TOKEN)
    assert record is not None and record["digest"] == "b" * 64


def test_clearing_one_tabs_upload_keeps_another_tabs_newer_stage(monkeypatch, tmp_path):
    """Codex P2 on #1364: two tabs share the browser token. Clearing tab A's
    older upload retires only A's stage, never tab B's newer review."""
    first = _variant_docx(tmp_path, "first.docx", b"first")
    second = _variant_docx(tmp_path, "second.docx", b"second")
    supplied = {"upload": _uploaded(first, "first.docx")}
    tab_a = _app(monkeypatch, tmp_path, supplied)
    assert _review_surfaced(tab_a)
    stage_a = tab_a.session_state[entry.ENTRY_STAGE][1]

    supplied["upload"] = _uploaded(second, "second.docx")
    tab_b = _app(monkeypatch, tmp_path, supplied)
    assert _review_surfaced(tab_b)
    stage_b = tab_b.session_state[entry.ENTRY_STAGE][1]
    assert stage_a.parent != stage_b.parent

    supplied["upload"] = None
    tab_a.session_state[entry.ENTRY_CHANGED] = True
    tab_a.run()
    assert not tab_a.exception
    assert not tab_a.session_state["entry_stage_present"]
    assert not stage_a.exists()
    assert stage_b.read_bytes() == second
    record = pending.read_pending(TOKEN)
    assert record["digest"] == hashlib.sha256(second).hexdigest()
    assert pending.pending_source(TOKEN, record) == stage_b

    # Removing through the explicit control is scoped the same way.
    supplied["upload"] = _uploaded(first, "first.docx")
    tab_a.run()
    assert _review_surfaced(tab_a)
    stage_a = tab_a.session_state[entry.ENTRY_STAGE][1]
    # A re-staged after B, so A owns the record; B's stage stays intact.
    assert stage_b.read_bytes() == second
    with monkeypatch.context() as patch:
        patch.setattr(entry.st, "session_state", {entry.ENTRY_STAGE: tab_a.session_state[entry.ENTRY_STAGE],
                                                  entry.ENTRY_TOKEN: TOKEN})
        entry.remove_entry_upload()
    assert not stage_a.exists()
    assert stage_b.read_bytes() == second


def test_equal_bytes_staged_in_two_tabs_are_owned_by_their_stage(monkeypatch, tmp_path):
    """MSAPO 02 retest on #1364: a digest alone is not ownership. Tab A and
    tab B stage identical bytes; retiring A, even as unrecoverable, leaves
    B's record and B's original."""
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(pending, "enabled", lambda token: True)
    digest = "c" * 64
    sources = []
    for name in ("a.docx", "b.docx"):
        stage = pending.stage_directory(TOKEN)
        (stage / "source.docx").write_bytes(b"same bytes")
        sources.append(stage / "source.docx")
    pending.record_staged(TOKEN, digest=digest, filename="a.docx", source=sources[0])
    pending.record_staged(TOKEN, digest=digest, filename="b.docx", source=sources[1])

    pending.retire_record(TOKEN, digest, source=sources[0])
    pending.retire_record(TOKEN, digest, source=sources[0], stage=True)
    pending.retire_committed(TOKEN, digest, sources[0])
    record = pending.read_pending(TOKEN)
    assert record["filename"] == "b.docx"
    assert pending.pending_source(TOKEN, record) == sources[1]
    assert sources[1].read_bytes() == b"same bytes"

    pending.retire_record(TOKEN, digest, source=sources[1], stage=True)
    assert pending.read_pending(TOKEN) is None
    assert not sources[1].parent.exists()


def test_equal_bytes_rejected_in_two_tabs_are_owned_by_their_attempt(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(pending, "enabled", lambda token: True)
    digest = "d" * 64
    first = pending.record_rejected(TOKEN, digest=digest, filename="x.docx", notice="Synthetic.")
    second = pending.record_rejected(TOKEN, digest=digest, filename="x.docx", notice="Synthetic.")
    assert first and second and first != second
    pending.retire_record(TOKEN, digest, attempt=first)
    assert pending.read_pending(TOKEN)["attempt"] == second
    pending.retire_record(TOKEN, digest, attempt=second)
    assert pending.read_pending(TOKEN) is None


def test_failed_publication_keeps_the_earlier_review_and_names_a_retry(monkeypatch, tmp_path):
    """MSAPO 02 retest on #1364: a publication failure after staging B never
    leaves this session on B while the durable record still names A."""
    first = _variant_docx(tmp_path, "first.docx", b"first")
    second = _variant_docx(tmp_path, "second.docx", b"second")
    supplied = {"upload": _uploaded(first, "first.docx")}
    app = _app(monkeypatch, tmp_path, supplied)
    assert _review_surfaced(app)
    stage_a = app.session_state[entry.ENTRY_STAGE][1]
    stages_before = set(stage_a.parent.parent.glob("stage-*"))

    def failing_replace(*args, **kwargs):
        raise OSError("synthetic publication failure")

    monkeypatch.setattr(pending.os, "replace", failing_replace)
    supplied["upload"] = _uploaded(second, "second.docx")
    app.run()
    assert not app.exception
    assert any(entry.PUBLISH_FAILED == node.value for node in app.warning)
    assert any(b.label == "Retry report analysis" for b in app.button)
    assert app.session_state[entry.ENTRY_STAGE][1] == stage_a
    assert stage_a.read_bytes() == first
    record = pending.read_pending(TOKEN)
    assert record["digest"] == hashlib.sha256(first).hexdigest()
    assert pending.pending_source(TOKEN, record) == stage_a
    # B's stage was retired, and no temporary record files were left.
    assert set(stage_a.parent.parent.glob("stage-*")) == stages_before
    assert not list(stage_a.parent.parent.glob("*.tmp"))


def test_recovering_tab_reviews_its_own_copy_of_the_staged_original(monkeypatch, tmp_path):
    """Codex P2 on #1364: a second tab recovering the first tab's pending
    upload must not share its stage directory, so retiring either review
    never deletes the other's original."""
    first = _variant_docx(tmp_path, "first.docx", b"first")
    supplied = {"upload": _uploaded(first, "first.docx")}
    tab_a = _app(monkeypatch, tmp_path, supplied)
    assert _review_surfaced(tab_a)
    stage_a = tab_a.session_state[entry.ENTRY_STAGE][1]

    supplied["upload"] = None
    tab_b = _app(monkeypatch, tmp_path, supplied)
    assert _review_surfaced(tab_b)
    stage_b = tab_b.session_state[entry.ENTRY_STAGE][1]
    assert stage_b.parent != stage_a.parent and stage_b.read_bytes() == first
    record = pending.read_pending(TOKEN)
    assert pending.pending_source(TOKEN, record) == stage_b

    # Tab A clears its upload: tab B's copy and its record stay.
    tab_a.session_state[entry.ENTRY_CHANGED] = True
    tab_a.run()
    assert not tab_a.exception and not stage_a.exists()
    assert stage_b.read_bytes() == first
    assert pending.pending_source(TOKEN, pending.read_pending(TOKEN)) == stage_b
    tab_b.run()
    assert not tab_b.exception and _review_surfaced(tab_b)

    # Tab B removes its upload: the record goes with it.
    with monkeypatch.context() as patch:
        patch.setattr(entry.st, "session_state", {
            entry.ENTRY_STAGE: tab_b.session_state[entry.ENTRY_STAGE], entry.ENTRY_TOKEN: TOKEN})
        entry.remove_entry_upload()
    assert not stage_b.exists() and pending.read_pending(TOKEN) is None


def test_recovery_sweeps_only_week_old_unreferenced_stages(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(pending, "enabled", lambda token: True)
    stage = pending.stage_directory(TOKEN)
    (stage / "source.docx").write_bytes(b"original")
    pending.record_staged(TOKEN, digest="e" * 64, filename="a.docx", source=stage / "source.docx")
    abandoned, recent = pending.stage_directory(TOKEN), pending.stage_directory(TOKEN)
    old = __import__("time").time() - 8 * 24 * 3600
    os.utime(abandoned, (old, old))
    os.utime(stage, (old, old))  # referenced by the record until re-pointed
    copy = pending.adopt_copy(TOKEN, pending.read_pending(TOKEN))
    assert copy.read_bytes() == b"original"
    assert pending.pending_source(TOKEN, pending.read_pending(TOKEN)) == copy
    assert not abandoned.exists() and recent.exists()


def test_durable_record_is_published_before_the_heavy_read(monkeypatch, tmp_path):
    """Served 2026-12-09: the staging run died during the heavy read (a
    restart mid-inspection), before any durable record existed, so the
    upload vanished silently. The record must be published before the
    read, and the next session must recover the review from it."""
    raw = _large_docx(tmp_path)
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "runtime"))
    supplied = {"upload": _uploaded(raw)}
    monkeypatch.setattr(entry.st, "file_uploader",
                        lambda *a, **k: supplied["upload"])

    from app import monthly_report_import as importer
    real_inspect = importer.inspect_docx
    published_before_read = []

    def checking_inspect(path):
        # The durable record must already exist when the heavy read runs:
        # a run lost from here on still leaves a recoverable upload.
        record = pending.read_pending(TOKEN)
        published_before_read.append(
            record is not None and record["notice"] is None
            and record["digest"] == hashlib.sha256(raw).hexdigest())
        return real_inspect(path)

    monkeypatch.setattr(importer, "inspect_docx", checking_inspect)
    app = AppTest.from_string(APP, default_timeout=120)
    app.run()
    assert not app.exception
    assert published_before_read == [True]
    assert _review_surfaced(app)


def test_recovered_over_budget_upload_becomes_the_named_rejection(monkeypatch, tmp_path):
    """A staged original whose inspection rejects it (expansion past the
    limit) must recover as the durable named rejection, not vanish."""
    raw = _over_budget_docx(tmp_path)
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "runtime"))
    monkeypatch.setattr(entry.st, "file_uploader", lambda *a, **k: None)
    directory = pending.stage_directory(TOKEN)
    source = directory / "source.docx"
    source.write_bytes(raw)
    pending.record_staged(TOKEN, digest=hashlib.sha256(raw).hexdigest(),
                          filename="synthetic-start.docx", source=source)

    app = AppTest.from_string(APP, default_timeout=120)
    app.run()
    assert not app.exception
    assert not app.session_state["entry_stage_present"]
    record = pending.read_pending(TOKEN)
    assert record is not None and record["notice"]
    assert "limit" in record["notice"]
    assert any(record["notice"] in warning.value for warning in app.warning)


def _independent_stage(raw, name):
    stage = pending.stage_directory(TOKEN)
    path = stage / "source.docx"
    path.write_bytes(raw)
    pending.record_staged(TOKEN, digest=hashlib.sha256(raw).hexdigest(),
                          filename=name, source=path)
    return path


def _rejecting_start(monkeypatch, tmp_path, recover, replacement):
    from app import monthly_report_import as importer
    raw = report_file(tmp_path).read_bytes()
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "runtime"))
    if recover:
        _independent_stage(raw, "older.docx")
    seen = []

    def inspect(path):
        if not seen:
            seen.append(path)
            if replacement:
                # Same bytes in a separately owned stage are still a newer upload.
                seen.append(_independent_stage(raw, "newer.docx"))
        raise ValueError("Synthetic older report cannot be read.")

    monkeypatch.setattr(importer, "inspect_docx", inspect)
    return {"upload": None if recover else _uploaded(raw, "older.docx")}, seen, raw


@pytest.mark.parametrize("recover", [False, True], ids=["first-picker", "recovered"])
def test_stale_inspection_rejection_leaves_newer_stage(monkeypatch, tmp_path, recover):
    supplied, seen, raw = _rejecting_start(monkeypatch, tmp_path, recover, replacement=True)
    app = _app(monkeypatch, tmp_path, supplied)
    assert not app.session_state["entry_stage_present"]
    old, newer = seen
    record = pending.read_pending(TOKEN)
    assert record["filename"] == "newer.docx"
    assert pending.pending_source(TOKEN, record) == newer
    assert newer.read_bytes() == raw
    assert not old.exists()
    assert app.session_state[entry.ENTRY_FILENAME] == "older.docx"
    notice = app.session_state["report_entry_failed_notice"]
    assert notice and any(w.value == notice for w in app.warning)
    monkeypatch.undo()
    supplied["upload"] = None
    recovered = _app(monkeypatch, tmp_path, supplied)
    assert _review_surfaced(recovered)
    assert recovered.session_state[entry.ENTRY_FILENAME] == "newer.docx"


@pytest.mark.parametrize("recover", [False, True], ids=["first-picker", "recovered"])
def test_failed_rejection_publication_keeps_owned_stage_bytes(monkeypatch, tmp_path, recover):
    supplied, seen, raw = _rejecting_start(monkeypatch, tmp_path, recover, replacement=False)
    write = pending._write_record

    def fail_rejection(directory, record):
        if record.get("notice"):
            [original] = seen
            assert original.is_file(), "Durable pointer would be broken before publication"
            raise OSError("synthetic publication interruption")
        return write(directory, record)

    monkeypatch.setattr(pending, "_write_record", fail_rejection)
    app = _app(monkeypatch, tmp_path, supplied)
    assert not app.session_state["entry_stage_present"]
    record = pending.read_pending(TOKEN)
    [original] = seen
    assert pending.pending_source(TOKEN, record) == original
    assert original.read_bytes() == raw


def test_prestage_rejection_preserves_newer_tab(monkeypatch, tmp_path):
    raw = report_file(tmp_path).read_bytes()
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "runtime"))
    newer = []

    def reject_before_publication(upload, **kwargs):
        newer.append(_independent_stage(raw, "newer.docx"))
        raise ValueError("Synthetic stage refused before publication.")

    monkeypatch.setattr(entry, "_stage", reject_before_publication)
    app = _app(monkeypatch, tmp_path, {"upload": _uploaded(raw, "older.docx")})
    assert not app.session_state["entry_stage_present"]
    [replacement] = newer
    record = pending.read_pending(TOKEN)
    assert record["filename"] == "newer.docx"
    assert pending.pending_source(TOKEN, record) == replacement
    assert replacement.read_bytes() == raw


def _stage_over_budget(monkeypatch, tmp_path):
    raw = _over_budget_docx(tmp_path)
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "runtime"))
    monkeypatch.setattr(entry.st, "file_uploader", lambda *a, **k: None)
    directory = pending.stage_directory(TOKEN)
    source = directory / "source.docx"
    source.write_bytes(raw)
    pending.record_staged(TOKEN, digest=hashlib.sha256(raw).hexdigest(),
                          filename="synthetic-start.docx", source=source)
    return raw, directory


def test_failed_rejection_publication_keeps_referenced_stage(monkeypatch, tmp_path):
    """Codex P2 on #1439: when publishing the recovery rejection fails, the
    staged bytes stay only while the record still references them, so a
    later session can retry; a superseded copy is dropped, not orphaned."""
    raw, directory = _stage_over_budget(monkeypatch, tmp_path)

    def failing_publish(*args, **kwargs):
        raise OSError("disk unavailable")

    monkeypatch.setattr(pending, "record_rejected", failing_publish)
    app = AppTest.from_string(APP, default_timeout=120)
    app.run()
    assert not app.exception
    record = pending.read_pending(TOKEN)
    assert record is not None and record["notice"] is None
    kept = pending.pending_source(TOKEN, record)
    assert kept is not None and kept.is_file()


def test_failed_rejection_publication_drops_superseded_stage(monkeypatch, tmp_path):
    raw, directory = _stage_over_budget(monkeypatch, tmp_path)
    real_record_staged = pending.record_staged

    def superseding_publish(token, **kwargs):
        # Another tab publishes its own stage, then this publication fails.
        other = pending.stage_directory(token)
        other_source = other / "source.docx"
        other_source.write_bytes(raw)
        real_record_staged(token, digest=hashlib.sha256(raw).hexdigest(),
                           filename="other-tab.docx", source=other_source)
        raise OSError("disk unavailable")

    monkeypatch.setattr(pending, "record_rejected", superseding_publish)
    app = AppTest.from_string(APP, default_timeout=120)
    app.run()
    assert not app.exception
    record = pending.read_pending(TOKEN)
    assert record is not None and record["filename"] == "other-tab.docx"
    stages = {p.name for p in pending.pending_directory(TOKEN).glob("stage-*")}
    # The original stage (another tab may own it) and the superseding
    # tab's stage remain; this attempt's adopted copy was dropped.
    assert stages == {directory.name, pending.Path(record["source"]).parent.name}


def test_reclaim_removes_unreferenced_stages_and_keeps_referenced(tmp_path, monkeypatch):
    from app import monthly_report_entry_pending as pending
    from app import monthly_report_library as library
    monkeypatch.setattr(library, "_root", lambda: tmp_path)
    token_dir = tmp_path / "imports" / "entry-pending-abc"
    kept = token_dir / ("stage-" + "a" * 32)
    orphan = token_dir / ("stage-" + "b" * 32)
    kept.mkdir(parents=True)
    orphan.mkdir(parents=True)
    (kept / "source.docx").write_bytes(b"kept")
    (orphan / "source.docx").write_bytes(b"orphan")
    (token_dir / "pending.json").write_text(
        '{"source": "stage-' + "a" * 32 + '/source.docx"}')
    assert pending.reclaim_unreferenced_stages() == 1
    assert kept.exists() and not orphan.exists()


def test_reclaim_keeps_young_stages_when_record_unreadable(tmp_path, monkeypatch):
    from app import monthly_report_entry_pending as pending
    from app import monthly_report_library as library
    monkeypatch.setattr(library, "_root", lambda: tmp_path)
    token_dir = tmp_path / "imports" / "entry-pending-def"
    young = token_dir / ("stage-" + "c" * 32)
    young.mkdir(parents=True)
    (token_dir / "pending.json").write_text("not json")
    assert pending.reclaim_unreferenced_stages() == 0
    assert young.exists()
