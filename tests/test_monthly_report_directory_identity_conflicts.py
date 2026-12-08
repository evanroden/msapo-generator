"""Identity conflicts are reviewable, stale saves surface, identical saves are no-ops (Refs #288).

Served evidence 2026-12-07: one person listed twice with different phones saved
silently; a stale tab's save silently discarded its edit behind a success
banner; an identical re-save bumped the revision. Synthetic contacts only.
"""
from dataclasses import asdict, replace
import re

import pytest
from streamlit.testing.v1 import AppTest

from app import monthly_report_directory as directory
from app import monthly_report_directory_batch as batch
from app import monthly_report_directory_ui as ui
from app import monthly_report_library as library
from app.monthly_report_model import Facility
from test_monthly_report_directory_batch import detail, prepared, save as batch_save, summary, workbook

Contact = directory.DirectoryContact
Site = directory.DirectorySite

ADMIN_APP = """
from app.monthly_report_directory_ui import render_directory
from app.monthly_report_ui import _field
render_directory(_field)
"""

SELECTED_APP = """
import streamlit as st
from app.monthly_report_directory_ui import render_selected_directory
from app.monthly_report_model import Facility
render_selected_directory("Synthetic Contract", (
    Facility("north", "Synthetic North"), Facility("south", "Synthetic South")),
    "Synthetic Reviewer", "report")
"""

BACKUP = {"A13": "Facility Director (backup)", "B13": "Synthetic Site Lead",
          "A14": "Phone", "B14": "202-555-0199", "A15": "Email", "B15": ""}


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))


def conflicting_site():
    return Site("north", "Synthetic North", contacts=(
        Contact("Asset Manager", "Synthetic Lead Person", "202-555-0100", "lead@example.invalid"),
        Contact("Asset Manager (backup)", "Synthetic Lead Person", "202-555-0199"),
        Contact("Technician", "Synthetic Tech Person", "202-555-0200")))


def write_legacy_state(state):
    """Persist a state the way pre-repair saves could, bypassing today's gates."""
    path = directory._path(state.contract, creating=True)
    encoded = library._store_json_bytes({"schema": 1, **asdict(state)})
    library._atomic_write(path / "history" / f"{state.revision:08d}.json", encoded)
    library._atomic_write(path / "manifest.json", encoded)
    return state


# --- Backend: identity conflict detection ---------------------------------

def test_conflicting_phones_for_one_person_are_named():
    conflicts = directory.contact_identity_conflicts((conflicting_site(),))
    assert len(conflicts) == 1
    assert "Synthetic Lead Person" in conflicts[0]
    assert "Synthetic North" in conflicts[0]
    assert "202-555-0100" in conflicts[0] and "202-555-0199" in conflicts[0]


def test_conflicting_emails_for_one_person_are_named():
    site = Site("north", "Synthetic North", contacts=(
        Contact("Manager", "Synthetic Lead Person", "202-555-0100", "lead@example.invalid"),
        Contact("Manager", "Synthetic Lead Person", "202-555-0100", "other@example.invalid")))
    conflicts = directory.contact_identity_conflicts((site,))
    assert len(conflicts) == 1 and "email" in conflicts[0]


def test_exact_duplicate_rows_are_flagged():
    row = Contact("Manager", "Synthetic Lead Person", "202-555-0100", "lead@example.invalid")
    site = Site("north", "Synthetic North", contacts=(row, row))
    conflicts = directory.contact_identity_conflicts((site,))
    assert len(conflicts) == 1 and "more than once" in conflicts[0]


def test_split_rows_for_one_person_are_flagged():
    site = Site("north", "Synthetic North", contacts=(
        Contact("Manager", "Synthetic Lead Person", "202-555-0100"),
        Contact("Manager", "Synthetic Lead Person", "", "lead@example.invalid")))
    conflicts = directory.contact_identity_conflicts((site,))
    assert len(conflicts) == 1 and "more than one row" in conflicts[0]


def test_one_person_two_roles_same_details_is_not_a_conflict():
    site = Site("north", "Synthetic North", contacts=(
        Contact("Asset Manager", "Synthetic Lead Person", "202-555-0100", "lead@example.invalid"),
        Contact("Safety Officer", "Synthetic Lead Person", "(202) 555-0100", "lead@example.invalid")))
    assert directory.contact_identity_conflicts((site,)) == ()


