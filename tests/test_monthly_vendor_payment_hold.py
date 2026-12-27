"""Synthetic payment-detail holds across Monthly page and output boundaries."""
from dataclasses import replace
from hashlib import sha256

import pymupdf
import pytest

from app.monthly_report_asset_review import approve_all_assets
from app.monthly_report_checks import preflight
from app.monthly_report_content_policy import page_fingerprint, page_status
from app.monthly_report_docx import assemble_docx, generate_report
from app.monthly_report_financial_policy import financial_output_gate
from app.monthly_report_model import (
    BlockSpec, ColumnSpec, ReportDraft, ReportPeriod, ReportSource, ReportTable, ResolvedBlock,
    SectionSpec, synthetic_profiles,
)
from app.monthly_report_preview import preview_report, section_preview_docx
from tests.conftest import requires_libreoffice


PAYMENT = "Synthetic service performed.\nBank account: 000000000"
PLAIN_PAYMENT = "SERVICE REPORT\nSynthetic pump inspected.\nPayment details:\nAccount number: 000000000"


def reviewed_page(text=PAYMENT):
    profile = synthetic_profiles()[0]
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        for index, line in enumerate(text.splitlines()):
            page.insert_text((40, 70 + 18 * index), line)
        image = page.get_pixmap().tobytes('png')
        raw = pdf.tobytes()
    digest = sha256(raw).hexdigest()
    source = ReportSource(digest, 'synthetic-vendor.pdf', digest, '.pdf',
                          facility=profile.facilities[0].title, page_texts=(text,),
                          selected_pages=(1,))
    source = replace(source, client_page_reviews=((1, page_fingerprint(source, 1)),))
    reference = f'{source.id}:1:{source.fingerprint}'
    asset = sha256(image).hexdigest() + '.png'
    block = approve_all_assets(ResolvedBlock(
        'improvements', 'This month', asset_hashes=(asset,), references=(reference,),
        asset_provenance=((asset, (reference,)),)))
    section = SectionSpec('activity', '2', 'Monthly Activity', (BlockSpec('improvements', 'pdf_pages'),))
    draft = ReportDraft(profile, ReportPeriod(2026, 9), 'Synthetic Editor',
                        (section,), (block,), sources=(source,))
    return draft, source, image


@pytest.mark.parametrize('text', [
    PAYMENT,
    PLAIN_PAYMENT,
    "Synthetic service performed.\nPayment\ndetails:\nAccount number: 000000000",
    "Synthetic service performed.\nPAYMENT INFORMATION\nAccount no.: 000000000",
    'Synthetic service performed.\nACH routing number:\n000000000',
    'Synthetic service performed.\nRemittance instructions:\nAccount #: 000000000',
    'Synthetic service performed.\nRemittance\nInstructions:\nAccount #: 000000000',
    'Synthetic service performed.\nBank\nAccount:\n000000000',
    'Synthetic service performed.\nBank\nAccount\nNumber\n000000000',
    'Synthetic service performed.\nRouting\nNumber\n000000000',
    'Synthetic service performed.\nPayment Instructions:\nAccount\nNumber\n000000000',
    'Synthetic service performed.\r\nBank\r\nAccount\r\nNo.\r\n000000000',
    'Synthetic service performed.\nBank details:\nAccount number: 000000000',
    'Synthetic service performed.\nBanking details:\nAccount number: 000000000',
    'Synthetic service performed.\nBank\ndetails:\nAccount number: 000000000',
    'Synthetic service performed.\nDirect deposit:\nAccount number: 000000000',
    'Synthetic service performed.\nPayment details - Account number: 000000000',
    'Synthetic service performed.\nPayment info:\nAccount: 000000000',
    'Synthetic service performed.\nPayment details:\nRouting: 000000000',
    'Synthetic service performed.\nChecking account: 000000000',
    'Synthetic service performed.\nSavings account number: 000000000',
])
def test_readable_payment_details_are_a_hard_output_hold(text):
    assert page_status(text)[0] == 'pricing'
    assert not financial_output_gate(text=text, destination='activity_summary').allowed
    assert not financial_output_gate(output_captions=(text,), destination='improvements').allowed


