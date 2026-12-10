"""A12 first-upload intake regression: unique scope, replay, bad replacement.

These tests use invented bytes and synthetic site names only. They do not
establish authentic DOCX, native browser, served-production or output parity.
"""
from io import BytesIO
from types import SimpleNamespace
import hashlib

from streamlit.testing.v1 import AppTest

from app import monthly_report_entry_upload as entry
from app.monthly_report_model import Facility


def test_cover_suggests_account_only_when_unique(monkeypatch):
    inspection = SimpleNamespace(
        title_candidates=("Synthetic East Campus - September 2026",), items=())
    sites = {
        "Account One": (Facility("east", "Synthetic East Campus"),),
        "Account Two": (Facility("west", "Synthetic West Campus"),),
        "Account Three": (Facility("duplicate", "Synthetic East Campus"),),
    }
    monkeypatch.setattr(entry.library, "list_profiles", lambda contract: ())
    monkeypatch.setattr(entry, "site_choices", lambda contract, profiles: sites[contract])
    assert entry.inferred_contracts(inspection, ("Account One", "Account Two")) == ("Account One",)
    assert entry.inferred_contracts(inspection, ("Account Two",)) == ()
    # The same cover name in two accounts is ambiguous and must not auto-route.
    assert entry.inferred_contracts(inspection, tuple(sites)) == ("Account One", "Account Three")


def _upload(raw):
    stream = BytesIO(raw)
    stream.name, stream.size = "synthetic.docx", len(raw)
    return stream


def test_first_upload_is_automatically_read_once_and_invalid_replacement_is_not_applied(monkeypatch):
    selected = {"upload": _upload(b"synthetic-good-a")}
    calls, cleaned = [], []
    monkeypatch.setattr(entry.st, "file_uploader", lambda *a, **kw: selected["upload"])
    monkeypatch.setattr(entry, "inferred_contracts", lambda inspection, contracts: ("Synthetic",))

    def staged(upload):
        raw = upload.getvalue()
        calls.append(raw)
        if raw == b"synthetic-bad":
            raise ValueError("Unsupported input")
        handle = SimpleNamespace(cleanup=lambda: cleaned.append(raw))
        inspection = SimpleNamespace(sha256=hashlib.sha256(raw).hexdigest(),
                                     title_candidates=("Synthetic East, September 2026",))
        return handle, None, inspection

    monkeypatch.setattr(entry, "_stage", staged)
    app = AppTest.from_string("""
import streamlit as st
from app.monthly_report_entry_upload import render_first_upload

def field(key, default):
    st.session_state.setdefault(key, default)
    return key

upload, stage, contracts = render_first_upload(field, ("Synthetic",))
st.session_state["synthetic_result"] = (stage[2].sha256 if stage else "", contracts)
""", default_timeout=20)
    app.run()
    assert not app.exception
    assert calls == [b"synthetic-good-a"]
    assert app.session_state["synthetic_result"][1] == ("Synthetic",)
    app.run()
    assert calls == [b"synthetic-good-a"]  # duplicate re-render, no extra parse

    selected["upload"] = _upload(b"synthetic-bad")
    app.run()
    assert calls == [b"synthetic-good-a", b"synthetic-bad"]
    assert app.session_state["synthetic_result"] == ("", ())
    assert any("Unsupported" in w.value or "DOCX" in w.value or "report" in w.value.lower()
               for w in app.warning)
    app.run()
    assert calls == [b"synthetic-good-a", b"synthetic-bad"]  # failed hash is not retried
    assert cleaned == []  # prior valid original is kept until deliberate replacement

    selected["upload"] = _upload(b"synthetic-good-b")
    app.run()
    assert calls == [b"synthetic-good-a", b"synthetic-bad", b"synthetic-good-b"]
    assert cleaned == [b"synthetic-good-a"]
    selected["upload"] = None
    # A deliberate picker clear fires the uploader's change callback; a run
    # that merely loses widget bytes must not retire the pending review.
    app.session_state[entry.ENTRY_CHANGED] = True
    app.run()
    assert cleaned == [b"synthetic-good-a", b"synthetic-good-b"]
    assert app.session_state["synthetic_result"] == ("", ())
    # A committed file remains idempotent while mounted, but clearing the
    # picker allows an intentional same-byte re-import later.
    selected["upload"] = _upload(b"synthetic-good-b")
    app.session_state[entry.ENTRY_COMMITTED] = hashlib.sha256(b"synthetic-good-b").hexdigest()
    app.run()
    assert calls == [b"synthetic-good-a", b"synthetic-bad", b"synthetic-good-b"]
    selected["upload"] = None
    app.session_state[entry.ENTRY_CHANGED] = True
    app.run()
    selected["upload"] = _upload(b"synthetic-good-b")
    app.run()
    assert calls[-1] == b"synthetic-good-b" and len(calls) == 4