def test_same_person_at_different_sites_may_differ():
    north = Site("north", "Synthetic North", contacts=(
        Contact("Manager", "Synthetic Lead Person", "202-555-0100"),))
    south = Site("south", "Synthetic South", contacts=(
        Contact("Manager", "Synthetic Lead Person", "202-555-0200"),))
    assert directory.contact_identity_conflicts((north, south)) == ()


def test_contract_wide_conflicts_are_named():
    contacts = (Contact("Executive", "Synthetic Executive", "202-555-0100"),
                Contact("Executive", "Synthetic Executive", "202-555-0199"))
    conflicts = directory.contact_identity_conflicts((), contacts)
    assert len(conflicts) == 1 and "Synthetic Executive" in conflicts[0]


# --- Backend: save gate ----------------------------------------------------

def test_save_refuses_conflicting_contacts_and_names_them():
    with pytest.raises(ValueError, match="Synthetic Lead Person"):
        directory.save_directory("Synthetic Contract", (conflicting_site(),),
                                 expected_revision=0, actor="Synthetic Editor", confirmed=True)
    assert directory.load_directory("Synthetic Contract") is None


def test_resolving_the_conflict_unblocks_the_save():
    site = conflicting_site()
    resolved = replace(site, contacts=(site.contacts[0], site.contacts[2]))
    state = directory.save_directory("Synthetic Contract", (resolved,),
                                     expected_revision=0, actor="Synthetic Editor", confirmed=True)
    assert state.revision == 1
    assert [c.name for c in state.sites[0].contacts] == ["Synthetic Lead Person", "Synthetic Tech Person"]


def test_legacy_conflicting_directory_archives_and_restores_but_cannot_save():
    legacy = write_legacy_state(directory.DirectoryState(
        "Synthetic Contract", 1, (conflicting_site(),), "Legacy Editor", "2026-01-01T00:00:00+00:00"))
    assert directory.load_directory("Synthetic Contract") == legacy
    with pytest.raises(ValueError, match="Synthetic Lead Person"):
        directory.save_directory("Synthetic Contract", legacy.sites,
                                 expected_revision=1, actor="Synthetic Editor", confirmed=True)
    archived = directory.archive_directory("Synthetic Contract", expected_revision=1,
                                           actor="Synthetic Editor", confirmed=True)
    assert archived.archived and archived.revision == 2
    restored = directory.restore_directory("Synthetic Contract", 1, expected_revision=2,
                                           actor="Synthetic Editor", confirmed=True)
    assert not restored.archived and restored.revision == 3 and restored.sites == legacy.sites
    site = legacy.sites[0]
    resolved = replace(site, contacts=(site.contacts[0], site.contacts[2]))
    fixed = directory.save_directory("Synthetic Contract", (resolved,),
                                     expected_revision=3, actor="Synthetic Editor", confirmed=True)
    assert fixed.revision == 4


# --- Backend: idempotent re-save -------------------------------------------

def test_identical_resave_is_a_noop():
    site = Site("north", "Synthetic North", contacts=(
        Contact("Manager", "Synthetic Lead Person", "202-555-0100", "lead@example.invalid", "wb:Sheet!B9"),))
    first = directory.save_directory("Synthetic Contract", (site,), expected_revision=0,
                                     actor="Synthetic Editor", confirmed=True)
    again = directory.save_directory("Synthetic Contract", (site,), expected_revision=1,
                                     actor="Another Editor", confirmed=True)
    assert again == first
    path = directory._path("Synthetic Contract")
    assert sorted(p.name for p in (path / "history").glob("*.json")) == ["00000001.json"]


