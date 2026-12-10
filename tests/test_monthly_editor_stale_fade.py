"""Review F10: ordinary reruns must not gray out the whole Monthly editor."""
import re
from pathlib import Path

import streamlit

ROOT = Path(__file__).resolve().parents[1]
CSS = (ROOT / "app" / "workspace_initial.css").read_text(encoding="utf-8")
STALE = '.st-key-epc_workspace_monthly [data-testid="stElementContainer"][data-stale="true"]'


def _rule(selector):
    match = re.search(re.escape(selector) + r"\s*\{([^}]*)\}", CSS)
    assert match, selector
    return dict(part.split(":", 1) for part in match.group(1).replace(" ", "").split(";") if part)


def test_streamlit_still_fades_stale_elements_the_way_the_override_expects():
    # The override is written against Streamlit's own stale style. If an
    # upgrade changes that style, this fails so the override is rechecked.
    bundle = Path(streamlit.__file__).parent / "static" / "static" / "js"
    text = "".join(p.read_text(encoding="utf-8", errors="ignore")
                   for p in bundle.glob("index.*.js"))
    assert "`1s ease-in 0.5s`" in text and "transition:`opacity ${" in text
    assert '"data-stale":' in text


def test_monthly_editor_stays_solid_through_every_rerun():
    container = _rule(STALE)
    assert container["opacity"] == "1"
    assert container["transition"] == "none"
    assert "opacity:.75" not in CSS.replace(" ", "")
    assert _rule('.st-key-epc_workspace_monthly [data-testid="stExpander"] summary')["opacity"] == "1"


def test_override_is_scoped_to_first_party_editors():
    for line in CSS.splitlines():
        if "data-stale" in line and "{" in line:
            assert any(line.startswith(f".st-key-epc_workspace_{workflow} ")
                       for workflow in ("monthly", "purchase", "expense")), line


def test_purchase_and_expense_editors_stay_solid():
    for workflow in ("purchase", "expense"):
        prefix = f'.st-key-epc_workspace_{workflow}'
        rule = _rule(prefix + ' [data-testid="stElementContainer"][data-stale="true"]')
        assert rule == {"opacity": "1", "transition": "none"}
        assert _rule(prefix + ' [data-testid="stExpander"] summary')["opacity"] == "1"
