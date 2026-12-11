"""Zero visible busy time: no gray-out, dimming or running icon on reruns."""
import re
from pathlib import Path
from types import SimpleNamespace

from app import web_ui, workspace_save_controls as controls

ROOT = Path(__file__).resolve().parents[1]
CSS = (ROOT / "app" / "no_busy_state.css").read_text(encoding="utf-8")


def _declarations(selector):
    for match in re.finditer(r"([^{}]+)\{([^}]*)\}", CSS):
        selectors = [part.strip() for part in match.group(1).split(",")]
        if any(selector == part.split("*/")[-1].strip() for part in selectors):
            return match.group(2).replace(" ", "")
    raise AssertionError(selector)


def test_rule_is_injected_on_every_page():
    assert CSS in web_ui.CUSTOM_CSS
    assert "<style>" in web_ui.CUSTOM_CSS


def test_stale_elements_never_dim_anywhere():
    for selector in ('.stApp [data-stale="true"]',
                     '.stApp [data-testid="stElementContainer"][data-stale="true"]',
                     '.stApp [data-testid="stExpander"] details',
                     '.stApp [data-testid="stExpander"] summary',
                     '.stApp [data-testid="stTabs"] [role="tablist"]'):
        rule = _declarations(selector)
        assert "opacity:1!important" in rule and "transition:none!important" in rule


def test_running_indicator_is_hidden_but_not_connection_state():
    for icon in ("stStatusWidgetRunningIcon", "stStatusWidgetRunningManIcon"):
        assert "visibility:hidden!important" in _declarations(
            f'.stApp [data-testid="stStatusWidget"]:has([data-testid="{icon}"])')
    assert '[data-testid="stStatusWidget"] {' not in CSS
    assert '[data-testid="stStatusWidget"]{' not in CSS


class _Queue:
    def __init__(self, pending=False, error=None):
        self.value = SimpleNamespace(pending=pending, error=error, cleared=False, revision=1)

    def status(self):
        return self.value


def _control(**queue):
    return controls.Controls("a" * 32, "purchase", SimpleNamespace(active=True, revision=1),
                             queue=_Queue(**queue) if queue is not None else None)


def test_idle_saved_work_does_not_poll():
    assert not controls._needs_watch(_control())
    idle = controls.Controls("a" * 32, "purchase", SimpleNamespace(active=False, revision=0))
    assert not controls._needs_watch(idle)


def test_watch_runs_only_while_saving_clearing_or_failed():
    assert controls._needs_watch(_control(pending=True))
    assert controls._needs_watch(_control(error=OSError("synthetic")))
    clearing = _control()
    clearing.clearing = True
    assert controls._needs_watch(clearing)
