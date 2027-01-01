"""Synthetic payment canaries stay out of optional reader requests."""
from dataclasses import asdict, replace
import json

import pytest

from app import monthly_report_ai as ai
from app.monthly_report_activity_notes_draft import draft_request
from app.monthly_report_content_policy import source_has_payment_instructions, technical_source_text
from app.monthly_report_model import EvidenceFact, ReportPeriod, ReportSource, synthetic_profiles


TECH = 'Inspected synthetic pump P-42 at 128 psi.'
SECRET = '123456789'
PAYMENT_BLOCKS = (
    'Bank account: ' + SECRET,
    'Payment instructions:\nAccount #: ' + SECRET,
    'Bank\naccount: ' + SECRET,
    'Wire instructions:\nAccount number\n' + SECRET,
    'Payment details:\nAccount number: ' + SECRET,
    'Bank\nAccount\nNumber\n' + SECRET,
    'Routing\nNumber\n' + SECRET,
    'Payment instructions:\nAccount\nNumber\n' + SECRET,
)


def source(text):
    return ReportSource('a' * 64, 'synthetic-vendor.pdf', 'a' * 64, '.pdf', page_texts=(text,))


@pytest.mark.parametrize('payment', PAYMENT_BLOCKS)
def test_reader_and_notes_preserve_separate_work_but_remove_payment(payment):
    original = source(TECH + '\n' + payment)
    before = asdict(original)
    assert source_has_payment_instructions(original.page_texts[0])
    for allow_contact in (False, True):
        safe = technical_source_text(original.page_texts[0], allow_contact=allow_contact)
        assert TECH in safe and SECRET not in safe
    _, parts = ai.extraction_request(original, (1,))
    sent = json.loads(parts[0]['text'].rsplit('\n', 1)[1])['pages'][0]['text']
    assert TECH in sent and SECRET not in sent
    notes, notices, safe = draft_request(original.page_texts[0])
    assert TECH in safe and SECRET not in str(notes)
    assert any('Payment' in notice for notice in notices)
    assert asdict(original) == before


def test_unrelated_technical_account_is_not_treated_as_payment():
    text = TECH + '\nUtility account: ' + SECRET
    assert not source_has_payment_instructions(text)
    assert SECRET in technical_source_text(text)


def test_banking_table_is_held_from_the_reader_but_its_page_prints():
    from app.monthly_report_content_policy import page_allowed, page_fingerprint, page_status
    text = 'Work\tBank account number\n' + TECH + '\t123-45-6789'
    assert source_has_payment_instructions(text)
    assert page_status(text)[0] == 'technical'
    assert technical_source_text(text) == ''
    original = source(text)
    reviewed = replace(original, selected_pages=(1,), client_page_reviews=((1, page_fingerprint(original, 1)),))
    assert page_allowed(reviewed, 1)
    with pytest.raises(ValueError, match='No readable text'):
        ai.extraction_request(original, (1,))


def test_utility_account_table_is_not_a_banking_table():
    text = 'Reading\tUtility account number\n128 psi\t123-45-6789'
    assert not source_has_payment_instructions(text)


@pytest.mark.parametrize('prefix', ['Payment instructions:', 'Bank account: 987654321'])
def test_multiple_account_fields_under_one_payment_context_are_held(prefix):
    text = prefix + '\nAccount #: ' + SECRET + '\nAccount #: 246802468\n' + TECH
    result = technical_source_text(text)
    assert SECRET not in result and '246802468' not in result
    assert TECH in result


def test_payment_only_cannot_become_a_reader_or_notes_request():
    original = source(PAYMENT_BLOCKS[1])
    with pytest.raises(ValueError, match='No readable text'):
        ai.extraction_request(original, (1,))
    with pytest.raises(ValueError, match='price-free Activity notes'):
        draft_request(original.page_texts[0])


def test_native_activity_does_not_automatically_publish_a_payment_page_excerpt():
    from app.monthly_report_sources import SourceContent
    from app.monthly_report_structured_uploads import native_update
    original = source('Bank account: ' + SECRET + '\n' + TECH)
    updated = native_update((SourceContent(original, ()),), 'activity_summary')
    assert not updated.text and not updated.references


