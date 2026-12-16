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
    assert any(c.value == "1 supporting file ready." for c in app.caption)
    assert not any("Accepted:" in c.value for c in app.caption)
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


def test_first_use_upload_suggestions_are_visible_and_editable_without_a_click(
        monkeypatch, tmp_path, designs_single_choice):
    from types import SimpleNamespace

    from app import monthly_report_entry_upload as entry
    from app import monthly_report_section_ui as sections
    from app import monthly_report_start_import as imports
    from app import monthly_report_start_ui as start
    from app import monthly_report_library as library
    from app.contracts import RRH_CONTRACT

    sites = start.site_choices(RRH_CONTRACT, ())
    assert sites
    monkeypatch.setattr(entry, "entry_surface_needed", lambda *args: True)
    monkeypatch.setattr(entry, "render_first_upload", lambda *args: (
        None, (None, None, SimpleNamespace(sha256="f" * 64)), (RRH_CONTRACT,)))
    monkeypatch.setattr(imports, "source_sites", lambda *args: sites[:1])
    # This test is about setup's presentation. Import confirmation and
    # source-scope guards are covered through the real review in other tests.
    monkeypatch.setattr(sections, "render_section_setup", lambda *a, **kw: False)
    app = monthly(monkeypatch, tmp_path, saved=False)
    chooser = next(d for d in app.expander if d.label == "Change report sites")
    assert chooser.proto.expanded
    site = next(field for field in chooser.checkbox if field.label == sites[0].title)
    assert site.value
    assert library.list_profiles(RRH_CONTRACT) == ()
    site.uncheck().run()
    assert not app.exception
    assert not app.checkbox(site.key).value
    assert library.list_profiles(RRH_CONTRACT) == ()


def test_setup_keeps_file_errors_visible_and_folds_only_routine_receipts(monkeypatch):
    from io import BytesIO

    import streamlit as st
    from streamlit.testing.v1 import AppTest

    from app import monthly_report_streamed_upload as streamed

    picked = BytesIO(b"x")
    picked.name, picked.size, picked.file_id = "stub.txt", 1, "synthetic"
    monkeypatch.setattr(st, "file_uploader", lambda *a, **kw: [picked])
    monkeypatch.setattr(streamed, "ingest_uploaded_selection", lambda *a, **kw: (
        ("staged",), (), (("accepted.txt", "accepted", "Accepted accepted.txt."),
                        ("duplicate.txt", "duplicate", "Duplicate skipped: duplicate.txt."),
                        ("bad.txt", "rejected", "Choose a readable file: bad.txt."))))
    app = AppTest.from_string("""
from app.monthly_report_model import ReportPeriod, synthetic_profiles
from app.monthly_report_setup_intake import render
render(synthetic_profiles()[0], ReportPeriod(2026, 9))
""").run()
    assert not app.exception
    assert [item.value for item in app.error] == ["Choose a readable file: bad.txt."]
    details = next(item for item in app.expander if item.label == "Restored or duplicate files")
    assert not details.proto.expanded
    assert [item.value for item in details.caption] == ["Duplicate skipped: duplicate.txt."]
    assert not any("Accepted accepted.txt." in item.value for item in app.caption)
    assert any(item.value == "1 supporting file kept; some items need attention." for item in app.caption)


def test_supporting_files_are_available_while_word_review_blocks_start(
        monkeypatch, tmp_path, designs_single_choice):
    from app import monthly_report_library as library
    from app import monthly_report_section_ui as sections
    from app import monthly_report_setup_intake as intake
    from app.contracts import RRH_CONTRACT

    monkeypatch.setenv("EPC_MONTHLY_PAGED_EDITOR", "1")
    review = {"needed": True}
    monkeypatch.setattr(sections, "render_section_setup", lambda *a, **kw: review["needed"])
    app = monthly(monkeypatch, tmp_path, saved=False)
    next(field for field in app.text_input if field.label == "Site name").set_value(
        "Synthetic Setup Site").run()
    assert not app.exception
    assert next(b for b in app.button if b.key == "monthly_setup_next").disabled
    files = next(w for w in app.get("file_uploader") if w.label == intake.FILES_LABEL)
    answer = next(w for w in app.text_area if w.label == intake.PASTE_LABEL)
    answer.set_value("09/15 Synthetic activity pending review.").run()
    assert library.list_profiles(RRH_CONTRACT) == ()
    review["needed"] = False
    app.run()
    assert not app.exception
    assert app.text_area(answer.key).value == "09/15 Synthetic activity pending review."
    assert next(w for w in app.get("file_uploader") if w.label == intake.FILES_LABEL).key == files.key


def test_setup_reports_attachment_that_could_not_be_read(monkeypatch, tmp_path):
    from email.message import EmailMessage
    from io import BytesIO
    import streamlit as st
    from streamlit.testing.v1 import AppTest
    from app import monthly_report_setup_intake as intake

    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    email = EmailMessage()
    email['Subject'] = 'Synthetic inspection'
    email.set_content('Synthetic source message.')
    email.add_attachment(b'unsupported synthetic attachment', maintype='application',
                         subtype='octet-stream', filename='attachment.bin')
    raw = email.as_bytes()
    picked = BytesIO(raw)
    picked.name, picked.size, picked.file_id = 'synthetic.eml', len(raw), 'email-1'
    monkeypatch.setattr(st, 'file_uploader', lambda *args, **kwargs: [picked])
    app = AppTest.from_string('''
from app.monthly_report_model import ReportPeriod, synthetic_profiles
from app.monthly_report_setup_intake import render
render(synthetic_profiles()[0], ReportPeriod(2026, 9))
''').run()
    assert not app.exception
    warnings = [item.value for item in app.warning]
    assert any('attachment.bin' in warning and 'attachment' in warning for warning in warnings)
    assert any('separate' in warning for warning in warnings)
    assert any('need attention' in item.value for item in app.caption)
    app.run()
    assert any('attachment.bin' in item.value for item in app.warning)