@pytest.mark.parametrize('text', [
    'Utility account number: 000000000. Pump tested at 80 psi.',
    'Work order 000000000. The service team inspected the valve.',
    'Payment details:\nUtility account number: 000000000. Pump tested at 80 psi.',
    'See payment details when available.\nAccount number: 000000000',
    'Payment details:\nNo bank details provided.\nAccount number: 000000000',
    'Payment information:\nWork order number: 000000000',
    'No payment instructions were included. Utility account number: 000000000.',
    'Utility\nAccount\nNumber\n000000000\nPump tested at 80 psi.',
    'Payment details:\nNo bank details provided.\nAccount\nnumber\n000000000',
    'Bank details:\nNo bank details provided.\nAccount number: 000000000',
    'Direct deposit form received. Utility account number: 000000000.',
    'Checking the utility account number: 000000000. Pump tested at 80 psi.',
])
def test_ordinary_technical_identifiers_do_not_become_payment_details(text):
    assert page_status(text)[0] == 'technical'
    assert financial_output_gate(text=text, destination='activity_summary').allowed


@pytest.mark.parametrize('text', [PAYMENT, PLAIN_PAYMENT,
                                  'Work\tBank account number\nSynthetic service\t000000000',
                                  'Synthetic service performed.\nBank\nAccount\nNumber\n000000000',
                                  'Synthetic service performed.\nPayment Instructions:\nAccount\nNumber\n000000000'])
def test_reviewed_payment_page_cannot_reach_any_client_output(text):
    draft, source, image = reviewed_page(text)
    decision = financial_output_gate(source=source, page=1, profile=draft.profile,
                                     destination='improvements')
    assert not decision.allowed
    # Section previews tolerate ordinary incomplete review; this is a hard
    # content hold and must still prevent the actual page from being assembled.
    assert any(check.code == 'pricing' and check.blocking for check in preflight(draft))
    loader = lambda reference: image
    with pytest.raises(ValueError):
        section_preview_docx(draft, 'activity', asset_loader=loader)
    with pytest.raises(ValueError):
        preview_report(draft, asset_loader=loader)
    with pytest.raises(ValueError):
        assemble_docx(draft, acknowledged_fingerprint=draft.fingerprint, asset_loader=loader)
    with pytest.raises(ValueError):
        generate_report(draft, acknowledged_fingerprint=draft.fingerprint, asset_loader=loader)


def test_uploaded_pdf_with_split_bank_label_is_held_after_exact_extraction(monkeypatch, tmp_path):
    from app import monthly_report_sources as sources

    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    profile = synthetic_profiles()[0]
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        for number, text in enumerate(('Synthetic service performed.', 'Bank', 'Account', 'Number', '000000000')):
            page.insert_text((40, 70 + 18 * number), text)
        raw = pdf.tobytes()
    content, _ = sources.ingest(profile, 'synthetic-split-vendor.pdf', raw)
    source = replace(content.source, facility=profile.facilities[0].title, selected_pages=(1,))
    fingerprint = page_fingerprint(source, 1)
    source = replace(source, client_page_reviews=((1, fingerprint),),
                     client_page_include_overrides=((1, fingerprint),))
    assert sources.source_bytes(profile, source) == raw
    assert page_status(source.page_texts[0])[0] == 'pricing'
    assert not financial_output_gate(source=source, page=1, profile=profile,
                                     destination='improvements').allowed


def test_direct_client_ar_exception_stays_confined_to_its_own_destination():
    draft, source, _ = reviewed_page()
    assert financial_output_gate(source=source, page=1, profile=draft.profile,
                                 destination='accounts_receivable_pdf').allowed
    assert not financial_output_gate(source=source, page=1, profile=draft.profile,
                                     destination='improvements').allowed


def test_legacy_financial_review_cannot_authorize_raw_payment_details():
    from app.monthly_report_financial_policy import ReviewedFinancialPage, SourceFinancialReview
    from app.monthly_report_mbcx_financial_pages import (
        FINANCIAL_RECEIPT, SEMANTICS, financial_page_allowed, page_review_fingerprint, scope_for,
    )

    draft, source, _ = reviewed_page()
    authority = SourceFinancialReview(source.id, source.sha256, scope_for(draft.profile),
                                      'enfra_client_report', 'client')
    page = ReviewedFinancialPage(1, page_review_fingerprint(source, 1), authority.fingerprint, SEMANTICS)
    legacy = replace(source, financial_source_review=authority, financial_page_reviews=(page,),
                     client_page_reviews=((1, FINANCIAL_RECEIPT + page_fingerprint(source, 1)),))
    assert not financial_page_allowed(legacy, 1, draft.profile, 'mbcx_report')
    assert not financial_output_gate(source=legacy, page=1, profile=draft.profile,
                                     destination='mbcx_report').allowed


