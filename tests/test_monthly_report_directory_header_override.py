"""Manual single-sheet header selection is a durable identity decision (Refs #288)."""

from streamlit.testing.v1 import AppTest

from app import contracts, monthly_report_directory as directory
from app.monthly_report_section_ui import _site_options
from test_monthly_report_directory_batch import detail, workbook


APP = """
from app.monthly_report_directory_ui import render_directory
from app.monthly_report_ui import _field
render_directory(_field)
"""
CONTRACT = "Synthetic Header Contract"
NEIGHBOR = "Synthetic Neighbor Contract"
SHEET = CONTRACT + " Sites"
CONFIRM = "I reviewed all included sites and contacts and confirm this shared save"


def test_manual_header_override_requires_fresh_confirmation_and_persists_correct_sites(tmp_path, monkeypatch):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(contracts, "sites_for_contract", lambda _: [])
    prior = directory.save_directory(
        CONTRACT,
        (directory.DirectorySite("north", "Synthetic North"),
         directory.DirectorySite("south", "Synthetic South")),
        expected_revision=0, actor="Synthetic Editor", confirmed=True,
    )
    neighbor = directory.save_directory(
        NEIGHBOR, (directory.DirectorySite("neighbor", "Synthetic Neighbor"),),
        expected_revision=0, actor="Synthetic Editor", confirmed=True,
    )
    # Two equally populated, explicitly labelled rows: the earlier template
    # heading wins the heuristic, but only row 6 is the intended site identity.
    raw = workbook(((SHEET, detail(
        A5="Facility", B5="Synthetic Wrong One", C5="Synthetic Wrong Two",
        A6="Site", C6="Synthetic South", C7="200 Example Way",
        C9="Synthetic Second Lead", C10="202-555-0102",
        C11="second@example.invalid",
    )),))
    inspection = directory.inspect_workbook(raw)
    assert directory.suggest_matrix(inspection.sheets[0])[0] == 5

    app = AppTest.from_string(APP, default_timeout=30)
    app.session_state["report_directory_workbook"] = (raw, inspection)
    app.run()
    app.text_input("report_directory_actor").set_value("Synthetic Reviewer").run()
    assert not app.exception
    assert next(x for x in app.selectbox if x.label == "Save under contract").value == CONTRACT
    assert next(x for x in app.number_input if x.label == "Row containing site names").value == 5
    assert next(x for x in app.button if x.label == "Save contract directory").disabled

    # A previously confirmed proposal must not authorize the changed mapping.
    next(x for x in app.checkbox if x.label == CONFIRM).check().run()
    assert not next(x for x in app.button if x.label == "Save contract directory").disabled
    next(x for x in app.number_input if x.label == "Row containing site names").set_value(6).run()
    assert not app.exception
    assert next(x for x in app.number_input if x.label == "Row containing site names").value == 6
    assert not next(x for x in app.checkbox if x.label == CONFIRM).value
    assert next(x for x in app.button if x.label == "Save contract directory").disabled
    assert directory.load_directory(CONTRACT) == prior

    next(x for x in app.checkbox if x.label == CONFIRM).check().run()
    next(x for x in app.button if x.label == "Save contract directory").click().run()
    assert not app.exception
    saved = directory.load_directory(CONTRACT)
    assert saved.revision == 2
    assert [(s.key, s.title, s.address) for s in saved.sites] == [
        ("north", "Synthetic North", "100 Example Way"),
        ("south", "Synthetic South", "200 Example Way"),
    ]
    assert [(s.contacts[0].name, s.contacts[0].phone, s.contacts[0].email) for s in saved.sites] == [
        ("Synthetic Site Lead", "202-555-0101", "site@example.invalid"),
        ("Synthetic Second Lead", "202-555-0102", "second@example.invalid"),
    ]
    assert [len(s.contacts) for s in saved.sites] == [1, 1]
    assert saved.source_sha256 == inspection.sha256
    assert saved.source_sheet == SHEET
    for site, column in zip(saved.sites, ("B", "C")):
        assert site.source.endswith(f"{SHEET}!{column}6")
        assert site.contacts[0].source.endswith(f"{SHEET}!{column}9,{column}10,{column}11")
    assert directory.load_directory(CONTRACT, 1) == prior
    assert directory.load_directory(NEIGHBOR) == neighbor
    assert [(f.key, f.title) for f in _site_options(CONTRACT)] == [
        ("north", "Synthetic North"), ("south", "Synthetic South"),
    ]

    # A separate app session reading from disk sees the same reviewed version.
    reopened = AppTest.from_string(APP, default_timeout=30).run()
    reopened.text_input("report_directory_actor").set_value("Synthetic Reviewer").run()
    next(x for x in reopened.radio if x.label == "Directory task").set_value("Review saved directory").run()
    next(x for x in reopened.selectbox if x.label == "Saved contract directory").set_value(CONTRACT).run()
    assert not reopened.exception
    assert any("Revision 2" in caption.value for caption in reopened.caption)
    assert directory.load_directory(CONTRACT) == saved
