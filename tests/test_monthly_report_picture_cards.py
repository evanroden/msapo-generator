"""Cover photographs use one clickable gallery, not six independent radios."""
from io import BytesIO
from types import SimpleNamespace

from PIL import Image
from streamlit.testing.v1 import AppTest

from app import monthly_report_picture_cards as cards


def test_cover_gallery_selects_exactly_one_picture_and_can_choose_none(monkeypatch):
    raw = BytesIO()
    Image.new("RGB", (600, 400), "navy").save(raw, "PNG")
    monkeypatch.setattr(cards, "read_import_image",
                        lambda *a, **k: SimpleNamespace(data=raw.getvalue(), width=600))
    app = AppTest.from_string('''
import streamlit as st
from app.monthly_report_picture_cards import review_pictures
from app.monthly_report_import import ImportItem
from app.monthly_report_ui import _field
items = [ImportItem(str(n), "image", "word/document.xml", n, 1, "cover",
                    suggested_slot="cover_photo", image_part=f"word/media/{n}.png",
                    image_width=600, image_height=400) for n in range(6)]
old = st.session_state.get("plan", {})
plan = {"selected": list(old.get("selected", ())),
        "destinations": dict(old.get("destinations", {})),
        "image_notes": dict(old.get("image_notes", {}))}
errors = []
review_pictures(items, "cover", "unused", "report_cards", "synthetic",
                _field, old, plan, errors, allow_branding=False)
st.session_state["plan"] = plan
for error in errors:
    st.error(error)
''').run()
    assert not app.exception and not app.error
    assert not app.radio
    assert len([button for button in app.button if button.label.startswith("Use picture")]) == 6
    assert app.session_state["plan"]["picture_choices"] == []
    next(button for button in app.button if button.label == "Use picture 2 as the cover photo").click().run()
    assert app.session_state["plan"]["destinations"] == {"1": "cover_photo"}
    assert app.session_state["plan"]["selected"] == ["1"]
    next(button for button in app.button if button.label == "Use picture 5 as the cover photo").click().run()
    assert app.session_state["plan"]["destinations"] == {"4": "cover_photo"}
    assert app.session_state["plan"]["selected"] == ["4"]
    next(button for button in app.button if button.label == "No cover photograph").click().run()
    assert app.session_state["plan"]["destinations"] == {}
    assert app.session_state["plan"]["selected"] == []


def test_restored_duplicate_roles_stay_visible_with_blocking_prompt(monkeypatch):
    """Duplicates restored from a saved version are not silently blanked:
    both radios keep their saved role and the blocking validation asks the
    reviewer to choose just one picture."""
    raw = BytesIO()
    Image.new("RGB", (600, 400), "navy").save(raw, "PNG")
    monkeypatch.setattr(cards, "read_import_image",
                        lambda *a, **k: SimpleNamespace(data=raw.getvalue(), width=600))
    app = AppTest.from_string('''
import streamlit as st
from app.monthly_report_picture_cards import review_pictures
from app.monthly_report_import import ImportItem
from app.monthly_report_ui import _field
items = [ImportItem(str(n), "image", "word/document.xml", n, 1, "organization",
                    suggested_slot="org_chart", image_part=f"word/media/{n}.png",
                    image_width=600, image_height=400) for n in range(2)]
old = {"picture_roles": {"0": "org_chart", "1": "org_chart"}}
plan = {"selected": [], "destinations": {}, "image_notes": {}}
blocking = []
review_pictures(items, "organization", "unused", "report_cards", "synthetic",
                _field, old, plan, blocking)
st.session_state["plan"] = plan
st.session_state["blocking"] = blocking
for message in blocking:
    st.error(message)
''').run()
    assert not app.exception
    assert app.session_state["plan"]["picture_roles"] == {"0": "org_chart", "1": "org_chart"}
    assert any("Choose just one picture" in message
               for message in app.session_state["blocking"])


