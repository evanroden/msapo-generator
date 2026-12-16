"""The one proved AR derivative of the installed legacy ENFRA master.

The ordinary upload path is unchanged. This path is not a general Word repair:
no file, drawing, footer or hash outside this exact pair can use it.
"""
from dataclasses import replace
from hashlib import file_digest
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

PARENT = 'c02378c506204d294054e0660a9d84a175e19b55e6d68257a1a74991655362de'
SUCCESSOR = '8c47ea767307ba35f5374d2512ce21fc8b6c6d7b93440ff1d625e298c8c6afbc'
POLICY = 'enfra-master-ar-contents-divider-v1'
AR = 'accounts_receivable'
PART = 'word/document.xml'


def _digest(path):
    with path.open('rb') as stream:
        return file_digest(stream, 'sha256').hexdigest()


def _checked_parent(profile):
    from app import monthly_report_designs as designs
    metadata = designs._metadata(profile, SUCCESSOR)
    if (metadata.get('source_sha256') != SUCCESSOR or metadata.get('hash') != SUCCESSOR
            or metadata.get('derived_from') != PARENT or metadata.get('derivation') != POLICY
            or metadata.get('working_sha256') or 'companion_sha256' in metadata):
        raise ValueError('The Accounts Receivable design evidence is unavailable.')
    parent = SimpleNamespace(contract=profile.contract, template=designs.MASTER_PREFIX + PARENT)
    # The native caller already validates the selected successor bytes.
    parent_source = designs.source_for(parent)
    if designs.render_source_for(parent) != parent_source:
        raise ValueError('The Accounts Receivable design must use its verified original parent.')
    return replace(profile, template=parent.template) if hasattr(profile, "section_order") else parent


def project_for_render(draft, section_key=None):
    """AR off uses the original parent geometry, never a deletion/reflow pass.

    This is a transient render projection. Drafts, their review fingerprints,
    report content unrelated to AR, version records and stored pins are not edited.
    """
    from app.monthly_report_designs import MASTER_PREFIX
    if draft.profile.template != MASTER_PREFIX + SUCCESSOR:
        return draft
    parent = _checked_parent(draft.profile)
    section_present = (any(sec.key == AR and sec.included for sec in draft.sections)
                       if draft.sections else AR in draft.profile.section_order)
    if (section_present and AR not in draft.omitted_sections
            and AR not in draft.profile.excluded_sections):
        return draft
    if section_key == AR:
        raise ValueError('Include Accounts Receivable before previewing its section.')
    from app.monthly_report_model import optional_sections
    ar_keys = {block.key for section in optional_sections() if section.key == AR for block in section.blocks}
    ar_keys.add('divider_' + AR)
    return replace(draft,
        profile=replace(parent, section_order=tuple(k for k in parent.section_order if k != AR),
                        excluded_sections=tuple(k for k in parent.excluded_sections if k != AR)),
        sections=tuple(s for s in draft.sections if s.key != AR),
        blocks=tuple(b for b in draft.blocks if b.key not in ar_keys),
        omitted_sections=tuple(key for key in draft.omitted_sections if key != AR))


def install_verified_successor(source: Path, *, actor, expected_revision):
    """Prepare one reviewed package under a revision check; never accept an arbitrary upload."""
    from app import monthly_report_designs as designs, monthly_report_library as library
    from app.monthly_report_import import inspect_docx
    from app.monthly_report_native_package import passive_docx
    from app.monthly_report_objects import store_file
    actor = library._confirmation(actor, True)
    source = Path(source)
    candidate = inspect_docx(source)
    if candidate.sha256 != SUCCESSOR:
        raise ValueError('This is not the verified Accounts Receivable successor.')
    passive_docx(source)
    root = library._root() / 'designs' / 'master'
    with library._locked(root):
        current = designs.master_state()
        if current['revision'] != expected_revision:
            raise library.RevisionConflict('The master design changed. Reopen design settings before updating it.')
        if current['default'] != PARENT:
            raise ValueError('The current master is not the verified Accounts Receivable parent.')
        parent = SimpleNamespace(contract='', template=designs.MASTER_PREFIX + PARENT)
        before = designs.source_for(parent)
        if designs.render_source_for(parent) != before or designs._metadata(parent, PARENT).get('companion_sha256'):
            raise ValueError('The current master uses a different verified render source.')
        with ZipFile(before) as original, ZipFile(source) as derived:
            names = original.namelist()
            if (names != derived.namelist() or len(names) != len(set(names))
                    or [n for n in names if original.read(n) != derived.read(n)] != [PART]):
                raise ValueError('The successor changed a package part outside its approved section edit.')
        order = designs._inspection_order(candidate)
        previous = designs.master_section_order(parent)
        index = previous.index('proposals')
        if AR in previous or order != (*previous[:index], AR, *previous[index:]):
            raise ValueError('The successor changed the master section order unexpectedly.')
        if _digest(source) != SUCCESSOR:
            raise ValueError('The candidate changed during inspection.')
        store_file(root / (SUCCESSOR + '.docx'), source)
        if _digest(root / (SUCCESSOR + '.docx')) != SUCCESSOR:
            raise ValueError('The stored successor did not match its verified receipt.')
        library._atomic_write(root / 'metadata' / (SUCCESSOR + '.json'), library._store_json_bytes({
            'schema': 1, 'hash': SUCCESSOR, 'source_sha256': SUCCESSOR,
            'section_order': order, 'derived_from': PARENT, 'derivation': POLICY}))
        return designs._advance_existing_master(root, current, SUCCESSOR, actor)
