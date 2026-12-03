"""Expense review receipts cannot be resurrected by the additive draft mirror."""
from dataclasses import replace
from datetime import date

import pytest

from test_expense_currency_corrections import amount, gate, make_app


def confirmation(app):
    return next(box for box in app.checkbox
                if box.label.startswith("I entered the approved U.S.-dollar"))


@pytest.mark.parametrize("change", ["date", "currency"])
def test_expense_review_survives_description_but_not_reverted_scope(monkeypatch, tmp_path, change):
    app = make_app(monkeypatch, tmp_path)
    amount(app).set_value("35.00").run()
    confirmation(app).set_value(True).run()
    assert not app.exception and not gate(app).disabled
    approved_key = confirmation(app).key
    assert app.session_state["expense_draft_snapshot"][approved_key] is True

    merchant = next(w for w in app.text_input if w.label == "Merchant")
    merchant.set_value("Synthetic Corrected Merchant").run()
    next(w for w in app.text_input if w.label == "Description / business purpose *").set_value(
        "Synthetic corrected business purpose").run()
    assert not app.exception and confirmation(app).value
    assert confirmation(app).key == approved_key and not gate(app).disabled

    if change == "date":
        app.date_input[0].set_value(date(2026, 8, 13)).run()
        assert gate(app).disabled and not confirmation(app).value
    else:
        app.session_state["analysis"] = replace(app.session_state["analysis"], currency="USD")
        app.run()
        assert not any(box.label.startswith("I entered the approved U.S.-dollar")
                       for box in app.checkbox)

    assert approved_key not in app.session_state["expense_draft_snapshot"]
    if change == "date":
        app.date_input[0].set_value(date(2026, 8, 12)).run()
    else:
        app.session_state["analysis"] = replace(app.session_state["analysis"], currency="EUR")
        app.run()
    assert not app.exception and gate(app).disabled
    assert confirmation(app).key == approved_key and not confirmation(app).value
    assert amount(app).value == "35.00"
    confirmation(app).set_value(True).run()
    assert not app.exception and not gate(app).disabled
