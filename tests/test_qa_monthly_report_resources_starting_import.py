"""#462 stage logic: media-heavy Starting import success + atomic refusals.

Runs the resource probe's starting-import stage at small photo size so the
journey/refusal/atomicity logic is covered without the capped container;
the capped peak-resource receipt itself is produced by the
monthly-report-resources CI job.
"""
from scripts import qa_monthly_report_resources as probe


def test_starting_import_stage_success_and_atomic_refusals(tmp_path, monkeypatch):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "runtime"))
    (tmp_path / "runtime").mkdir()
    monkeypatch.setenv("QA_A88_DETERMINISTIC", "1")
    stages = []
    receipt = probe._starting_import_stage(
        tmp_path, lambda name: stages.append(name), [],
        monthly_photos=2, photo_size=(640, 420))
    assert receipt["success"]["prepared_images"] >= 3
    assert receipt["success"]["prepared_image_bytes"] > 0
    assert receipt["refusal_preparation_budget"]["atomic"] is True
    assert "preparation budget" in receipt["refusal_preparation_budget"]["refusal"]
    assert receipt["refusal_preparation_budget"]["lowered_cap_bytes"] == (
        receipt["success"]["prepared_image_bytes"] - 1)
    assert receipt["refusal_expanded_budget"]["atomic"] is True
    assert "Expanded DOCX exceeds" in receipt["refusal_expanded_budget"]["refusal"]
    assert receipt["production_preparation_budget_bytes"] == 60 * 1024 * 1024
    assert "starting-import-success-ready" in stages