def test_new_financial_review_cannot_approve_a_payment_page(monkeypatch, tmp_path):
    from app import monthly_report_sources as sources
    from app.monthly_report_mbcx_financial_pages import SEMANTICS, page_review_fingerprint, review_pages

    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    profile = synthetic_profiles()[0]
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        page.insert_text((40, 70), 'Bank account: 000000000')
        raw = pdf.tobytes()
    content, _ = sources.ingest(profile, 'synthetic-payment.pdf', raw)
    source = replace(content.source, classification='MBCx', facility=profile.facilities[0].title)
    content = replace(content, source=source)
    with pytest.raises(ValueError, match='remittance'):
        review_pages(profile, content, (1,), source_confirmed=True,
                     visual_fingerprints=((1, page_review_fingerprint(source, 1)),),
                     financial_semantics=SEMANTICS)
    assert not content.source.financial_page_reviews


def test_payment_in_a_current_caption_revokes_an_otherwise_safe_page():
    draft, source, _ = reviewed_page('Synthetic service report. Pump tested.')
    assert financial_output_gate(source=source, page=1, profile=draft.profile,
                                 destination='improvements').allowed
    for caption in (PAYMENT, PLAIN_PAYMENT, 'Bank\nAccount\nNumber\n000000000'):
        assert not financial_output_gate(source=source, page=1, profile=draft.profile,
                                         destination='improvements', output_captions=(caption,)).allowed
    altered = replace(source, captions=((1, PLAIN_PAYMENT),))
    altered = replace(altered, client_page_reviews=((1, page_fingerprint(altered, 1)),))
    assert not financial_output_gate(source=altered, page=1, profile=draft.profile,
                                     destination='improvements').allowed


@pytest.mark.parametrize('extra', [False, True])
def test_payment_split_between_table_header_and_cell_is_blocked(extra):
    profile = synthetic_profiles()[0]
    columns = (ColumnSpec('service', 'Service'), ColumnSpec('account', 'Bank account'))
    row = ('Synthetic pump service', '000000000')
    block = ResolvedBlock('activity_summary', 'This month',
                          rows=() if extra else (row,),
                          extra_tables=(ReportTable(tuple(c.title for c in columns), (row,)),) if extra else ())
    section = SectionSpec('activity', '2', 'Monthly Activity',
                          (BlockSpec('activity_summary', 'table', columns=columns),))
    draft = ReportDraft(profile, ReportPeriod(2026, 9), 'Synthetic Editor', (section,), (block,))
    assert any(check.code == 'pricing' and 'remittance' in check.message for check in preflight(draft))
    with pytest.raises(ValueError, match='remittance'):
        section_preview_docx(draft, 'activity')
    with pytest.raises(ValueError, match='remittance'):
        assemble_docx(draft, acknowledged_fingerprint=draft.fingerprint)


def test_utility_account_column_does_not_create_a_payment_hold():
    from app.monthly_report_content_policy import table_has_payment_instructions
    assert not table_has_payment_instructions(('Utility account number', 'Reading'),
                                              (('000000000', '80 psi'),))


def test_vendor_packet_holds_payment_page_but_keeps_technical_neighbor():
    from app.monthly_report_auto_page_routing import route_pages
    from app.monthly_report_sources import SourceContent

    profile = synthetic_profiles()[0]
    texts = ('SERVICE REPORT\nSynthetic pump inspected.', PAYMENT)
    digest = sha256('\n'.join(texts).encode()).hexdigest()
    source = ReportSource(digest, 'synthetic-packet.pdf', digest, '.pdf',
                          facility=profile.facilities[0].title, page_texts=texts,
                          selected_pages=(1, 2))
    source = replace(source, client_page_reviews=tuple((n, page_fingerprint(source, n)) for n in (1, 2)),
                     client_page_include_overrides=((2, page_fingerprint(source, 2)),))
    first, second = route_pages((SourceContent(source),), profile)
    assert (first.action, first.destination) == ('ready', 'improvements')
    assert (second.action, second.destination) == ('blocked', None)
    assert not financial_output_gate(source=source, page=2, profile=profile,
                                     destination='improvements').allowed