def test_provenance_only_resave_is_a_noop():
    site = Site("north", "Synthetic North", contacts=(
        Contact("Manager", "Synthetic Lead Person", "202-555-0100", "lead@example.invalid", "wb1:Sheet!B9"),))
    first = directory.save_directory("Synthetic Contract", (site,), expected_revision=0,
                                     actor="Synthetic Editor", confirmed=True)
    restated = replace(site, source="wb2:Sheet!B6", contacts=(
        replace(site.contacts[0], phone="(202) 555-0100", source="wb2:Sheet!B9"),))
    again = directory.save_directory("Synthetic Contract", (restated,), expected_revision=1,
                                     actor="Synthetic Editor", confirmed=True)
    assert again == first


def test_changed_resave_advances_the_revision():
    site = Site("north", "Synthetic North", contacts=(
        Contact("Manager", "Synthetic Lead Person", "202-555-0100"),))
    directory.save_directory("Synthetic Contract", (site,), expected_revision=0,
                             actor="Synthetic Editor", confirmed=True)
    changed = replace(site, contacts=(replace(site.contacts[0], phone="202-555-0211"),))
    state = directory.save_directory("Synthetic Contract", (changed,), expected_revision=1,
                                     actor="Synthetic Editor", confirmed=True)
    assert state.revision == 2 and state.sites[0].contacts[0].phone == "202-555-0211"


# --- Batch plan ------------------------------------------------------------

def test_batch_plan_names_the_identity_conflict_and_blocks():
    _, plan = prepared(("Active Contracts", summary()),
                       ("Synthetic Contract Sites", detail(**BACKUP)))
    entry = plan.entries[0]
    assert any("Synthetic Site Lead" in c and "202-555-0199" in c for c in entry.conflicts)
    assert not entry.can_save
    result = batch_save(plan, workbook((("Active Contracts", summary()),
                                        ("Synthetic Contract Sites", detail(**BACKUP)))))
    assert result.blocked and not result.saved
    assert directory.load_directory("Synthetic Contract") is None


# --- Admin UI ---------------------------------------------------------------

def _single_sheet(raw):
    app = AppTest.from_string(ADMIN_APP, default_timeout=30)
    app.session_state["report_directory_workbook"] = (raw, directory.inspect_workbook(raw))
    app.run()
    app.text_input("report_directory_actor").set_value("Synthetic Reviewer").run()
    assert not app.exception
    return app


def _texts(app):
    values = [str(e.value) for e in (*app.markdown, *app.error, *app.warning, *app.info, *app.success, *app.caption)]
    # literal() markdown-escapes punctuation; compare against what the
    # operator actually reads.
    return re.sub(r"\\([\\`*{}\[\]()#+\-.!_>|:])", r"\1", " ".join(values))


def _save_button(app):
    return next(b for b in app.button if b.label == "Save contract directory")


def _confirm(app):
    next(box for box in app.checkbox if box.label ==
         "I reviewed all included sites and contacts and confirm this shared save").check().run()


def test_import_conflict_blocks_save_until_resolved(monkeypatch):
    resolve = {"drop_backup": False}
    original_grid = ui._grid

    def edit_grid(key, rows, **kwargs):
        result = original_grid(key, rows, **kwargs)
        if resolve["drop_backup"] and "_contacts_" in key:
            result = [row for row in result if "(backup)" not in str(row.get("Role") or "")]
        return result

    monkeypatch.setattr(ui, "_grid", edit_grid)
    app = _single_sheet(workbook((("Synthetic Contract Sites", detail(**BACKUP)),)))
    text = _texts(app)
    assert "Synthetic Site Lead" in text and "202-555-0199" in text and "202-555-0101" in text
    _confirm(app)
    assert _save_button(app).disabled
    assert directory.load_directory("Synthetic Contract") is None
    resolve["drop_backup"] = True
    app.run()
    assert "202-555-0199" not in _texts(app)
    _confirm(app)
    assert not _save_button(app).disabled
    _save_button(app).click().run()
    assert not app.exception
    saved = directory.load_directory("Synthetic Contract")
    assert saved.revision == 1
    assert [(c.role, c.phone) for c in saved.sites[0].contacts] == [("Facility Director", "202-555-0101")]


def _seed_two_people():
    site = Site("north", "Synthetic North", contacts=(
        Contact("Asset Manager", "Synthetic Lead Person", "202-555-0100", "lead@example.invalid"),
        Contact("Technician", "Synthetic Alternate Person", "202-555-0200", "alt@example.invalid")))
    return directory.save_directory("Synthetic Contract", (site,), expected_revision=0,
                                    actor="Seed Editor", confirmed=True)


