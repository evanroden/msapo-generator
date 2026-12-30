"""Owner decision 2026-12-29 (#1529): long dropdown labels wrap to
multiple lines instead of truncating.

The closed Streamlit selectbox value is a native single-line input and
cannot wrap, so the wrap applies to the labels that can: the tags of a
multiselect. The phone pager picker takes its own full row so its label has
the whole width.

The single-page layout's section bar keeps one line. Its Back and Next buttons
share the row, so a label that wrapped there would move them under a finger.
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / 'app'
NATIVE = (ROOT / 'native_controls.css').read_text()
INITIAL = (ROOT / 'workspace_initial.css').read_text()


def declarations(text, selector_fragment):
    return [body.replace(' ','') for selector, body in re.findall(r'([^{}]+)\{([^{}]*)\}', text)
            if selector_fragment in selector]


def test_multiselect_tag_labels_wrap_instead_of_truncating():
    rules = declarations(NATIVE, 'stMultiSelectTagsContainer')
    assert any('white-space:normal' in r and 'text-overflow:clip' in r
               and 'overflow-wrap:anywhere' in r for r in rules)


def test_a_multiselect_box_holds_the_bars_clearance_and_its_typing_line():
    """The focused line carries the clearance as its scroll margin, inside the
    box as well. In Streamlit's own box, 4.5 single-line labels high, a jump
    from a warning left as little as 15 % of that line in view."""
    rules = declarations(NATIVE, 'div:has(> [data-testid="stMultiSelectTagsContainer"])')
    assert any(r.strip().startswith('max-height:max(calc(var(--epc-nav-clearance,7.5rem)+4rem),') for r in rules)


def test_the_section_bar_beside_back_and_next_keeps_one_line():
    for selector in ('.epc-section-progress', '.epc-navigation-attention'):
        rules = declarations(INITIAL, selector)
        assert any('white-space:nowrap' in r and 'text-overflow:ellipsis' in r for r in rules), selector


def test_phone_pager_picker_takes_full_row_for_its_label():
    assert '@media (max-width: 560px)' in INITIAL
    rules = declarations(INITIAL, '_editor_page_select_')
    assert any('flex-basis:100%' in r for r in rules)
