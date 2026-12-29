"""Saved proposals wait for explicit carry-over, then need new decisions."""
from dataclasses import replace
from io import BytesIO

from docx import Document
import pytest

from app import monthly_report_library as library
from app.monthly_report_checks import preflight
from app.monthly_report_clear_section import clear_section
from app.monthly_report_docx import assemble_docx
from app.monthly_report_followups import carry_over_proposals, confirmation
from app.monthly_report_model import (ReportDraft, ReportFollowUp, ReportPeriod,
                                      ResolvedBlock, default_sections, synthetic_profiles)
from app.monthly_report_setup import start_report_month


def _prior():
    period = ReportPeriod(2026, 9)
    section = next(section for section in default_sections() if section.key == 'proposals')
    pending = ReportFollowUp('pending-id', 'proposal', 'Synthetic actuator', '2026-08',
                             status='pending', update_period='2026-08')
    pending = replace(pending, reviewed_fingerprint=confirmation(pending, period))
    declined = ReportFollowUp('declined-id', 'proposal', 'Synthetic fan', '2026-09',
                              status='declined')
    excluded = ReportFollowUp('excluded-id', 'proposal', 'Synthetic omitted item', '2026-09',
                              status='pending', included=False)
    return ReportDraft(synthetic_profiles()[0], period, 'Synthetic reviewer', (section,),
                       (ResolvedBlock('proposals', 'This month'),),
                       follow_ups=(pending, declined, excluded), synthetic=True)


def test_saved_rollover_retains_original_dates_and_requires_new_decisions(monkeypatch, tmp_path):
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    original = _prior()
    library.save_snapshot(original, expected_revision=0)
    october = start_report_month(original, ReportPeriod(2026, 10))
    assert [(item.key, item.included, item.carryover_candidate) for item in october.follow_ups] == [
        ('pending-id', False, True), ('declined-id', False, True),
        ('excluded-id', False, False)]
    assert october.follow_ups[0].carried_from == '2026-08'
    assert october.follow_ups[0].update_period == '2026-09'  # confirmed in the saved September report
    assert october.follow_ups[1].update_period == ''  # no confirmation was recorded
    assert not any(item.reviewed_fingerprint for item in october.follow_ups)
    assert not [item for item in preflight(october)
                if item.code == 'follow_up' and item.blocking]
    waiting = Document(BytesIO(assemble_docx(
        october, acknowledged_fingerprint=october.fingerprint)))
    waiting_words = '\n'.join(paragraph.text for paragraph in waiting.paragraphs)
    assert 'None' in waiting_words and 'Synthetic actuator' not in waiting_words

    october = carry_over_proposals(october)
    assert [(item.included, item.carryover_candidate) for item in october.follow_ups] == [
        (True, False), (True, False), (False, False)]
    assert sum(item.code == 'follow_up' and item.blocking for item in preflight(october)) >= 2
    with pytest.raises(ValueError, match='Confirm this proposal'):
        assemble_docx(october, acknowledged_fingerprint=october.fingerprint)

    confirmed = replace(october, follow_ups=tuple(
        replace(item, reviewed_fingerprint=confirmation(item, october.period)) if item.included else item
        for item in october.follow_ups))
    output = Document(BytesIO(assemble_docx(confirmed, acknowledged_fingerprint=confirmed.fingerprint)))
    words = '\n'.join(paragraph.text for paragraph in output.paragraphs)
    assert words.count('Synthetic actuator') == words.count('Synthetic fan') == 1
    assert 'Synthetic omitted item' not in words
    november = start_report_month(confirmed, ReportPeriod(2026, 11))
    assert start_report_month(november, november.period) == november
    assert [item.key for item in november.follow_ups] == [item.key for item in october.follow_ups]
    assert november.follow_ups[0].carried_from == '2026-08'
    assert november.follow_ups[0].update_period == '2026-10'
    assert november.follow_ups[1].update_period == '2026-10'
    assert not any(item.reviewed_fingerprint for item in november.follow_ups)
    assert [(item.included, item.carryover_candidate) for item in november.follow_ups] == [
        (False, True), (False, True), (False, False)]
    cleared, _ = clear_section(november, {block.key: block for block in november.blocks}, 'proposals', 'prior')
    assert not any(item.included or item.carryover_candidate for item in cleared.follow_ups)
    assert library.load_snapshot(original.profile.contract, original.profile.key, original.period).draft == original
