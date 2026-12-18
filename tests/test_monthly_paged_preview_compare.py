import json
from pathlib import Path

import pytest

from scripts import qa_monthly_paged_preview_compare as paged


def test_rejects_unmarked_historical_receipt(tmp_path, monkeypatch):
    for name in ("uncapped", "capped", "larger"):
        (tmp_path / f"browser-{name}.json").write_text(json.dumps({"browser_route": paged.ROUTE}))
    monkeypatch.setattr(paged.historical, "browser", lambda path: {"validated_path": path})
    assert paged.compare(tmp_path) == {"validated_path": tmp_path, "browser_route": paged.ROUTE}
    (tmp_path / "browser-larger.json").write_text("{}")
    with pytest.raises(ValueError, match="paged browser route for larger"):
        paged.compare(tmp_path)


def test_navigation_p95_is_a_labeled_diagnostic_not_a_pass_claim(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    from scripts.monthly_navigation_diagnostic import _navigation_diagnostic

    def sample(pointer, keyboard):
        return {"interactions": {"navigation_pairs": {
            "pointer": [{"click_to_usable_editor_seconds": value} for value in pointer],
            "keyboard": [{"click_to_usable_editor_seconds": value} for value in keyboard]}}}

    result = _navigation_diagnostic([sample([.04, .11], [.03, .08])])
    assert result["target_seconds"] == .1
    assert result["methods"]["pointer"] == {"samples": 2, "p95_seconds": .11, "within_target": False}
    assert result["methods"]["keyboard"] == {"samples": 2, "p95_seconds": .08, "within_target": True}
    assert "small synthetic sample" in result["qualification"]
    assert _navigation_diagnostic([])["methods"]["pointer"]["within_target"] is None


def test_capped_browser_lane_keeps_resource_limits_and_actual_comparison():
    root = Path(__file__).resolve().parents[1]
    workflow = (root / '.github/workflows/monthly-paged-preview-latency.yml').read_text()
    name = '      - name: Measure real browser against production image at 512MiB and 0.5 CPU\n'
    lane = workflow.split(name, 1)[1].split('      - name:', 1)[0]
    assert 'timeout-minutes: 18' in lane
    assert '--memory=512m --memory-swap=512m --cpus=0.5' in lane
    assert 'QA491_EXTERNAL_SERVER=1 python scripts/qa_monthly_paged_preview_browser_latency.py' in lane
    assert 'browser-capped.json' in lane and '.State.OOMKilled' in lane
    assert 'python scripts/qa_monthly_paged_preview_compare.py' in workflow