def test_preselected_sites_do_not_cross_a_changed_source_digest(monkeypatch):
    from app import monthly_report_start_ui as start
    monkeypatch.setattr(start, "site_choices", lambda contract, profiles: (
        Facility("east", "Synthetic East"), Facility("west", "Synthetic West")))
    app = AppTest.from_string("""
import streamlit as st
from app.monthly_report_start_ui import select_sites

def field(key, default):
    st.session_state.setdefault(key, default)
    return key

candidate, _ = select_sites("Synthetic", (), "", field,
                           suggested_sites=st.session_state.get("suggested", ("east",)),
                           source_digest=st.session_state.get("digest", "1" * 64))
st.session_state["chosen_sites"] = tuple(f.key for f in candidate.facilities) if candidate else ()
""", default_timeout=20).run()
    assert not app.exception
    assert app.session_state["chosen_sites"] == ("east",)
    # Switching uploaded documents must initialize a different set of widgets.
    app.session_state["suggested"] = ("west",)
    app.session_state["digest"] = "2" * 64
    app.run()
    assert not app.exception
    assert app.session_state["chosen_sites"] == ("west",)


def test_removing_a_first_use_file_retires_its_picker_and_every_review(monkeypatch):
    raw = b"synthetic-remove-me"
    keys, cleaned = [], []

    def uploader(*args, **kwargs):
        keys.append(kwargs["key"])
        # A rotated key is a fresh, empty picker.
        return _upload(raw) if kwargs["key"] == entry.ENTRY_UPLOAD_KEY else None

    monkeypatch.setattr(entry.st, "file_uploader", uploader)
    monkeypatch.setattr(entry, "inferred_contracts", lambda inspection, contracts: ("Synthetic",))
    monkeypatch.setattr(entry, "_stage", lambda upload: (
        SimpleNamespace(cleanup=lambda: cleaned.append(raw)), None,
        SimpleNamespace(sha256=hashlib.sha256(raw).hexdigest(), title_candidates=("Synthetic East",))))
    app = AppTest.from_string("""
import streamlit as st
from app.monthly_report_entry_upload import render_first_upload, remove_entry_upload, ENTRY_STAGE

def field(key, default):
    st.session_state.setdefault(key, default)
    return key

if st.session_state.pop("synthetic_remove", False):
    remove_entry_upload()
upload, stage, contracts = render_first_upload(field, ("Synthetic",))
if stage is not None:
    # Two proposed site selections reviewed the same staged original.
    st.session_state["report_setup_a_stage"] = stage
    st.session_state["report_setup_b_stage"] = stage
st.session_state["synthetic_result"] = (upload is not None, stage is not None)
""", default_timeout=20)
    app.run()
    assert not app.exception and app.session_state["synthetic_result"] == (True, True)
    app.session_state["synthetic_remove"] = True
    app.run()
    assert not app.exception
    assert cleaned == [raw]
    assert app.session_state["synthetic_result"] == (False, False)
    assert keys[-1] == entry.ENTRY_UPLOAD_KEY + "_v1"
    assert entry.ENTRY_STAGE not in app.session_state
    assert "report_setup_a_stage" not in app.session_state
    assert "report_setup_b_stage" not in app.session_state
    app.run()
    assert cleaned == [raw] and app.session_state["synthetic_result"] == (False, False)


