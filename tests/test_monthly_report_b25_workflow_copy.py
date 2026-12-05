"""B25: one ordinary source card, with truthful identity through replacement.

The AppTest uploader seam supplies invented DOCX bytes; this is not a
native browser gesture or served acceptance. Parsing and saving are real.
"""
from app import monthly_report_library as library
from app.monthly_report_model import ReportPeriod, synthetic_profiles
from app.monthly_report_ui_text import literal
from test_monthly_report_start_import import report_file, save_start
from test_monthly_report_starting_import_failure_ui import _start


def assert_no_saved_import(profile):
    # A fresh profile has no manifest. imported_original requires an existing
    # manifest and deliberately raises LibraryError if it cannot read one.
    # Check both the durable head and immutable originals without suppressing
    # storage errors or creating a profile merely to make the assertion work.
    directory = library._profile_path(profile.contract, profile.key)
    assert not (directory / "manifest.json").exists()
    assert not list((directory / "imports").glob("*.docx"))


def loaded_card(app, *, checked):
    assert not app.exception
    labels = [node.value for node in app.markdown
              if node.value.startswith("**Loaded file:** ")]
    assert labels == ["**Loaded file:** " + literal("synthetic-starting.docx")]
    captions = [node.value for node in app.caption]
    site = literal(synthetic_profiles()[0].facilities[0].title)
    source = ("Recognized source sites: " + site + " · Source month: "
              + literal("2026-09") if checked else
              "Recognized source sites: Not checked yet · Source month: Not checked yet")
    assert captions.count(source) == 1
    target = ("Target sites: " + site + " · Target month: "
              + literal(ReportPeriod(2026, 9).label))
    assert captions.count(target) == 1
    assert sum(b.label == "Clear pending starting report" for b in app.button) == 1
    assert sum(e.label == "Starting report options" for e in app.expander) == 1


def test_loaded_card_rejection_and_replacement_keep_source_and_target_truthful(
        monkeypatch, tmp_path):
    first = report_file(tmp_path, activity=("September 2026 first invented inspection.",))
    first_bytes = first.read_bytes()
    second_dir = tmp_path / "second"
    second_dir.mkdir()
    second = report_file(second_dir, activity=("September 2026 second invented inspection.",))
    second_bytes = second.read_bytes()
    supplied = {"raw": first_bytes}
    app = _start(monkeypatch, tmp_path, supplied)
    loaded_card(app, checked=True)
    assert not next(b for b in app.button if b.label == "Continue to this month’s updates").disabled
    profile = synthetic_profiles()[0]
    assert_no_saved_import(profile)

    stage_key = next(k for k in app.session_state.filtered_state if k.endswith("_stage"))
    prior_stage = app.session_state[stage_key]
    assert prior_stage[1].read_bytes() == first_bytes

    supplied["raw"] = b"not a Word package"
    app.run()
    loaded_card(app, checked=False)
    assert any("newly selected file has not been analyzed" in n.value for n in app.info)
    assert not any(b.label == "Continue to this month’s updates" for b in app.button)
    assert_no_saved_import(profile)
    assert app.session_state[stage_key] == prior_stage
    assert prior_stage[1].read_bytes() == first_bytes

    supplied["raw"] = second_bytes
    app.run()
    loaded_card(app, checked=True)
    assert not any(b.label == "Retry report analysis" for b in app.button)
    assert not next(b for b in app.button if b.label == "Continue to this month’s updates").disabled
    app.run()
    loaded_card(app, checked=True)
    draft = save_start(app)
    # Monthly activity prose starts fresh; the replacement source's
    # standing content and original retention are the behaviors here.
    assert not any("second invented inspection" in b.text for b in draft.blocks)
    assert not any("first invented inspection" in b.text for b in draft.blocks)
    assert library.imported_original(draft.profile.contract, draft.profile.key).read_bytes() == second_bytes
    assert first.read_bytes() == first_bytes and second.read_bytes() == second_bytes


def test_clear_pending_card_removes_only_unsaved_review(monkeypatch, tmp_path):
    path = report_file(tmp_path, activity=("September 2026 invented maintenance.",))
    raw = path.read_bytes()
    supplied = {"raw": raw}
    app = _start(monkeypatch, tmp_path, supplied)
    loaded_card(app, checked=True)
    profile = synthetic_profiles()[0]
    stage_key = next(k for k in app.session_state.filtered_state if k.endswith("_stage"))
    staged_path = app.session_state[stage_key][1]
    assert staged_path.read_bytes() == raw
    assert any("Clear only the pending file review. Saved reports, original files and report history stay unchanged."
               == n.value for n in app.caption)
    # The real callback rotates the uploader identity. AppTest's uploader
    # seam must reflect the newly empty native picker on this rerun.
    supplied["raw"] = None
    next(b for b in app.button if b.label == "Clear pending starting report").click().run()
    assert not app.exception
    assert stage_key not in app.session_state.filtered_state
    assert not staged_path.exists()
    assert not any(n.value.startswith("**Loaded file:** ") for n in app.markdown)
    assert not any(b.label == "Continue to this month’s updates" for b in app.button)
    assert_no_saved_import(profile)
    assert path.read_bytes() == raw
    supplied["raw"] = raw
    app.run()
    loaded_card(app, checked=True)
    assert not next(b for b in app.button if b.label == "Continue to this month’s updates").disabled
