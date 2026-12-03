"""A reverted amount or reimbursement-line structure still needs fresh USD review."""
import pytest

from test_expense_currency_corrections import amount, gate, make_app
from test_expense_usd_review_lifecycle import confirmation


@pytest.mark.parametrize("change", ["amount", "split"])
def test_reverted_amount_or_split_cannot_revive_retired_usd_approval(monkeypatch, tmp_path, change):
    app = make_app(monkeypatch, tmp_path)
    original = app.session_state["source_bytes"]
    amount(app).set_value("35.00").run()
    confirmation(app).set_value(True).run()
    assert not app.exception and not gate(app).disabled
    approved_key = confirmation(app).key
    assert app.session_state["expense_draft_snapshot"][approved_key] is True

    if change == "amount":
        amount(app).set_value("36.00").run()
    else:
        next(w for w in app.toggle if w.label.startswith("Split this receipt")).set_value(True).run()
        assert len(app.session_state["items"]) == 2

    assert not app.exception and gate(app).disabled
    assert not confirmation(app).value
    assert confirmation(app).key != approved_key
    assert approved_key not in app.session_state["expense_draft_snapshot"]

    if change == "amount":
        amount(app).set_value("35.00").run()
    else:
        next(w for w in app.toggle if w.label.startswith("Split this receipt")).set_value(False).run()

    assert not app.exception and gate(app).disabled
    assert confirmation(app).key == approved_key and not confirmation(app).value
    assert amount(app).value == "35.00"
    assert len(app.session_state["items"]) == 1
    assert app.session_state["items"][0].file_bytes == original
    assert not app.session_state["items"][0].usd_review_fingerprint

    confirmation(app).set_value(True).run()
    assert not app.exception and not gate(app).disabled
    assert app.session_state["items"][0].usd_review_fingerprint
    assert app.session_state["expense_draft_snapshot"][approved_key] is True