def test_derive_suggested_sites_unions_previous_entry_and_stored():
    from app.monthly_report_model import synthetic_profiles
    from app.monthly_report_start_ui import derive_suggested_sites
    previous = synthetic_profiles()[1]
    assert derive_suggested_sites(previous_profile=previous, entry_sites=("north",), stored_sites=("south",)) == ("north", "south")
    assert derive_suggested_sites(previous_profile=previous, entry_sites=(), stored_sites=()) == ("north", "south")
    assert derive_suggested_sites(previous_profile=None, entry_sites=("south",), stored_sites=()) == ("south",)
    assert derive_suggested_sites() == ()


def test_select_sites_suggests_entry_sites_but_remembered_profile_wins_as_seed():
    def _run(remembered):
        source = (
            "import streamlit as st\n"
            "from app.monthly_report_model import synthetic_profiles\n"
            "from app.monthly_report_start_ui import select_sites\n"
            "from app.monthly_report_ui import _field\n"
            "profiles = synthetic_profiles()\n"
            f"candidate, existing = select_sites('Demonstration', profiles, {remembered}, _field, suggested_sites=('north',))\n"
            "st.session_state['candidate_sites'] = tuple(f.key for f in candidate.facilities) if candidate else ()\n"
        )
        app = AppTest.from_string(source, default_timeout=30)
        app.run()
        assert not app.exception
        return app
    app = _run("None")
    north_box = next(box for box in app.checkbox if "North" in box.label)
    south_box = next(box for box in app.checkbox if "South" in box.label)
    assert north_box.value is True
    assert south_box.value is False
    assert app.session_state["candidate_sites"] == ("north",)
    remembered_app = _run("'multi_site'")
    site_boxes = [box for box in remembered_app.checkbox if "North" in box.label or "South" in box.label]
    assert len(site_boxes) == 2
    assert all(box.value is True for box in site_boxes)
    assert remembered_app.session_state["candidate_sites"] == ("north", "south")

def test_same_screen_offers_copilot_prompt_before_a_saved_report(monkeypatch, tmp_path):
    from app import monthly_report_ai as ai, monthly_report_library as library
    from app import monthly_report_start_ui as start
    from app.monthly_report_model import ReportPeriod, ReportProfile

    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    east = Facility("east", "Synthetic East")
    west = Facility("west", "Synthetic West")
    profile = ReportProfile("Synthetic Contract", "east", east.title, (east,))

    def no_reader(*args, **kwargs):
        raise AssertionError("Displaying the clipboard tool must not contact any reader.")

    def sites(contract, profiles):
        assert contract == profile.contract
        return (east, west)

    monkeypatch.setattr(ai, "request_json", no_reader)
    monkeypatch.setattr(library, "list_profiles", lambda contract: ())
    monkeypatch.setattr(library, "latest_saved_profile", lambda contract: None)
    monkeypatch.setattr(start, "choose_contract", lambda *a: profile.contract)
    monkeypatch.setattr(start, "select_sites", lambda *a, **kw: (profile, None))
    monkeypatch.setattr(start, "site_choices", sites)
    monkeypatch.setattr(start, "starting_choice", lambda *a, **kw: None)
    from app import monthly_report_guided as guided
    monkeypatch.setattr(guided, "month_selector", lambda *a: ReportPeriod(2026, 11))

    app = AppTest.from_string("""
from app.monthly_report_guided import render_guided_workflow
from app.monthly_report_ui import _field
render_guided_workflow("", "America/New_York", _field, lambda *args: None)
""", default_timeout=20).run()
    assert not app.exception
    text = next(w.value for w in app.text_area if w.label == "Prompt to copy manually if needed")
    monthly, thermal = text.split("9. STANDING THERMAL SERVICES (REFERENCE ONLY)")
    assert "2026-11-01 to 2026-11-30" in monthly
    assert "Synthetic East" in monthly and "Synthetic West" not in monthly
    assert "Synthetic East; Synthetic West" in thermal



