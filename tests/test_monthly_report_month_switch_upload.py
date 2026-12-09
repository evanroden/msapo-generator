"""A returning editor can upload to a new month without reviving the prior submission."""
from dataclasses import replace
from hashlib import sha256

from streamlit.testing.v1 import AppTest

from app import memory, monthly_report_guided as guided, monthly_report_library as library, web_ui
from app.contracts import RRH_CONTRACT
from app.monthly_report_model import ReportPeriod, default_sections, synthetic_profiles
from test_monthly_report_ui import ROOT


def test_immediate_upload_belongs_only_to_new_month(monkeypatch, tmp_path):
    token = "b" * 32
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(web_ui, "device_token", lambda cookies: token)
    from app import monthly_report_section_preview_ui
    monkeypatch.setattr(monthly_report_section_preview_ui, "render_section_preview", lambda *a, **kw: None)
    profile = replace(synthetic_profiles()[0], contract=RRH_CONTRACT, key="synthetic-month-switch",
                      excluded_sections=tuple(s.key for s in default_sections()
                                              if s.key not in {"activity", "scorecards"}))
    library.save_profile(profile, expected_revision=0, actor="Synthetic previous author", confirmed=True)
    october = ReportPeriod(2026, 10)
    prior = guided._initial_draft(library.load_profile(profile.contract, profile.key),
                                  october, "Synthetic previous author")
    facts = {"activity_summary": "The pump was repaired in October 2026.",
             "utility_analysis": "October 2026 electricity use was 100 MWh."}
    prior = replace(prior, blocks=tuple(
        replace(b, source="This month", text=facts[b.key]) if b.key in facts else b for b in prior.blocks))
    library.save_snapshot(prior, expected_revision=0, entered_editor=prior.prepared_by)
    memory.record_report_preferences(token, profile.contract, profile.key)
    memory.record_report_period(token, profile.contract, profile.key, october.key)
    memory.record_report_preparer(token, profile.contract, profile.key, "Synthetic returning editor")
    memory.record_report_preparer(token, profile.contract, "another-site", "Other site preparer")

    app = AppTest.from_file(ROOT / "run_web.py", default_timeout=30).run()
    app.segmented_control[0].set_value("Monthly report").run()

    def working(month):
        prefix = "report_guided_" + guided._signature((profile.contract, profile.key, month.key))
        return app.session_state[prefix + "_draft"]

    def text(draft, key):
        return next(b.text for b in draft.blocks if b.key == key)

    assert not app.exception
    assert {k: text(working(october), k) for k in facts} == facts
    raw = b"Work order,Finished,Facility,Type\n001,2026-11-02,Synthetic site,PM\n"
    # The upload and month selection may arrive in the same widget packet.
    # This picker still belongs to October; a visible retry prevents a silent
    # loss without attaching bytes to either submission on guessed intent.
    old_picker = next(w for w in app.file_uploader if w.label == "Add source files")
    old_picker.upload("synthetic-november.csv", raw, "text/csv")
    app.selectbox("report_period").set_value((2026, 11)).run()
    assert not app.exception
    assert any("add the file again" in w.value.lower() for w in app.info)
    assert not working(ReportPeriod(2026, 11)).sources
    picker = next(w for w in app.file_uploader if w.label == "Add source files")
    picker.upload("synthetic-november.csv", raw, "text/csv").run()
    assert not app.exception
    november = ReportPeriod(2026, 11)
    digest = sha256(raw).hexdigest()
    assert [s.sha256 for s in working(november).sources] == [digest]
    assert not any("add the file again" in w.value.lower() for w in app.info)
    assert working(november).prepared_by == "Synthetic returning editor"
    assert {k: text(working(november), k) for k in facts} == dict.fromkeys(facts, "")
    app.run()
    assert [s.sha256 for s in working(november).sources] == [digest]
    app.selectbox("report_period").set_value((2026, 10)).run()
    assert not app.exception
    assert not working(october).sources
    assert {k: text(working(october), k) for k in facts} == facts
    assert library.load_snapshot(profile.contract, profile.key, october).draft == prior
