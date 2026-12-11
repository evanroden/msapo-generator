"""Step labels use Review checks without loading artwork a second time."""
from app import monthly_report_guided as guided
from app.monthly_report_checks import ReportCheck, preflight
from test_monthly_report_ui import monthly


def test_rerender_estimates_once_and_reuses_review_checks(monkeypatch, tmp_path):
    app = monthly(monkeypatch, tmp_path)
    estimates, validations = [], []
    estimate = guided.estimate_bytes

    def count_estimate(draft, loader):
        estimates.append(draft)
        return estimate(draft, loader)

    def count_checks(draft, *_):
        validations.append(draft)
        checks = tuple(check for check in preflight(draft) if check.code != "source_facility")
        if any("Unresolved example" in block.text for block in draft.blocks):
            checks += (ReportCheck("source_facility", "Check synthetic source facility.", True),)
        return checks

    monkeypatch.setattr(guided, "estimate_bytes", count_estimate)
    monkeypatch.setattr(guided, "preflight", count_checks)
    editor = next(w for w in app.text_area if w.label == "Activity summary")
    editor.set_value("Unresolved example").run()
    assert not app.exception
    assert len(estimates) == 1
    assert len(validations) == 2, "Only the initial label and the final Review need preflight"
    assert estimates[0] is validations[-1]
    spine = next(w.value for w in app.markdown if 'aria-label="Monthly report steps"' in w.value)
    assert 'aria-label="Step 2: Sources. Current.' in spine
    assert 'aria-label="Step 3: Sections. Not yet ready.' in spine
    assert next(w for w in app.button if w.label == "Create Word and PDF").disabled