def _enter_review():
    app = AppTest.from_string(ADMIN_APP, default_timeout=30).run()
    app.text_input("report_directory_actor").set_value("Synthetic Reviewer").run()
    app.radio("report_directory_mode").set_value("Review saved directory").run()
    assert not app.exception
    return app


def _lead_phone_grid(monkeypatch, flag):
    original_grid = ui._grid

    def edit_grid(key, rows, **kwargs):
        result = original_grid(key, rows, **kwargs)
        if flag["edit"] and "_contacts_" in key:
            result = [dict(row, Phone="202-555-0999") if row.get("Name") == "Synthetic Lead Person" else row
                      for row in result]
        return result

    monkeypatch.setattr(ui, "_grid", edit_grid)


def test_stale_review_save_surfaces_conflict_and_rebases(monkeypatch):
    initial = _seed_two_people()
    flag = {"edit": False}
    _lead_phone_grid(monkeypatch, flag)
    app = _enter_review()
    site = initial.sites[0]
    directory.save_directory("Synthetic Contract", (replace(site, contacts=(
        site.contacts[0], replace(site.contacts[1], phone="202-555-0211"))),),
        expected_revision=1, actor="Other Editor", confirmed=True)
    flag["edit"] = True
    app.run()
    text = _texts(app)
    assert "Revision 2" in text and "Other Editor" in text
    assert "202-555-0211" in text and "202-555-0999" in text
    assert _save_button(app).disabled
    assert directory.load_directory("Synthetic Contract").revision == 2
    next(b for b in app.button if "Re-review against revision 2" in b.label).click().run()
    assert not app.exception
    # The conflict panel is gone; the review now pins revision 2 (its editor
    # still shows in the revision caption and history).
    assert "Someone changed this directory" not in _texts(app)
    assert "Revision 2" in _texts(app)
    _confirm(app)
    assert not _save_button(app).disabled
    _save_button(app).click().run()
    assert not app.exception
    saved = directory.load_directory("Synthetic Contract")
    assert saved.revision == 3 and saved.actor == "Synthetic Reviewer"
    assert {c.name: c.phone for c in saved.sites[0].contacts} == {
        "Synthetic Lead Person": "202-555-0999", "Synthetic Alternate Person": "202-555-0211"}
    assert directory.load_directory("Synthetic Contract", 2).actor == "Other Editor"


def test_identical_review_save_reports_already_matches():
    _seed_two_people()
    app = _enter_review()
    _confirm(app)
    _save_button(app).click().run()
    assert not app.exception
    assert "already matches" in _texts(app)
    assert directory.load_directory("Synthetic Contract").revision == 1
    path = directory._path("Synthetic Contract")
    assert sorted(p.name for p in (path / "history").glob("*.json")) == ["00000001.json"]


def test_identical_import_resave_reports_already_matches():
    raw = workbook((("Synthetic Contract Sites", detail()),))
    app = _single_sheet(raw)
    _confirm(app)
    _save_button(app).click().run()
    assert directory.load_directory("Synthetic Contract").revision == 1
    app = _single_sheet(raw)
    _confirm(app)
    _save_button(app).click().run()
    assert not app.exception
    assert "already matches" in _texts(app)
    assert directory.load_directory("Synthetic Contract").revision == 1


# --- Stale-save diff/rebase helpers -------------------------------------------

def test_differences_name_a_site_added_on_both_sides():
    base = directory.DirectoryState("Synthetic Contract", 1, (), "Seed Editor", "")
    current = directory.DirectoryState("Synthetic Contract", 2, (
        Site("north", "Synthetic North", address="1 Saved Way", contacts=(
            Contact("Manager", "Synthetic Lead Person", "202-555-0100"),)),),
        "Other Editor", "")
    proposed = (Site("north", "Synthetic North", address="2 Reviewed Way", contacts=(
        Contact("Manager", "Synthetic Lead Person", "202-555-0999"),)),)
    saved, mine, both = ui._directory_differences(base, current, proposed, ())
    assert any("address is now 1 Saved Way" in line and "2 Reviewed Way" in line for line in both)
    assert any("added with different details" in line for line in both)
    rebased = ui._rebase_sites((), current.sites, proposed)
    assert rebased[0].address == "2 Reviewed Way"
    assert rebased[0].contacts[0].phone == "202-555-0999"


