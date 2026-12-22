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
const element = (selector, fields = {}) => ({children: [], matches: query => query === selector, ...fields});
const marker = () => element('[data-epc-monthly-surface]', {
  dataset: {epcMonthlySurface: 'activity'}, closest: () => null,
});
const workspace = {
  dataset: {epcFullRender: 'PRIVATE-NEW-RENDER'},
  children: Array.from({length: input.markerCount || (input.duplicates ? 2 : 1)}, marker),
};
if (input.largeWorkspace) workspace.children.push(...Array.from({length: 4097}, () => element('other')));
const app = {getAttribute: () => 'notRunning'};
const status = element('.report-preview-status', {firstChild: {
  nodeType: 3, data: input.longStatus ? 'PRIVATE'.repeat(30) : input.customStatus || 'Updating preview…', nextSibling: null,
}});
const imageCount = input.imageCount ?? 2;
const images = Array.from({length: imageCount}, (_, index) => element('img', {
  complete: index !== 1, naturalWidth: index !== 1 ? 42 : 0,
}));
const panel = element('.report-preview', {
  _previewState: {layout: input.largeLayout ? 'PRIVATE'.repeat(40000) : input.invalidLayout ? 'broken' : JSON.stringify([
    secret, 'PRIVATE-TICKET', Array.from({length: input.pageCount || 1}, () => [1, 2]), true, false]),
    pollSequence: input.largeCounters ? 1000001 : 4,
    requestAttempts: input.largeCounters ? 1000001 : 2, requestFailed: false},
  _previewCleanup: () => {},
  getBoundingClientRect: () => ({left: 1, top: 1, right: 20, bottom: 20, width: 19, height: 19}),
  children: [status, ...(input.largeContents ? Array.from({length: 4097}, () => element('other')) : []), ...images],
});
const shadowHost = element('host', {shadowRoot: {
  children: Array.from({length: input.panelCount || (input.duplicatePanels ? 2 : 1)}, () => panel),
}});
const pair = element('pair', {
  closest: () => workspace,
  children: input.largeTree ? Array.from({length: 4097}, () => element('other')) : [shadowHost],
});
const gate = {pending: true, blockAll: false, scopePair: pair, before: 'PRIVATE-OLD-RENDER'};
let visits = 0;
const document = {
  visibilityState: 'visible',
  querySelector: selector => input.missing ? null : selector.includes('stApp') ? app : pair,
  createTreeWalker: root => {
    const stack = [{children: root.children || [], index: 0}];
    return {nextNode: () => {
      visits++;
      while (stack.length) {
        const top = stack[stack.length - 1];
        if (top.index >= top.children.length) { stack.pop(); continue; }
        const node = top.children[top.index++];
        if (node.children?.length) stack.push({children: node.children, index: 0});
        return node;
      }
      return null;
    }};
  },
};
const context = {document, window: {__enfraPreviewNativeEditGates: new Map([[app, gate]])},
                 NodeFilter: {SHOW_ELEMENT: 1}, Node: {TEXT_NODE: 3}, innerWidth: 100, innerHeight: 100};
const fn = vm.runInNewContext('(' + input.script + ')', context);
const output = fn('PRIVATE-OLD-GENERATION');
output.fixtureVisits = visits;
process.stdout.write(JSON.stringify(output));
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
        self.assertFalse(result["marker_count_truncated"] or result["images_truncated"]
                         or result["page_count_truncated"] or result["layout_truncated"])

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

    def test_large_counts_are_capped_and_explicitly_incomplete(self):
        large = snapshot(markerCount=5, imageCount=1100, pageCount=1100, largeCounters=True)
        self.assertEqual(large["active_marker_count"], 3)
        self.assertTrue(large["marker_count_truncated"])
        self.assertFalse(large["activity_owns_surface"])
        self.assertEqual((large["images"], large["decoded_images"]), (1024, 1023))
        self.assertTrue(large["images_truncated"])
        self.assertEqual(large["page_count"], 1024)
        self.assertTrue(large["page_count_truncated"])
        self.assertEqual((large["poll_sequence"], large["viewport_attempts"]), (1000000, 1000000))
        self.assertTrue(large["poll_sequence_truncated"] and large["viewport_attempts_truncated"])
        boundary = snapshot(imageCount=1024, pageCount=1024)
        self.assertEqual((boundary["images"], boundary["page_count"]), (1024, 1024))
        self.assertFalse(boundary["images_truncated"] or boundary["page_count_truncated"])
        panels = snapshot(panelCount=3)
        self.assertEqual(panels["preview_panel_count"], 2)
        self.assertTrue(panels["preview_count_truncated"])
        self.assertFalse(panels["layout_valid"])

    def test_incomplete_scans_cannot_claim_unique_ownership_or_readiness(self):
        workspace = snapshot(largeWorkspace=True)
        self.assertEqual(workspace["active_marker_count"], 1)
        self.assertTrue(workspace["marker_count_truncated"])
        self.assertFalse(workspace["activity_owns_surface"])
        contents = snapshot(largeContents=True)
        self.assertTrue(contents["scan_truncated"])
        self.assertFalse(contents["layout_valid"])
        self.assertLessEqual(contents["fixtureVisits"], 12300)
        layout = snapshot(largeLayout=True)
        self.assertTrue(layout["layout_truncated"])
        self.assertFalse(layout["layout_valid"])
        self.assertIsNone(layout["ready"])
        status = snapshot(longStatus=True)
        self.assertTrue(status["status_truncated"])
        self.assertEqual(status["status"], "other")

    def test_capture_failure_never_leaks_the_exception_or_masks_original(self):
        class BrokenPage:
            def evaluate(self, script, generation):
                self.assertions = (script, generation)
                raise RuntimeError("PRIVATE-REPORT-ERROR")

        self.assertEqual(capture_preview_wait(BrokenPage(), "PRIVATE-GENERATION"), {"available": False})


if __name__ == "__main__":
    unittest.main()
