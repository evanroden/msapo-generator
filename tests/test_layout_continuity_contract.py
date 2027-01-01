"""The continuity check covers every layout, and judges the fold by its direction (#305)."""
from pathlib import Path

import pytest

from app import form_pages
from scripts import workspace_layout_continuity as continuity
from scripts import workspace_page_changes as page_changes

ROOT = Path(__file__).resolve().parents[1]


def test_every_layout_and_every_kind_of_fold_answer_is_visited():
    assert {shape[4] for shape in continuity.SHAPES} == {'wide', 'book', 'tabletop', 'compact', None}
    # No answer, an empty one, two usable screens and an unusable pair.
    assert {None if shape[3] is None else len([side for side in shape[3] if side['width']])
            for shape in continuity.SHAPES} == {None, 0, 1, 2}
    assert min(shape[1] for shape in continuity.SHAPES) == 320


@pytest.mark.parametrize('box, across, side', [
    ({'left': 80, 'right': 800, 'top': 70, 'bottom': 105}, 'x', 0),
    ({'left': 866, 'right': 1360, 'top': -230, 'bottom': 590}, 'x', 1),  # follows the scroll
    ({'left': 80, 'right': 840, 'top': 70, 'bottom': 105}, 'x', None),  # over the gap
    ({'left': 866, 'right': 1360, 'top': -800, 'bottom': 60}, 'x', None),  # scrolled out of sight
    ({'left': 10, 'right': 1400, 'top': 420, 'bottom': 880}, 'y', 1),
    ({'left': 10, 'right': 1400, 'top': 300, 'bottom': 460}, 'y', None),
])
def test_a_box_counts_only_on_the_side_that_shows_it(box, across, side):
    sides = continuity.BOOK if across == 'x' else continuity.TABLETOP
    seen = [index for index, segment in enumerate(sides) if continuity._on_one_side(box, segment, across)]
    assert seen == ([] if side is None else [side])


def test_the_check_opens_the_forms_as_people_do():
    runner = (ROOT / 'scripts' / 'qa_layout_continuity.py').read_text()
    assert "EPC_FORM_PAGES='1', EPC_MONTHLY_PAGED_EDITOR='1'" in runner
    assert ('scope', 'Scope') in form_pages.PAGES['purchase']
    assert ('review', 'Expenses and coding') in form_pages.PAGES['expense']
    workflow = (ROOT / '.github' / 'workflows' / 'unsaved-entry-continuity.yml').read_text()
    assert 'python scripts/qa_layout_continuity.py' in workflow and 'chromium webkit' in workflow


def frame(name, *pages, controls=(), columns=None):
    return {'name': name, 'pages': list(pages), 'controls': list(controls), 'columns': columns}


OLD = frame('1 of 2', 'one', controls=['Heading one', 'Add photos', 'Save'], columns=[500, 440])
NEW = frame('2 of 2', 'two', controls=['Heading two', 'Edit chart', 'Save'], columns=[500, 440])


@pytest.mark.parametrize('between, fault', [
    ([], None),
    ([{**OLD, 'name': '2 of 2'}], None),  # the old page stays until the new one is there
    ([{**OLD, 'name': '2 of 2'}, frame('2 of 2')], None),
    ([frame('2 of 2', 'two', controls=['Heading two'])], None),  # still arriving
    ([{**OLD, 'name': '2 of 2'}, OLD], 'the name went back'),
    ([frame('2 of 2', 'one', 'two')], 'two pages at once'),
    ([frame('2 of 2', 'two', controls=['Heading two', 'Add photos'])], 'left from the page before'),
    ([{**NEW, 'columns': [470, 410]}], 'the columns moved'),
])
def test_a_page_change_is_judged_frame_by_frame(between, fault):
    wrong = page_changes.judge([OLD, *between, NEW])
    assert [line.split(':')[0] for line in wrong] == ([fault] if fault else [])


def test_every_form_is_taken_through_its_page_changes():
    runner = (ROOT / 'scripts' / 'qa_layout_continuity.py').read_text()
    assert 'page_changes.open_alone(page, steps.pages, steps.turns(page))' in runner
    assert '((1440, 900), (390, 844))' in runner
    workflow = (ROOT / '.github' / 'workflows' / 'unsaved-entry-continuity.yml').read_text()
    for path in ('scripts/workspace_page_changes.py', 'app/monthly_report_guided.py'):
        assert workflow.count(f"- '{path}'") == 2, path