def test_displaced_picture_waits_for_deliberate_choice_not_silent_exclusion(monkeypatch):
    """A picture whose default single-use role was already taken must not
    silently default to Leave out: it shows Not reviewed yet and blocks the
    section until the reviewer assigns a role or deliberately leaves it out."""
    raw = BytesIO()
    Image.new("RGB", (600, 400), "navy").save(raw, "PNG")
    monkeypatch.setattr(cards, "read_import_image",
                        lambda *a, **k: SimpleNamespace(data=raw.getvalue(), width=600))
    app = AppTest.from_string('''
import streamlit as st
from app.monthly_report_picture_cards import review_pictures
from app.monthly_report_import import ImportItem
from app.monthly_report_ui import _field
items = [ImportItem(str(n), "image", "word/document.xml", n, 1, "organization",
                    suggested_slot="org_chart", image_part=f"word/media/{n}.png",
                    image_width=600, image_height=400) for n in range(2)]
old = st.session_state.get("old", {})
plan = {"selected": [], "destinations": {}, "image_notes": {}}
blocking = []
review_pictures(items, "organization", "unused", "report_cards", "synthetic",
                _field, old, plan, blocking)
st.session_state["old"] = {"picture_roles": dict(plan["picture_roles"]),
                           "picture_choices": list(plan["picture_choices"])}
st.session_state["plan"] = plan
st.session_state["blocking"] = blocking
''').run()
    assert not app.exception
    radios = [r for r in app.radio if r.label == "Use this picture"]
    assert [r.value for r in radios] == ["org_chart", "pending_review"]
    assert app.session_state["blocking"] == ["Choose where picture 2 belongs, or leave it out."]
    # A deliberate "Leave out" resolves the placeholder.
    radios[1].set_value("").run()
    assert not app.exception
    assert app.session_state["blocking"] == []
    assert app.session_state["plan"]["picture_roles"] == {"0": "org_chart", "1": ""}


def test_ambiguous_workflow_caption_waits_for_explicit_picture_role(monkeypatch):
    raw = BytesIO()
    Image.new("RGB", (600, 400), "navy").save(raw, "PNG")
    monkeypatch.setattr(cards, "read_import_image",
                        lambda *a, **k: SimpleNamespace(data=raw.getvalue(), width=600))
    app = AppTest.from_string('''
import streamlit as st
from app.monthly_report_picture_cards import review_pictures
from app.monthly_report_import import ImportItem
from app.monthly_report_ui import _field
items = [ImportItem("chart", "image", "word/document.xml", 1, 1, "organization",
                    suggested_slot="org_chart", image_part="word/media/chart.png",
                    image_width=600, image_height=400),
         ImportItem("ambiguous", "image", "word/document.xml", 3, 1, "organization",
                    suggested_slot="", image_part="word/media/workflow.png",
                    image_width=600, image_height=400)]
old = st.session_state.get("old", {"ambiguous_workflow_pictures": ["ambiguous"],
                    "selected": ["chart"], "destinations": {"chart": "org_chart"}})
plan = {"selected": [], "destinations": {}, "image_notes": {}}
blocking = []
review_pictures(items, "organization", "unused", "report_cards", "synthetic",
                _field, old, plan, blocking)
st.session_state["old"] = {"picture_roles": dict(plan["picture_roles"]),
                           "picture_choices": list(plan["picture_choices"])}
st.session_state["plan"] = plan
st.session_state["blocking"] = blocking
''').run()
    assert not app.exception
    radios = [r for r in app.radio if r.label == "Use this picture"]
    assert [r.value for r in radios] == ["org_chart", "pending_review"]
    assert app.session_state["blocking"] == ["Choose where picture 2 belongs, or leave it out."]
    assert app.session_state["plan"]["destinations"] == {"chart": "org_chart"}
    radios[1].set_value("after_hours_workflow").run()
    assert not app.exception
    assert app.session_state["blocking"] == []
    assert app.session_state["plan"]["destinations"] == {
        "chart": "org_chart", "ambiguous": "after_hours_workflow"}
