"""Compact navigation remains reachable without a full-width white overlay."""
import re
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]/'app'
CSS=(ROOT/'workspace_layout.css').read_text()
INITIAL=(ROOT/'workspace_initial.css').read_text()


def declarations(text, selector_fragment):
    return [body for selector,body in re.findall(r'([^{}]+)\{([^{}]*)\}',text) if selector_fragment in selector]


def test_monthly_wrapper_sticks_but_empty_area_passes_pointer_events():
    rules=declarations(CSS,':has(> .st-key-monthly_report_navigation)')
    assert rules and any('position:sticky' in r and 'pointer-events:none' in r for r in rules)


def test_control_capsule_has_bounded_width_and_remains_interactive():
    rules=declarations(INITIAL,'.epc-section-navigation')
    assert any('width:min(100%,25rem)' in r and '25rem' in r and 'pointer-events:auto' in r for r in rules)
    wrappers=declarations(INITIAL,'.st-key-monthly_report_navigation')
    assert any('background:transparent' in r and 'border:0' in r for r in wrappers)


def test_review_controls_are_fixed_compact_and_reference_can_stick():
    assert any('position:fixed' in r and '25rem' in r for r in declarations(CSS,'.epc-section-navigation'))
    assert any('position:sticky' in r for r in declarations(CSS,'.epc-workspace-reference'))


def test_progress_absorbs_attention_width_without_moving_next():
    assert any('flex:1 1 0' in rule for rule in declarations(INITIAL,'.epc-section-progress'))


def test_attention_leaves_room_for_section_progress_on_small_screens():
    assert any('max-width:38%' in rule for rule in declarations(INITIAL,'.epc-navigation-attention'))


LAYOUT_JS=(ROOT/'workspace_layout.js').read_text()


def test_scroll_containers_reserve_pager_clearance():
    # Browser-driven scrolls (Tab focus, anchor jumps, scrollIntoView) must
    # land below the sticky pager, not underneath it.
    rules=declarations(CSS,'[data-testid="stMain"]:has(.epc-workspace)')
    assert any('scroll-padding-top:var(--epc-nav-clearance' in r for r in rules)
    confined=declarations(CSS,'data-epc-mode="tabletop"')
    assert any('scroll-padding-top:var(--epc-nav-clearance' in r for r in confined)


def test_sections_and_review_clear_the_sticky_pager():
    # Container scroll-padding covers every target inside it; a matching
    # scroll-margin on the targets would double-count the clearance.
    assert not any('scroll-margin-top:var(--epc-nav-clearance' in r
                   for r in declarations(CSS,'st-key-epc_pair_'))
    assert not any('scroll-margin-top:var(--epc-nav-clearance' in r
                   for r in declarations(CSS,'report-section-'))
    review=declarations(CSS,'#report-review')
    assert not any('scroll-margin-top' in r for r in review)
    # No padding on the subheader itself: that would open a gap under the
    # heading instead of trailing room after the Review content.
    assert not any('padding-bottom' in r for r in review)
    # End-of-page scroll room: the last Review lines must be able to scroll
    # above the fixed pager instead of ending underneath it.
    # A trailing spacer, not a margin on the last block or container padding: replacing the
    # container's own bottom padding shrinks the measured layout height
    # at workspace mount and moves first-paint geometry.
    page=declarations(CSS,'[data-testid="stMainBlockContainer"]:has(.epc-workspace)::after')
    assert any('height:var(--epc-nav-clearance' in r for r in page)
    assert not declarations(CSS,'> :last-child')
    container=declarations(CSS,'[data-testid="stMainBlockContainer"]:has(.epc-workspace)')
    assert not any('padding-bottom' in r for r in container)


def test_compact_preview_clearance_is_not_applied_twice():
    # --epc-preview-top already includes the pager height, and the scroll
    # container now adds --epc-nav-clearance of padding; the reference
    # margin must subtract the padding so the total stays preview-top.
    rules=declarations(CSS,'st-key-epc_reference_')
    assert any('calc(var(--epc-preview-top,7.5rem) - var(--epc-nav-clearance,7.5rem))' in r
               for r in rules)


def test_layout_adapter_publishes_measured_pager_clearance():
    assert "scrollport.style.setProperty?.('--epc-nav-clearance'" in LAYOUT_JS
    assert "removeProperty?.('--epc-nav-clearance')" in LAYOUT_JS