def test_native_activity_keeps_a_clean_neighboring_page():
    from app.monthly_report_sources import SourceContent
    from app.monthly_report_structured_uploads import native_update
    original = replace(source('Bank account: ' + SECRET + '\n' + TECH),
                       page_texts=('Bank account: ' + SECRET + '\n' + TECH,
                                   'Inspected pump P-TEST-42 at 128 psi.'))
    updated = native_update((SourceContent(original, ()),), 'activity_summary')
    assert 'Inspected pump P-TEST-42' in updated.text and SECRET not in updated.text
    assert len(updated.references) == 1 and ':2:' in updated.references[0]


def test_native_activity_holds_a_bank_column_from_table_metadata():
    from app.monthly_report_sources import SourceContent, SourceTable
    from app.monthly_report_structured_uploads import native_update
    original = replace(source(TECH), suffix='.csv')
    table = SourceTable('Sheet', ('Work performed', 'Bank account'), ((TECH, SECRET),))
    updated = native_update((SourceContent(original, (table,)),), 'activity_summary')
    assert not updated.text and not updated.references


@pytest.mark.parametrize('payment', ['Bank account: ', 'Payment details:\nAccount number: '])
def test_section_reader_holds_mixed_page_but_keeps_a_clean_neighbor(payment):
    from app.monthly_report_pre_model_routing import choose_reader_pages
    from app.monthly_report_sources import SourceContent
    from app.monthly_report_structured_uploads import reader_notices, reader_request, reader_update
    clean = 'Inspected pump P-TEST-42 at 128 psi.'
    original = replace(source(TECH), page_texts=(TECH + '\n' + payment + SECRET, clean))
    content = SourceContent(original, ())
    assert choose_reader_pages(None, (content,), 'activity_summary') == ((original.id, 2),)
    assert any('not sent' in notice for notice in reader_notices((content,), 'activity_summary'))
    payload = reader_request(synthetic_profiles()[0], (content,), 'activity_summary')
    assert SECRET not in str(payload) and clean in str(payload)
    cached = {'items': [
        {'source': original.id, 'page': 1, 'text': TECH, 'row': []},
        {'source': original.id, 'page': 2, 'text': clean, 'row': []},
    ]}
    updated, _ = reader_update((content,), 'activity_summary', cached)
    assert clean in updated.text and TECH not in updated.text
    assert len(updated.references) == 1 and ':2:' in updated.references[0]


def test_section_reader_holds_banking_table_even_if_flattened_text_is_clean():
    from app.monthly_report_pre_model_routing import choose_reader_pages
    from app.monthly_report_sources import SourceContent, SourceTable
    original = replace(source(TECH), suffix='.csv')
    table = SourceTable('Sheet', ('Work performed', 'Bank account'), ((TECH, SECRET),))
    assert not choose_reader_pages(None, (SourceContent(original, (table,)),), 'activity_summary')


def test_contextual_account_cannot_be_accepted_or_reused_as_a_fact():
    original = source(TECH + '\n' + PAYMENT_BLOCKS[1])
    bad_quote = 'Account #: ' + SECRET
    value = {'facts': [{'page': 1, 'kind': 'action', 'text': bad_quote, 'quote': bad_quote}]}
    with pytest.raises(ValueError, match='payment instructions'):
        ai.normalize_facts(value, original, (1,), synthetic_profiles()[0], ReportPeriod(2026, 9))
    safe_value = {'facts': [{'page': 1, 'kind': 'action', 'text': TECH, 'quote': TECH}]}
    assert ai.normalize_facts(safe_value, original, (1,), synthetic_profiles()[0], ReportPeriod(2026, 9))
    good = EvidenceFact('good', original.id, 1, 'action', TECH, TECH)
    bad = EvidenceFact('bad', original.id, 1, 'action', bad_quote, bad_quote)
    saved = replace(original, facts=(bad, good))
    _, parts, facts = ai.drafting_request('activity_summary', (saved,), ReportPeriod(2026, 9))
    assert facts == (good,)
    assert SECRET not in str(parts)


def test_payment_details_in_model_hints_and_redraft_instruction_are_not_sent():
    original = source(TECH)
    good = EvidenceFact('good', original.id, 1, 'action', TECH, TECH)
    saved = replace(original, facts=(good,))
    payment = 'Bank account: ' + SECRET
    _, parts, _ = ai.drafting_request('activity_summary', (saved,), ReportPeriod(2026, 9),
                                      vendors=(payment,), tags=(payment,))
    assert SECRET not in str(parts)
    with pytest.raises(ValueError, match='pricing and private contacts'):
        ai.drafting_request('activity_summary', (saved,), ReportPeriod(2026, 9), instruction=payment)