def test_rebase_keeps_a_contact_changed_since_the_review_began():
    base = (Contact("Manager", "Synthetic Lead Person", "202-555-0100"),
            Contact("Technician", "Synthetic Tech Person", "202-555-0200"))
    current = (Contact("Manager", "Synthetic Lead Person", "202-555-0100"),
               Contact("Technician", "Synthetic Tech Person", "202-555-0211"))
    proposed = (Contact("Manager", "Synthetic Lead Person", "202-555-0999"),)  # tech row removed
    rebased = ui._rebase_contacts(base, current, proposed)
    by_name = {c.name: c.phone for c in rebased}
    assert by_name == {"Synthetic Lead Person": "202-555-0999",
                       "Synthetic Tech Person": "202-555-0211"}


# --- Selected-directory UI ---------------------------------------------------

def _seed_selected():
    sites = tuple(Site(key, title, contacts=(
        Contact("Manager", name, "", key + "@example.invalid"),))
        for key, title, name in (("north", "Synthetic North", "Synthetic North Person"),
                                 ("south", "Synthetic South", "Synthetic South Person"),
                                 ("other", "Other Site", "Excluded Person")))
    return directory.save_directory("Synthetic Contract", sites, expected_revision=0,
                                    actor="Seed Editor", confirmed=True)


def test_selected_stale_save_surfaces_conflict_and_rebases(monkeypatch):
    initial = _seed_selected()
    flag = {"edit": False}
    original_grid = ui._grid

    def edit_grid(key, rows, **kwargs):
        result = original_grid(key, rows, **kwargs)
        if flag["edit"] and "_contacts_north" in key:
            result = [dict(row, Phone="202-555-0999") for row in result]
        return result

    monkeypatch.setattr(ui, "_grid", edit_grid)
    app = AppTest.from_string(SELECTED_APP, default_timeout=30).run()
    assert not app.exception
    north = initial.sites[0]
    directory.save_directory("Synthetic Contract", (
        replace(north, contacts=(replace(north.contacts[0], phone="202-555-0211"),)),
        *initial.sites[1:]), expected_revision=1, actor="Other Editor", confirmed=True)
    flag["edit"] = True
    app.run()
    text = _texts(app)
    assert "Someone changed this directory" in text and "Revision 2" in text and "Other Editor" in text
    save = next(b for b in app.button if b.label == "Save contacts to directory and report")
    assert save.disabled
    assert directory.load_directory("Synthetic Contract").revision == 2
    next(b for b in app.button if "Re-review" in b.label).click().run()
    assert not app.exception
    next(b for b in app.button if b.label == "Save contacts to directory and report").click().run()
    assert not app.exception
    saved = directory.load_directory("Synthetic Contract")
    assert saved.revision == 3
    assert saved.sites[0].contacts[0].phone == "202-555-0999"
    assert saved.sites[2] == initial.sites[2]
    assert directory.load_directory("Synthetic Contract", 2).actor == "Other Editor"


def test_selected_identity_conflict_blocks_save(monkeypatch):
    _seed_selected()
    original_grid = ui._grid

    def edit_grid(key, rows, **kwargs):
        result = original_grid(key, rows, **kwargs)
        if "_contacts_north" in key:
            result = [*result, {"Role": "Manager (backup)", "Name": "Synthetic North Person",
                                 "Phone": "202-555-0199", "Email": "", "Source": ""}]
        return result

    monkeypatch.setattr(ui, "_grid", edit_grid)
    app = AppTest.from_string(SELECTED_APP, default_timeout=30).run()
    assert not app.exception
    text = _texts(app)
    assert "Synthetic North Person" in text and "202-555-0199" in text
    save = next(b for b in app.button if b.label == "Save contacts to directory and report")
    assert save.disabled
    assert directory.load_directory("Synthetic Contract").revision == 1
