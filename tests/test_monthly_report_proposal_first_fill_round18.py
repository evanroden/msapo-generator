"""F15b: one imported proposal table reaches the real editor on first fill."""
from app import monthly_report_library as library
from app.monthly_report_model import ReportPeriod
from app.monthly_report_setup import new_month_draft
from test_monthly_report_followup_integrity import render
from test_monthly_report_proposal_table_carryover import imported_proposals


def test_one_supplied_table_populates_editor_and_survives_fresh_session(
        tmp_path, monkeypatch):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "data"))
    path, original, prior = imported_proposals(tmp_path)
    library.save_snapshot(prior, expected_revision=0)
    saved_prior = library.load_snapshot(prior.profile.contract, prior.profile.key, prior.period)
    current = new_month_draft(saved_prior.draft, ReportPeriod(2026, 10))

    # The proposal editor receives only the already-imported report. There is
    # no second upload, no manual row creation, and no fabricated status.
    app = render(current, "proposal")
    assert not app.exception
    populated = app.session_state["draft"]
    items = populated.follow_ups
    assert [item.status for item in items] == ["pending", "declined", "pending"]
    assert len({item.key for item in items}) == 3
    assert all("Submitted: 2026-09-" in item.text and "Review note:" in item.text
               for item in items)
    assert all("$1200" not in item.text and "$2500" not in item.text for item in items)
    assert sum(c.value.startswith("Pending · Included ·") for c in app.caption) == 2
    assert sum(c.value.startswith("Declined · Included ·") for c in app.caption) == 1
    app.run()
    assert not app.exception
    assert app.session_state["draft"].follow_ups == items

    library.save_snapshot(populated, expected_revision=0)
    restored = library.load_snapshot(populated.profile.contract, populated.profile.key,
                                     populated.period).draft
    fresh = render(restored, "proposal")
    assert not fresh.exception
    assert fresh.session_state["draft"].follow_ups == items
    assert sum(c.value.startswith("Pending · Included ·") for c in fresh.caption) == 2
    assert sum(c.value.startswith("Declined · Included ·") for c in fresh.caption) == 1
    assert path.read_bytes() == original
    assert library.load_snapshot(prior.profile.contract, prior.profile.key, prior.period).draft == prior