def test_setup_keeps_completed_files_when_a_later_file_interrupts(monkeypatch, tmp_path):
    from io import BytesIO
    import streamlit as st
    from streamlit.testing.v1 import AppTest
    from app import monthly_report_setup_intake as intake
    from app.monthly_report_model import ReportPeriod, synthetic_profiles

    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    class InterruptedUpload(BytesIO):
        broken = True
        reads = 0
        def read(self, *args):
            self.reads += 1
            if self.broken:
                raise RuntimeError('Synthetic interrupted upload')
            return super().read(*args)
    first_raw = b'Synthetic completed inspection.'
    first = BytesIO(first_raw)
    first.name, first.size, first.file_id = 'first.txt', len(first_raw), 'file-1'
    second_raw = b'Synthetic completed service.'
    second = InterruptedUpload(second_raw)
    second.name, second.size, second.file_id = 'second.txt', len(second_raw), 'file-2'
    monkeypatch.setattr(st, 'file_uploader', lambda *args, **kwargs: [first, second])
    app = AppTest.from_string('''
from app.monthly_report_model import ReportPeriod, synthetic_profiles
from app.monthly_report_setup_intake import render
render(synthetic_profiles()[0], ReportPeriod(2026, 9))
''').run()
    assert not app.exception
    assert any('Reading was interrupted' in item.value for item in app.error)
    key = intake._scope(synthetic_profiles()[0], ReportPeriod(2026, 9)) + '_contents'
    assert [item.source.filename for item in app.session_state[key]] == ['first.txt']
    reads = second.reads
    next(field for field in app.text_area if field.label == intake.PASTE_LABEL).set_value(
        'Synthetic note while file needs attention.').run()
    assert not app.exception and second.reads == reads
    assert any('Reading was interrupted' in item.value for item in app.error)
    second.broken = False
    next(button for button in app.button if button.label == 'Retry reading files').click().run()
    assert not app.exception
    assert [item.source.filename for item in app.session_state[key]] == ['first.txt', 'second.txt']
    assert not any('Reading was interrupted' in item.value for item in app.error)
    assert next(field for field in app.text_area if field.label == intake.PASTE_LABEL).value == (
        'Synthetic note while file needs attention.')


def test_setup_surfaces_forwarded_email_that_was_retained_without_extraction(monkeypatch, tmp_path):
    from email.message import EmailMessage
    from io import BytesIO
    import streamlit as st
    from streamlit.testing.v1 import AppTest

    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    nested = EmailMessage()
    nested['Subject'] = 'Synthetic forwarded message'
    nested.set_content('Synthetic nested text')
    nested.add_attachment(b'Synthetic attachment', maintype='text', subtype='plain', filename='inner.txt')
    email = EmailMessage()
    email['Subject'] = 'Synthetic outer message'
    email.set_content('Synthetic outer text')
    email.add_attachment(nested, subtype='rfc822', filename='forwarded.eml')
    raw = email.as_bytes()
    picked = BytesIO(raw)
    picked.name, picked.size, picked.file_id = 'outer.eml', len(raw), 'outer-1'
    monkeypatch.setattr(st, 'file_uploader', lambda *args, **kwargs: [picked])
    app = AppTest.from_string('''
from app.monthly_report_model import ReportPeriod, synthetic_profiles
from app.monthly_report_setup_intake import render
render(synthetic_profiles()[0], ReportPeriod(2026, 9))
''').run()
    assert not app.exception
    assert any('Nested email retained' in warning.value and 'separately' in warning.value
               for warning in app.warning)
    assert any('need attention' in caption.value for caption in app.caption)


def test_interrupted_new_selection_does_not_show_previous_file_error(monkeypatch, tmp_path):
    from io import BytesIO
    import streamlit as st
    from streamlit.testing.v1 import AppTest

    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    bad = BytesIO(b'not a PDF')
    bad.name, bad.size, bad.file_id = 'old-broken.pdf', 9, 'old'
    class InterruptedUpload(BytesIO):
        def read(self, *args):
            raise RuntimeError('Synthetic interruption')
    current = InterruptedUpload(b'new synthetic file')
    current.name, current.size, current.file_id = 'current.txt', 18, 'new'
    selected = {'files': [bad]}
    monkeypatch.setattr(st, 'file_uploader', lambda *args, **kwargs: selected['files'])
    app = AppTest.from_string('''
from app.monthly_report_model import ReportPeriod, synthetic_profiles
from app.monthly_report_setup_intake import render
render(synthetic_profiles()[0], ReportPeriod(2026, 9))
''').run()
    assert not app.exception and any('old-broken.pdf' in item.value for item in app.error)
    selected['files'] = [current]
    app.run()
    assert not app.exception and any('Reading was interrupted' in item.value for item in app.error)
    assert not any('old-broken.pdf' in item.value for item in app.error)
