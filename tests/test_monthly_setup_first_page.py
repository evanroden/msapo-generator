"""Report setup is the editor's first page: Back/Next from the first screen."""
from app import memory
from test_monthly_report_start import designs_single_choice  # noqa: F401
from test_monthly_report_ui import monthly

TOKEN = "ab" * 16


def test_device_preparer_seeds_only_one_unambiguous_name(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    assert memory.remembered_device_report_preparer(TOKEN) == ""
    memory.record_report_preparer(TOKEN, "Synthetic Account", "site-a", "Synthetic  Preparer")
    memory.record_report_preparer(TOKEN, "Synthetic Account", "site-b", "Synthetic Preparer")
    assert memory.remembered_device_report_preparer(TOKEN) == "Synthetic Preparer"
    assert memory.remembered_device_report_preparer("cd" * 16) == ""
    memory.record_report_preparer(TOKEN, "Synthetic Account", "site-c", "Other Synthetic Person")
    # A shared browser seeds nothing rather than guessing who is typing.
    assert memory.remembered_device_report_preparer(TOKEN) == ""


def test_setup_page_has_next_and_it_opens_the_report(monkeypatch, tmp_path, designs_single_choice):
    monkeypatch.setenv("EPC_MONTHLY_PAGED_EDITOR", "1")
    monkeypatch.setattr(memory, "remembered_device_report_preparer", lambda token: "Synthetic Editor")
    app = monthly(monkeypatch, tmp_path, saved=False)
    nav = next(b for b in app.button if b.key == "monthly_setup_next")
    assert nav.disabled
    next(field for field in app.text_input if field.label == "Site name").set_value(
        "Synthetic Setup Site").run()
    assert not app.exception
    assert not any(b.label == "Start this report" for b in app.button)
    assert next(w for w in app.text_input if w.label == "Your name").value == "Synthetic Editor"
    top = next(b for b in app.button if b.key == "monthly_setup_next")
    assert not top.disabled
    top.click().run()
    assert not app.exception
    assert not any(b.key == "monthly_setup_next" for b in app.button)
    assert any((b.key or "").endswith("_editor_page_next_top") for b in app.button)
    assert next(w for w in app.text_input if w.label == "Prepared by").value == "Synthetic Editor"


def test_setup_files_and_copilot_answer_join_the_new_report(monkeypatch, tmp_path, designs_single_choice):
    from io import BytesIO

    import streamlit as st

    from app import monthly_report_setup_intake as intake

    monkeypatch.setenv("EPC_MONTHLY_PAGED_EDITOR", "1")
    monkeypatch.setattr(memory, "remembered_device_report_preparer", lambda token: "Synthetic Editor")
    note = b"09/14 Synthetic water treatment visit: conductivity within range at Synthetic Setup Site.\n"
    picked = BytesIO(note)
    picked.name, picked.size, picked.file_id = "synthetic-water-treatment.txt", len(note), "synthetic-1"
    real_upload = st.file_uploader
    monkeypatch.setattr(st, "file_uploader", lambda label, *a, **kw:
                        [picked] if label == intake.FILES_LABEL else real_upload(label, *a, **kw))
    app = monthly(monkeypatch, tmp_path, saved=False)
    next(field for field in app.text_input if field.label == "Site name").set_value(
        "Synthetic Setup Site").run()
    assert not app.exception
    assert any("supporting file(s) ready" in c.value for c in app.caption)
    answer = ("WORK COMPLETED\n"
              "09/15 Synthetic chiller inspection completed at Synthetic Setup Site [email: Synthetic visit, 09/15]\n")
    next(w for w in app.text_area if w.label == intake.PASTE_LABEL).set_value(answer).run()
    next(b for b in app.button if b.key == "monthly_setup_next").click().run()
    assert not app.exception
    evidence = next(v for k, v in app.session_state.filtered_state.items()
                    if k.startswith("report_guided_") and k.endswith("_evidence"))
    names = {content.source.filename for content in evidence}
    assert "synthetic-water-treatment.txt" in names
    assert "Pasted Copilot notes.txt" in names
    paste = next(v for k, v in app.session_state.filtered_state.items()
                 if k.startswith("report_guided_") and k.endswith("_copilot_paste"))
    assert paste.strip() == answer.strip()
    # Consumed once: a later rerun does not add the files a second time.
    app.run()
    evidence_again = next(v for k, v in app.session_state.filtered_state.items()
                          if k.startswith("report_guided_") and k.endswith("_evidence"))
    assert len(evidence_again) == len(evidence)
