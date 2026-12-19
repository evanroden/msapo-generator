"""Bind an already-reviewed contact picture to the built-in layout slot.

The contact page is still rendered in its own role. This decision neither
approves its contents nor publishes a contract default.
"""
from dataclasses import replace
from hashlib import sha256
import json

from app.monthly_report_asset_instances import asset_instances
from app.monthly_report_asset_review import (
    asset_fingerprint, normalize_asset_reviews, pending_asset_indexes,
    refresh_asset_source_context,
)
from app.monthly_report_model import BlockSpec


def _candidate(draft):
    sections = [section for section in draft.sections
                if section.key == "organization" and section.included]
    if len(sections) != 1:
        return None
    specs = sections[0].blocks
    if ([spec for spec in specs if spec.key == "org_chart"] !=
            [BlockSpec("org_chart", "image_page", True)] or
            len([spec for spec in specs if spec.key == "contact_matrix"]) != 1):
        return None
    contacts = [block for block in draft.blocks if block.key == "contact_matrix"]
    if len(contacts) != 1:
        return None
    contact = contacts[0]
    if contact.source == "Omit" or len(contact.asset_hashes) != 1:
        return None
    contact = refresh_asset_source_context(contact, draft.sources)
    if pending_asset_indexes(contact, draft.sources):
        return None
    return contact


def _receipt(draft, contact):
    # The instance key distinguishes a new occurrence even when its image
    # bytes happen to match. Asset review already binds caption and provenance.
    identity = ("contact-layout-v1", draft.profile.contract, draft.profile.key,
                draft.profile.template,
                tuple(sorted(facility.key for facility in draft.profile.facilities)),
                asset_instances(contact)[0].key, asset_fingerprint(contact, 0))
    return sha256(json.dumps(identity, ensure_ascii=False).encode()).hexdigest()


def available(draft):
    return _candidate(draft) is not None


def satisfies(draft, section, spec):
    if section.key != "organization" or spec != BlockSpec("org_chart", "image_page", True):
        return False
    contact = _candidate(draft)
    return bool(contact and contact.contact_layout_receipt == _receipt(draft, contact))


def bind(draft):
    """Record the current reviewed occurrence without altering shared defaults."""
    contact = _candidate(draft)
    if contact is None:
        raise ValueError("Review one current facility contact picture before using it here.")
    # A picture approval alone is not source, scope or financial clearance.
    from app.monthly_report_checks import preflight
    if any(check.blocking and check.block_key == "contact_matrix" for check in preflight(draft)):
        raise ValueError("Resolve the current contact picture's review warnings first.")
    # Migrate an exact old whole-block approval before recording a new decision.
    contact = normalize_asset_reviews(contact)
    contact = replace(contact, contact_layout_receipt=_receipt(draft, contact))
    return replace(draft, blocks=tuple(contact if block.key == "contact_matrix" else block
                                       for block in draft.blocks))