def test_primary_publication_failure_then_corrected_same_name_reopens(monkeypatch, tmp_path):
    """Keep the previous review through publication failure; a corrected
    same-name real DOCX must be accepted and recover its own exact bytes."""
    from docx import Document
    from app import monthly_report_entry_pending as pending
    from test_monthly_report_start_import import report_file

    token = "82828282828282828282828282828282"
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "runtime"))
    monkeypatch.setattr(pending, "enabled", lambda token: True)
    monkeypatch.setattr(entry, "inferred_contracts",
                        lambda inspection, contracts: ("Synthetic",))

    def variant(label):
        folder = tmp_path / label
        folder.mkdir()
        path = report_file(folder)
        document = Document(path)
        document.add_paragraph("Synthetic " + label)
        document.save(path)
        return path.read_bytes()

    first, failed, corrected = map(variant, ("first", "failed", "corrected"))
    assert len({hashlib.sha256(raw).hexdigest() for raw in (first, failed, corrected)}) == 3
    selected = {"upload": _upload(first)}
    monkeypatch.setattr(entry.st, "file_uploader", lambda *a, **kw: selected["upload"])
    source = """
import streamlit as st
from app.monthly_report_entry_upload import render_first_upload
upload, stage, contracts = render_first_upload(None, ("Synthetic",), "82828282828282828282828282828282")
st.session_state["synthetic_digest"] = stage[2].sha256 if stage else ""
"""
    app = AppTest.from_string(source, default_timeout=60).run()
    assert not app.exception
    previous = app.session_state[entry.ENTRY_STAGE][1]
    old_record = pending.read_pending(token)
    assert previous.read_bytes() == first
    assert app.session_state["synthetic_digest"] == hashlib.sha256(first).hexdigest()

    # Fail only the pending-record publication, not the parser or Streamlit.
    def fail_publication(*args, **kwargs):
        raise OSError("synthetic publication failure")

    with monkeypatch.context() as patch:
        patch.setattr(pending, "_write_record", fail_publication)
        selected["upload"] = _upload(failed)
        app.run()
        assert not app.exception
        assert app.session_state["synthetic_digest"] == ""
        assert any("retry" in warning.value.lower() for warning in app.warning)
        assert app.session_state[entry.ENTRY_STAGE][1] == previous
        assert previous.read_bytes() == first
        assert pending.read_pending(token) == old_record

    # Losing the widget bytes is not a deliberate clear or approval of A.
    selected["upload"] = None
    app.run()
    assert not app.exception
    assert app.session_state["synthetic_digest"] == ""

    # All three files share the filename; their bytes determine the outcome.
    selected["upload"] = _upload(corrected)
    app.run()
    assert not app.exception
    digest = hashlib.sha256(corrected).hexdigest()
    assert app.session_state["synthetic_digest"] == digest
    assert app.session_state[entry.ENTRY_STAGE][1].read_bytes() == corrected
    record = pending.read_pending(token)
    assert record["filename"] == "synthetic.docx" and record["digest"] == digest
    assert pending.pending_source(token, record).read_bytes() == corrected
    assert not previous.exists()

    selected["upload"] = None
    reopened = AppTest.from_string(source, default_timeout=60).run()
    assert not reopened.exception
    assert reopened.session_state["synthetic_digest"] == digest
    assert reopened.session_state[entry.ENTRY_STAGE][1].read_bytes() == corrected
    assert reopened.session_state[entry.ENTRY_FILENAME] == "synthetic.docx"


def test_entry_surface_stays_mounted_for_an_unprocessed_pick(monkeypatch):
    """#471: remembering preferences mid-upload must not unmount the picker.

    The run that delivers a picked file can be the same run in which the
    browser's report preferences become remembered; gating the entry
    surface on the remembered profile alone discarded the file before
    staging read it.
    """
    monkeypatch.setattr(entry.pending, "pending_exists", lambda token: False)
    app = AppTest.from_string("""
import streamlit as st
from app.monthly_report_entry_upload import entry_surface_needed
st.write(str(entry_surface_needed(st.session_state.get("profile", ""), "tok")))
""")
    app.run()
    assert app.markdown[0].value == "True"  # first use: no remembered profile
    app.session_state["profile"] = "remembered"
    app.run()
    assert app.markdown[0].value == "False"  # returning editor, nothing pending
    app.session_state[entry.ENTRY_CHANGED] = True
    app.run()
    assert app.markdown[0].value == "True"  # a pick is waiting to be staged
    app.session_state[entry.ENTRY_CHANGED] = False
    app.session_state["report_entry_failed_digest"] = "abc"
    app.run()
    assert app.markdown[0].value == "True"  # an undismissed rejection stays visible
