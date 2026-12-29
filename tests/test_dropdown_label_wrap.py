"""Owner decision 2026-12-29 (#1529): long dropdown labels wrap to
multiple lines instead of truncating.

The closed Streamlit selectbox value is a native single-line input and
cannot wrap, so the wrap applies to every label surface that can: open
multiselect tags and the Monthly navigator's section
progress / attention labels. The phone pager picker takes its own full
row so its label has the whole width.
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


def test_section_progress_and_attention_labels_wrap():
    for selector in ('.epc-section-progress', '.epc-navigation-attention'):
        rules = declarations(INITIAL, selector)
        assert rules and not any('white-space:nowrap' in r for r in rules), selector
        assert not any('text-overflow:ellipsis' in r for r in rules), selector
        assert any('overflow-wrap:anywhere' in r for r in rules), selector


def test_phone_pager_picker_takes_full_row_for_its_label():
    assert '@media (max-width: 560px)' in INITIAL
    rules = declarations(INITIAL, '_editor_page_select_')
    assert any('flex-basis:100%' in r for r in rules)
