"""Synthetic retention boundary and protection model; no live cleanup."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import unittest

from scripts.qa_monthly_draft_expiry_policy import (
    SyntheticObservation, assess, compare_before_simulated_action, dry_run,
)

NOW = datetime(2026, 12, 1, tzinfo=timezone.utc)


def record(**kwargs):
    original = SyntheticObservation('synthetic-draft', 'unfinished', NOW - timedelta(days=31),
        3, 'synthetic-generation', 'synthetic-digest', False, False, False)
    return replace(original, **kwargs)


class ExpiryPolicyTest(unittest.TestCase):
    def test_explicit_boundary_and_future(self):
        for age, expected in ((29, 'protected'), (30, 'candidate'), (31, 'candidate'), (-1, 'protected')):
            with self.subTest(age=age):
                item = record(changed_at=NOW - timedelta(days=age))
                self.assertEqual(assess(item, now=NOW).disposition, expected)
        self.assertEqual(assess(record(changed_at=NOW - timedelta(days=30) + timedelta(microseconds=1)), now=NOW).disposition, 'protected')

    def test_fail_closed_on_unknown_or_protected_evidence(self):
        cases = [record(kind=k) for k in ('finalized', 'history', 'master', 'unknown')]
        cases += [record(changed_at=None), record(changed_at=datetime(2026, 1, 1)),
                  record(revision=None), record(revision=True), record(generation=''), record(content_digest='')]
        cases += [record(**{field: value}) for field in ('open_editor', 'active_write', 'shared_reference') for value in (True, None)]
        for item in cases:
            with self.subTest(item=item):
                self.assertEqual(assess(item, now=NOW).disposition, 'protected')
        self.assertEqual(assess(record(), now=datetime(2026, 12, 1)).reason, 'clock_unverified')

    def test_no_live_identity_or_duplicate_records(self):
        with self.assertRaises(ValueError):
            assess(record(identity='real-report'), now=NOW)
        with self.assertRaises(ValueError):
            dry_run((record(), record()), now=NOW)

    def test_repeatable_and_changed_revision_fails_simulated_compare(self):
        items = (record(identity='synthetic-b'), record(identity='synthetic-a', kind='history'))
        one = dry_run(items, now=NOW)
        self.assertEqual(one, dry_run(reversed(items), now=NOW))
        decision = one[1]
        self.assertTrue(compare_before_simulated_action(decision, decision.observation, now=NOW))
        for changed in (replace(decision.observation, revision=4),
                        replace(decision.observation, kind='finalized'),
                        replace(decision.observation, open_editor=True),
                        replace(decision.observation, shared_reference=True),
                        replace(decision.observation, content_digest='synthetic-changed')):
            self.assertFalse(compare_before_simulated_action(decision, changed, now=NOW))
        self.assertFalse(compare_before_simulated_action(one[0], one[0].observation, now=NOW))


if __name__ == '__main__':
    unittest.main()
