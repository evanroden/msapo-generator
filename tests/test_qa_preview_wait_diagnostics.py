"""Failure evidence is read-only, bounded, and never returns report data."""
import json
from pathlib import Path
import subprocess
import unittest

from scripts.qa_preview_wait_diagnostics import SCRIPT, capture_preview_wait


ROOT = Path(__file__).resolve().parents[1]


NODE_FIXTURE = r"""
const fs = require('fs');
const vm = require('vm');
const input = JSON.parse(fs.readFileSync(0, 'utf8'));
const secret = 'PRIVATE-REPORT-FINGERPRINT';
const marker = {dataset: {epcMonthlySurface: 'activity'}, closest: () => null};
const workspace = {
  dataset: {epcFullRender: 'PRIVATE-NEW-RENDER'},
  querySelectorAll: () => input.duplicates ? [marker, marker] : [marker],
};
const app = {getAttribute: () => 'notRunning'};
const status = {textContent: input.customStatus || 'Updating preview…'};
const images = [{complete: true, naturalWidth: 42}, {complete: false, naturalWidth: 0}];
const panel = {
  _previewState: {layout: input.invalidLayout ? 'broken' : JSON.stringify([
    secret, 'PRIVATE-TICKET', [[1, 2]], true, false]),
    pollSequence: 4, requestAttempts: 2, requestFailed: false},
  _previewCleanup: () => {},
  getBoundingClientRect: () => ({left: 1, top: 1, right: 20, bottom: 20, width: 19, height: 19}),
  querySelector: () => status,
  querySelectorAll: () => images,
};
const shadowHost = {shadowRoot: {
  querySelectorAll: selector => selector === '.report-preview' ?
    (input.duplicatePanels ? [panel, panel] : [panel]) : [],
}};
const pair = {
  closest: () => workspace,
  querySelectorAll: selector => selector === '*' ?
    (input.largeTree ? Array.from({length: 4097}, () => ({})) : [shadowHost]) : [],
};
const gate = {pending: true, blockAll: false, scopePair: pair, before: 'PRIVATE-OLD-RENDER'};
const document = {
  visibilityState: 'visible',
  querySelector: selector => input.missing ? null : selector.includes('stApp') ? app : pair,
};
const context = {document, window: {__enfraPreviewNativeEditGates: new Map([[app, gate]])},
                 innerWidth: 100, innerHeight: 100};
const fn = vm.runInNewContext('(' + input.script + ')', context);
process.stdout.write(JSON.stringify(fn('PRIVATE-OLD-GENERATION')));
"""


def snapshot(**options):
    result = subprocess.run(
        ["node", "-e", NODE_FIXTURE], input=json.dumps({"script": SCRIPT, **options}),
        text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=ROOT, check=True,
    )
    assert "PRIVATE" not in result.stdout
    return json.loads(result.stdout)


class PreviewWaitDiagnosticTests(unittest.TestCase):
    def test_reports_bounded_shadow_preview_and_gate_state(self):
        result = snapshot()
        self.assertTrue(result["available"] and result["activity_owns_surface"])
        self.assertTrue(result["layout_valid"] and result["generation_changed"] and result["ready"])
        self.assertFalse(result["stale"])
        self.assertEqual((result["images"], result["decoded_images"]), (2, 1))
        self.assertEqual(result["status"], "updating")
        self.assertTrue(result["gate_pending"] and result["gate_matches_pair"])
        self.assertTrue(result["full_render_advanced"])
        self.assertEqual(result["poll_sequence"], 4)

    def test_missing_ambiguous_and_invalid_data_never_proves_readiness(self):
        missing = snapshot(missing=True)
        self.assertFalse(missing["app_mounted"] or missing["layout_valid"])
        invalid = snapshot(invalidLayout=True, duplicates=True, customStatus="PRIVATE-REPORT-TEXT")
        self.assertFalse(invalid["activity_owns_surface"] or invalid["layout_valid"])
        self.assertIsNone(invalid["ready"])
        self.assertEqual(invalid["status"], "other")
        duplicate = snapshot(duplicatePanels=True)
        self.assertEqual(duplicate["preview_panel_count"], 2)
        self.assertFalse(duplicate["layout_valid"])
        truncated = snapshot(largeTree=True)
        self.assertTrue(truncated["scan_truncated"])
        self.assertFalse(truncated["layout_valid"])

    def test_capture_failure_never_leaks_the_exception_or_masks_original(self):
        class BrokenPage:
            def evaluate(self, script, generation):
                self.assertions = (script, generation)
                raise RuntimeError("PRIVATE-REPORT-ERROR")

        self.assertEqual(capture_preview_wait(BrokenPage(), "PRIVATE-GENERATION"), {"available": False})


if __name__ == "__main__":
    unittest.main()
