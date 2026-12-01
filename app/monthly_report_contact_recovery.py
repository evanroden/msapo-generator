"""Explicit recovery for old editable contacts on picture-only Word layouts.

The native renderer intentionally refuses a table without a verified native
table prototype.  This module does not create a prototype or relax that rule.
It lets an operator choose one *source* picture, verifies and restores that
picture, and preserves the old typed rows outside the rendered block.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, replace
from hashlib import sha256
import re

from app import monthly_report_library as library
from app.monthly_report_asset_instances import new_asset_instance, with_asset_instances
from app.monthly_report_model import LegacyContactRecovery


@dataclass(frozen=True)
class ContactPageCandidate:
    """An unlabelled source occurrence the operator may inspect and choose."""
    id: str
    label: str


def needs_legacy_contact_recovery(block) -> bool:
    """Return true only for the old, picture-free conversion state.

    Mixed source content is deliberately excluded: choosing a new source page
    must never silently replace a picture that still belongs to current report
    content.
    """
    return (
        block.key == "contact_matrix"
        and block.contact_recovery is None
        and not block.asset_hashes
        and not block.org_nodes
        and not block.ai_paragraphs
        and bool(block.rows or block.extra_tables)
    )


@contextmanager
def _source_items(draft):
    """Yield the verified original inspection and source-bound candidates."""
    from app.monthly_report_import import MAX_DOCX_BYTES, inspect_docx, is_logo_artwork
    from app.monthly_report_operational_source import (
        lookup_original,
        original_reference,
    )
    from app.monthly_report_source_view_runtime import _file_digest, render_operation

    # A legacy recovery is tied to the uploaded report that created this
    # draft.  Do not borrow a currently selected master or another contract's
    # source merely because it happens to have organization pictures.
    expected_digest = draft.profile.imported_from
    if not isinstance(expected_digest, str) or not re.fullmatch(r"[0-9a-f]{64}", expected_digest):
        raise ValueError("The original uploaded report is unavailable. Download the contact cells and notes before replacing this page.")
    original = library._profile_path(draft.profile.contract, draft.profile.key) / "imports" / (expected_digest + ".docx")
    library._qa_path_guard(original)
    if not original.is_file():
        raise ValueError("The original uploaded report is unavailable. Download the contact cells and notes before replacing this page.")
    with render_operation(draft, source_path=original) as operation:
        if operation.original is None:
            raise ValueError("The original uploaded report is unavailable. Download the contact cells and notes before replacing this page.")
        inspection = (operation.view.original_inspection if operation.view is not None
                      else inspect_docx(operation.original))
        if inspection.sha256 != expected_digest:
            raise ValueError("The original uploaded report changed. Your contact cells and notes are unchanged.")
        grouped = {}
        for item in inspection.items:
            grouped.setdefault((item.part, item.position), []).append(item)
        result = []
        for item in inspection.items:
            if (item.kind != "image" or item.part != "word/document.xml"
                    or item.section != "organization" or is_logo_artwork(item)
                    or item.suggested_slot.startswith("divider_")):
                continue
            # Retaining an image beside source text/table content would let a
            # recovery carry an unreviewed mixed page forward.  Only a pure,
            # one-picture source paragraph is eligible.
            payload = [peer for peer in grouped[(item.part, item.position)]
                       if peer.kind in ("text", "table", "image")]
            if payload != [item]:
                continue
            if operation.view is not None:
                _, rendered = lookup_original(operation.view, item.id)
                if rendered is None or rendered.kind != "image":
                    continue
                reference = original_reference(operation.view.rendition_inspection, rendered, operation.view)
            else:
                reference = f"docx:{inspection.sha256}:{item.id}"
            result.append((item, reference, operation.view))
        if not result:
            raise ValueError("The uploaded report has no safe picture-only organization page to restore. Download the contact cells and notes before changing this block.")
        # All returned values are immutable records; no source path or view is
        # retained after the operation closes.
        yield inspection, tuple(result), operation.original
        if _file_digest(original, MAX_DOCX_BYTES) != expected_digest:
            raise ValueError("The original uploaded report changed during contact recovery. Your contact cells and notes are unchanged.")


def available_contact_page_candidates(draft) -> tuple[ContactPageCandidate, ...]:
    """List neutral source-picture choices without assigning a contact role."""
    with _source_items(draft) as (_, candidates, _):
        return tuple(ContactPageCandidate(item.id, f"Organization picture {number}")
                     for number, (item, _, _) in enumerate(candidates, 1))


@contextmanager
def _selected_source_item(draft, selected_id):
    if not isinstance(selected_id, str) or not selected_id:
        raise ValueError("Choose one original organization picture before restoring the contact page.")
    with _source_items(draft) as (inspection, candidates, path):
        selected = next(((item, reference, view) for item, reference, view in candidates
                         if item.id == selected_id), None)
        if selected is None:
            raise ValueError("The selected original picture is no longer available. Inspect the current source and choose it again.")
        yield inspection, path, *selected


def preview_contact_page_candidate(draft, selected_id):
    """Read a bounded preview of an explicit candidate, never an inferred one."""
    from app.monthly_report_import import read_import_image

    with _selected_source_item(draft, selected_id) as (_, path, item, _, view):
        image = read_import_image(path, item, line_art=True, preview=True, source_view=view)
    return image


def restore_legacy_contact_page(draft, block, selected_id: str, assets: dict[str, bytes]):
    """Restore one checked source picture and retain the old typed input.

    The returned block has no active text/table data, so generation still
    reaches the ordinary native-layout proof rather than a synthetic table.
    The new picture is unreviewed and must complete the normal picture review.
    """
    if not needs_legacy_contact_recovery(block):
        raise ValueError("Only a picture-free legacy contact table can be restored this way. Current contact pages and mixed content are unchanged.")
    from app.monthly_report_contact_capability import can_create_contact_fields
    if can_create_contact_fields(draft):
        raise ValueError("This saved report design already has native contact-table geometry. Its current contact rows are unchanged.")
    from app.monthly_report_import import read_import_image

    with _selected_source_item(draft, selected_id) as (_, path, item, source_reference, view):
        image = read_import_image(path, item, line_art=True, source_view=view)
    asset = library.asset_reference(image.data, image.extension)
    assets[asset] = image.data
    recovery = LegacyContactRecovery(block.text, block.rows, block.extra_tables)
    restored = replace(
        block,
        source="Last month",
        text="",
        rows=(),
        extra_tables=(),
        asset_hashes=(asset,),
        asset_captions=(item.text,),
        references=(source_reference,),
        reviewed_fingerprint="",
        client_reviewed_fingerprint="",
        client_asset_reviews=(),
        asset_provenance=(),
        asset_instances=(),
        contact_recovery=recovery,
    )
    return with_asset_instances(
        restored,
        (new_asset_instance(asset, (source_reference,), source_caption=item.text),),
    )


def render_legacy_contact_recovery(draft, block, prefix, assets):
    """Render the deliberate in-app recovery, returning an unchanged/new block.

    This is offered only after the normal capability check proves the saved
    native design cannot write a contact table.  A source preview and an
    affirmative checkbox make the picture choice explicit.
    """
    if not needs_legacy_contact_recovery(block):
        return block
    import streamlit as st
    from lxml.etree import XMLSyntaxError
    from zipfile import BadZipFile
    from app.monthly_report_contact_capability import can_create_contact_fields

    try:
        if can_create_contact_fields(draft):
            return block
        choices = available_contact_page_candidates(draft)
    except (ValueError, OSError, XMLSyntaxError, BadZipFile):
        st.warning("The saved original could not be verified for contact-page recovery. Your typed contact cells and current report page are unchanged.")
        return block
    st.warning(
        "This older draft has editable contact rows but its saved report design has no native contact-table geometry. "
        "Choose one original organization picture to restore as the printed contact page. "
        "The typed cells and notes will be retained privately and will not be printed."
    )
    ids = [choice.id for choice in choices]
    labels = {choice.id: choice.label for choice in choices}
    selected = st.selectbox(
        "Original organization picture to restore",
        ids,
        format_func=labels.__getitem__,
        key=prefix + "_legacy_contact_page_choice",
    )
    try:
        preview = preview_contact_page_candidate(draft, selected)
    except (ValueError, OSError, XMLSyntaxError, BadZipFile):
        st.warning("The selected source picture could not be read. Choose another original picture; your typed contact cells are unchanged.")
        return block
    st.image(preview.data, caption="Selected original organization picture", width="stretch")
    confirmation_scope = sha256(
        (draft.profile.imported_from + "\0" + selected + "\0" + block.fingerprint).encode("utf-8")
    ).hexdigest()[:20]
    checked = st.checkbox(
        "I checked that this is the original contact page",
        key=prefix + "_legacy_contact_page_checked_" + confirmation_scope,
    )
    st.caption("After restoration, use the retained contact-cells download to keep or re-enter these values in a report design with native table geometry.")
    if st.button("Restore selected original contact page", key=prefix + "_restore_legacy_contact_page",
                 disabled=not checked):
        try:
            return restore_legacy_contact_page(draft, block, selected, assets)
        except (ValueError, OSError, XMLSyntaxError, BadZipFile) as exc:
            st.error(str(exc) + " Your typed contact cells and current report page are unchanged.")
    return block
