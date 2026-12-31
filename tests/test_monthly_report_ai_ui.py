from concurrent.futures import Future

from app import monthly_report_ai_ui as ui
from app.monthly_report_checks import preflight
from test_monthly_report_ui import monthly, step
from test_monthly_report_upload_ui import upload, button, open_source_manager


def test_read_draft_review_preserves_existing_work_and_invalidates(
    monkeypatch, tmp_path
):
    def start(prepare, read):
        payload = prepare()
        future = Future()
        if "Extract up to 100" in payload[0]["text"]:
            future.set_result(
                {
                    "facts": [
                        {
                            "page": 1,
                            "kind": "action",
                            "text": "Inspected the synthetic pump.",
                            "quote": "Inspected the synthetic pump.",
                        }
                    ]
                }
            )
        else:
            import json

            value = json.loads(payload[0]["text"].split("\n")[-1])
            future.set_result(
                {
                    "paragraphs": [
                        {
                            "text": "Inspected the synthetic pump.",
                            "fact_ids": [value["facts"][0]["id"]],
                        }
                    ]
                }
            )
        return future

    monkeypatch.setattr(ui, "start_receipt", start)
    app = monthly(monkeypatch, tmp_path)
    step(app, 2)
    open_source_manager(app)
    upload(
        monkeypatch,
        "synthetic.txt",
        b"Service date: 2026-09-03\nInspected the synthetic pump.",
    )
    app.run()
    app.run()  # Upload performs the free native read.
    button(app, "Find work, findings and follow-ups").click().run()
    assert not app.exception
    button(app, "Use these facts").click().run()
    assert any(x.label == "Help write this summary" for x in app.expander)
    button(app, "Suggest wording / redraft").click().run()
    assert not app.exception
    assert not button(app, "Accept suggestion").disabled
    initial = next(w.value for w in app.text_area if w.label == "Activity summary")
    button(app, "Dismiss suggestion").click().run()
    assert not app.exception
    assert next(w.value for w in app.text_area if w.label == "Activity summary") == initial
    assert not any(b.label == "Accept suggestion" for b in app.button)
    button(app, "Suggest wording / redraft").click().run()
    assert not app.exception
    assert not button(app, "Accept suggestion").disabled
    button(app, "Accept suggestion").click().run()
    assert not app.exception
    # A saved source-linked AI claim exposes its quotation and original hash
    # in the existing native linked-wording correction UI.
    assert any("original SHA-256" in c.value and "Inspected the synthetic pump." in c.value
               for c in app.caption)
    key = next(
        k
        for k, v in app.session_state.filtered_state.items()
        if k.startswith("report_guided_")
        and k.endswith("_draft")
        and hasattr(v, "sources")
    )
    text = next(
        b.text for b in app.session_state[key].blocks if b.key == "activity_summary"
    )
    assert (
        "Synthetic initial activity." in text
        and "Inspected the synthetic pump." in text
    )
    key = next(
        k
        for k, v in app.session_state.filtered_state.items()
        if k.startswith("report_guided_")
        and k.endswith("_draft")
        and hasattr(v, "sources")
    )
    assert not any(c.code == "ai_evidence" for c in preflight(app.session_state[key]))
    next(w for w in app.text_area if w.label == "Findings").set_value(
        "Corrected finding."
    ).run()
    assert any(
        c.code in ("ai_evidence", "review") for c in preflight(app.session_state[key])
    )
    next(w for w in app.text_area if w.label == "Report paragraph 1").set_value(
        "Inspected 800 synthetic pumps."
    ).run()
    assert any(c.code == "ai_number" for c in preflight(app.session_state[key]))


def test_copilot_originals_and_unmatched_lines_are_retained(tmp_path, monkeypatch):
    from app import monthly_report_library as library
    from app.monthly_report_model import ReportPeriod
    from app.monthly_report_sources import source_bytes
    from app.contracts import RRH_CONTRACT

    app = monthly(monkeypatch, tmp_path)
    step(app, 2)
    notes = "Chatty introduction\n1. WORK COMPLETED\n09/03 Inspected a synthetic pump [email from vendor, 09/03]\nTraining was delivered [meeting, 09/03]\n09/04 Checked the seal [email from vendor, 09/04]\n4. QUOTES\n09/04 Price $50 [email from vendor, 09/04]"
    next(w for w in app.text_area if w.label == "Paste Copilot's response").set_value(
        notes
    ).run()
    assert any("1 priced lines" in w.value for w in app.caption)
    button(app, "Use these notes as evidence").click().run()
    assert not app.exception
    key = next(
        k
        for k, v in app.session_state.filtered_state.items()
        if k.startswith("report_guided_")
        and k.endswith("_draft")
        and hasattr(v, "sources")
    )
    source = app.session_state[key].sources[0]
    assert len(source.facts) == 3
    assert [fact.kind for fact in source.facts] == ["action", "action", "action"]
    assert source.facts[1].text == "Training was delivered"
    assert source_bytes(app.session_state[key].profile, source).decode() == notes
    next(w for w in app.text_input if w.label == "Prepared by").set_value(
        "Synthetic Editor"
    ).run()
    button(app, "Save shared version").click().run()
    saved = library.load_snapshot(
        RRH_CONTRACT, "synthetic-guided", ReportPeriod(2026, 9)
    )
    assert saved.draft.sources[0].facts == source.facts
    assert source_bytes(saved.draft.profile, saved.draft.sources[0]).decode() == notes


def test_free_form_pasted_notes_can_be_read_by_the_document_reader(tmp_path, monkeypatch):
    # An evidence pack written from another prompt matches no template line
    # (#1780 items 11-15). With the reader on, it can still become evidence.
    from app import monthly_report_ai as ai
    from app.monthly_report_sources import source_bytes

    monkeypatch.setattr(ai, "configured", lambda: True)
    app = monthly(monkeypatch, tmp_path)
    step(app, 2)
    notes = "Synthetic evidence pack\nSteam plant\n    •    Ordered gasket kits for the synthetic boiler.\n"
    next(w for w in app.text_area if w.label == "Paste Copilot's response").set_value(notes).run()
    assert any("0 usable lines" in w.value for w in app.caption)
    button(app, "Read these notes with the document reader").click().run()
    assert not app.exception
    key = next(k for k, v in app.session_state.filtered_state.items()
               if k.startswith("report_guided_") and k.endswith("_draft") and hasattr(v, "sources"))
    source = next(s for s in app.session_state[key].sources if s.filename == "Pasted notes.txt")
    assert source.page_texts == (notes,) and not source.facts
    assert source_bytes(app.session_state[key].profile, source).decode() == notes
    assert any(b.label == "Find work, findings and follow-ups" for b in app.button)


def test_free_form_notes_offer_no_reader_when_it_is_off(tmp_path, monkeypatch):
    from app import monthly_report_ai as ai

    monkeypatch.setattr(ai, "configured", lambda: False)
    app = monthly(monkeypatch, tmp_path)
    step(app, 2)
    next(w for w in app.text_area if w.label == "Paste Copilot's response").set_value(
        "Synthetic evidence pack\nOrdered gasket kits.").run()
    assert not any(b.label == "Read these notes with the document reader" for b in app.button)
