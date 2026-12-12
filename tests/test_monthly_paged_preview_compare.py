import json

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