def test_unreadable_page_still_requires_visual_review():
    draft, source, _ = reviewed_page()
    scan = replace(source, page_texts=('',), needs_vision=(1,), client_page_reviews=())
    assert not financial_output_gate(source=scan, page=1, profile=draft.profile,
                                     destination='improvements').allowed


def test_clean_technical_page_remains_exportable():
    from io import BytesIO
    from docx import Document

    draft, _, image = reviewed_page('SERVICE REPORT\nSynthetic pump inspected.')
    loader = lambda reference: image
    assert section_preview_docx(draft, 'activity', asset_loader=loader)
    word = assemble_docx(draft, acknowledged_fingerprint=draft.fingerprint, asset_loader=loader)
    assert len(Document(BytesIO(word)).inline_shapes) == 1


@requires_libreoffice
def test_clean_technical_page_reaches_actual_pdf():
    draft, _, image = reviewed_page('SERVICE REPORT\nSynthetic pump inspected.')
    package = generate_report(draft, acknowledged_fingerprint=draft.fingerprint,
                              asset_loader=lambda reference: image)
    assert package.pdf and package.pdf.startswith(b'%PDF-'), package.pdf_error
    with pymupdf.open(stream=package.pdf, filetype='pdf') as pdf:
        assert any(page.get_images() for page in pdf)


@requires_libreoffice
def test_reviewed_clean_content_agrees_in_section_full_word_and_pdf():
    from io import BytesIO
    from zipfile import ZipFile

    from docx import Document
    from PIL import Image

    from app.monthly_report_preview import preview_section

    draft, clean_source, _ = reviewed_page('SERVICE REPORT\nSynthetic pump inspected.')
    _, payment_source, _ = reviewed_page(PLAIN_PAYMENT)
    clean_image = BytesIO()
    Image.new('RGB', (90, 60), (14, 83, 229)).save(clean_image, format='PNG')
    selection = draft.blocks[0]
    stale_asset = selection.asset_hashes[0]
    asset = sha256(clean_image.getvalue()).hexdigest() + '.png'
    selection = replace(selection, asset_hashes=(asset,),
                        asset_provenance=((asset, dict(selection.asset_provenance)[stale_asset]),))
    selection = approve_all_assets(selection)
    accepted = 'Checked the synthetic pump.'
    summary = ResolvedBlock('activity_summary', 'This month', text=accepted)
    section = replace(draft.sections[0], blocks=(BlockSpec('activity_summary', 'text'), *draft.sections[0].blocks))
    # Keep both originals intact in the source list. Only one exact asset and
    # its source receipt may be used, even if the held source has a saved review.
    draft = replace(draft, sections=(section,), blocks=(summary, selection),
                    sources=(clean_source, replace(payment_source, selected_pages=())))

    def load(ref):
        assert ref == asset, 'Only the accepted source may reach a renderer'
        return clean_image.getvalue()

    section_pdf = preview_section(draft, 'activity', asset_loader=load).pdf
    full_preview = preview_report(draft, asset_loader=load).pdf
    pkg = generate_report(draft, acknowledged_fingerprint=draft.fingerprint, asset_loader=load)
    assert pkg.pdf, pkg.pdf_error
    finished = Document(BytesIO(pkg.docx))
    assert len(finished.inline_shapes) == 1
    assert sum(p.text == accepted for p in finished.paragraphs) == 1
    with ZipFile(BytesIO(pkg.docx)) as z:
        assert not any(name.startswith('word/embeddings/') for name in z.namelist())
        for name in z.namelist():
            if name.endswith('.xml'):
                part = z.read(name)
                assert b'Payment details:' not in part and b'Account number:' not in part
    for output in (section_pdf, full_preview, pkg.pdf):
        with pymupdf.open(stream=output, filetype='pdf') as pdf:
            has_approved_color = False
            for page in pdf:
                pix = page.get_pixmap(matrix=pymupdf.Matrix(0.5, 0.5), alpha=False)
                colors = Image.frombytes('RGB', (pix.width, pix.height), pix.samples).getcolors(200000)
                assert colors is not None
                has_approved_color |= any(count > 50 and r < 35 and 60 < g < 105 and b > 200
                                          for count, (r, g, b) in colors)
            assert has_approved_color
    assert draft.sources[1].sha256 == payment_source.sha256
    assert draft.sources[1].page_texts == payment_source.page_texts
