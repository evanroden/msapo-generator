"""The native scroll exception applies to exactly one owned picker."""
from pathlib import Path
import subprocess

import pytest
import streamlit

from scripts.streamlit_overlay_resize import OVERLAY_BUNDLE, repair_overlay
from scripts import patch_streamlit_frontend as compat
from test_streamlit_frontend_compat import bundle


@pytest.mark.parametrize("scenario", ["owned", "other_label", "other_owner", "other_panel", "unrelated_scroll"])
def test_exact_scroll_hook_does_not_change_other_dismissal(tmp_path, scenario):
    source = Path(streamlit.__file__).parent / "static/static/js" / OVERLAY_BUNDLE
    original = source.read_bytes()
    candidate = tmp_path / "candidate.js"
    candidate.write_bytes(repair_overlay(original, inspection_scroll=True))
    harness = Path(__file__).with_name("inspection_picker_scroll_hook.cjs")
    result = subprocess.run(["node", str(harness), str(candidate), scenario],
                            capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stdout + result.stderr


def test_inspection_exception_requires_existing_latest_scroll_guard():
    source = Path(streamlit.__file__).parent / "static/static/js" / OVERLAY_BUNDLE
    with pytest.raises(RuntimeError, match="requires the current scroll-close"):
        repair_overlay(source.read_bytes(), latest_scroll_close=False, inspection_scroll=True)


def test_unqualified_publication_selects_current_recipe(bundle):
    _, scripts = bundle
    sources, members = compat._locked_sources(scripts)
    for scalar_date in (False, True):
        default = compat._publication(sources, members, scalar_date)
        current = compat._publication(sources, members, scalar_date, date_clear_focus=True,
                                      dataframe_edit_flush=True, inspection_scroll=True)
        assert default.names == current.names
        assert default.payloads == current.payloads
        assert default.inspection_scroll is True


def test_previous_frontend_generation_upgrades_without_rewriting_assets(bundle):
    root, scripts = bundle
    sources, members = compat._locked_sources(scripts)
    previous = compat._publication(sources, members, False, date_clear_focus=True,
                                   dataframe_edit_flush=True, inspection_scroll=False)
    assert previous.names[compat.INDEX_BUNDLE] == "index.enfra-frontend-70b580337fe1.js"
    for name, raw in previous.payloads.items():
        (scripts / previous.names[name]).write_bytes(raw)
    (root / "index.html").write_bytes(compat._publication_html(
        (root / "index.html").read_bytes(), compat.INDEX_BUNDLE, previous, (previous,)))
    before = {name: (scripts / previous.names[name]).read_bytes() for name in previous.payloads}
    assert compat.selected_frontend(root)["inspection_scroll"] is False
    receipt = compat.patch_bundle(root, installed_version="1.61.1")
    assert receipt["inspection_scroll"] is True
    assert all((scripts / previous.names[name]).read_bytes() == raw for name, raw in before.items())
    assert compat.patch_bundle(root, installed_version="1.61.1")["already_patched"]
