"""Synthetic-only 30-day draft retention experiment; never deletes or reads storage.

This is an engineering model, not an operational cleanup tool. Its inputs
are invented observations, not evidence gathered from the application. A
future production inventory must independently establish authorization,
classification, last activity, open editors, references and atomic rechecks.
"""
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal


@dataclass(frozen=True)
class SyntheticObservation:
    """A fabricated inventory record; neither a persisted draft nor a lease."""
    identity: str
    kind: str
    changed_at: datetime | None
    revision: int | None
    generation: str
    content_digest: str
    open_editor: bool | None
    active_write: bool | None
    shared_reference: bool | None


@dataclass(frozen=True)
class DryRunDecision:
    identity: str
    disposition: Literal['candidate', 'protected']
    reason: str
    observation: SyntheticObservation


def _aware(value):
    return isinstance(value, datetime) and value.tzinfo is not None and value.utcoffset() is not None


def assess(observation: SyntheticObservation, *, now: datetime) -> DryRunDecision:
    """Classify invented facts only; 'candidate' is not deletion authority.

    For the synthetic experiment an elapsed age of exactly 30 * 24 hours is
    included, measured from the last content-changing save. This is a proposed
    boundary, not proof that the save timestamp measures inactivity. The live
    journal's identical saves do not update that timestamp. Never use this
    experiment as evidence that a real browser or reference is inactive.
    """
    if (not isinstance(observation, SyntheticObservation)
            or not isinstance(observation.identity, str)
            or not observation.identity.startswith('synthetic-')):
        raise ValueError('Only explicitly synthetic observations are supported.')
    def protected(reason):
        return DryRunDecision(observation.identity, 'protected', reason, observation)
    if observation.kind != 'unfinished':
        return protected('not_proven_unfinished')
    if (type(observation.revision) is not int or observation.revision < 1
            or not isinstance(observation.generation, str) or not observation.generation.startswith('synthetic-')
            or not isinstance(observation.content_digest, str) or not observation.content_digest.startswith('synthetic-')):
        return protected('identity_unverified')
    if not _aware(now) or not _aware(observation.changed_at):
        return protected('clock_unverified')
    if observation.changed_at > now:
        return protected('future_timestamp')
    if now - observation.changed_at < timedelta(days=30):
        return protected('younger_than_30_days')
    if observation.open_editor is not False or observation.active_write is not False:
        return protected('activity_not_proven_inactive')
    if observation.shared_reference is not False:
        return protected('references_not_proven_unshared')
    return DryRunDecision(observation.identity, 'candidate', 'synthetic_eligible_for_further_review', observation)


def dry_run(observations, *, now):
    """Return a deterministic report, without opening or mutating any files."""
    items = tuple(observations)
    if len({item.identity for item in items}) != len(items):
        raise ValueError('Duplicate synthetic identity; no observations classified.')
    return tuple(assess(item, now=now) for item in sorted(items, key=lambda item: item.identity))


def compare_before_simulated_action(decision, observed_now, *, now):
    """Model the compare step only; this function cannot delete anything.

    A real implementation must perform a fresh authoritative read and compare
    under the very same lock as writes/finalization, with live reference and
    editor proof. Equality here is exclusively a synthetic regression seam.
    """
    if not isinstance(decision, DryRunDecision) or decision.disposition != 'candidate':
        return False
    if observed_now != decision.observation:
        return False
    return assess(observed_now, now=now).disposition == 'candidate'
