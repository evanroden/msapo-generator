"""The isolated output helper must wait for its exact hydrated fixture state."""
import ast
import json
from pathlib import Path
import subprocess

import pytest


# The core pytest environment does not install Playwright. Read the actual
# predicate without importing the browser harness, as the About QA tests do.
tree = ast.parse((Path(__file__).resolve().parents[1] / 'scripts' / 'qa_inspection_review_browser.py').read_text())
OUTPUT_READY = next(ast.literal_eval(node.value) for node in tree.body
                    if isinstance(node, ast.Assign)
                    and any(isinstance(target, ast.Name) and target.id == 'OUTPUT_READY' for target in node.targets))


def ready(**overrides):
    state = {'fingerprint': 'current', 'revision': 1, 'valid': True,
             'originals_valid': True, 'running': 'notRunning', 'skeleton': 'none',
             'button': True, 'host': '127.0.0.1'}
    state.update(overrides)
    javascript = r'''
const s=JSON.parse(process.argv[1]);
global.location={hostname:s.host};
const node=(visible=true)=>({isConnected:true, getClientRects:()=>visible?[{width:20,height:20}]:[], visibility:'visible'});
const button={...node(), textContent:'Generate synthetic Word and PDF', disabled:!s.button};
const skeleton=node(s.skeleton==='visible');
const receipt={fingerprint:s.fingerprint, revision:s.revision, valid:s.valid, originals_valid:s.originals_valid};
const main={querySelectorAll:q=>q==='button'?[button]:s.skeleton==='none'?[]:[skeleton]};
global.getComputedStyle=n=>({visibility:n.visibility});
global.document={querySelector:q=>q==='[data-inspection-receipt]'?{getAttribute:()=>JSON.stringify(receipt)}:
  q==='[data-testid="stMain"]'?main:q==='[data-testid="stApp"]'?{getAttribute:()=>s.running}:null};
console.log(JSON.stringify(eval('('+process.argv[2]+')')({fingerprint:'current',revision:1})));
'''
    result = subprocess.run(['node', '-e', javascript, json.dumps(state), OUTPUT_READY],
                            capture_output=True, text=True, check=True, timeout=30)
    return json.loads(result.stdout)


def test_visible_skeleton_blocks_the_fixture_click_until_hydrated():
    assert ready()
    assert ready(skeleton='hidden')
    assert not ready(skeleton='visible')


@pytest.mark.parametrize('change', [
    {'fingerprint': 'stale'}, {'revision': 2}, {'valid': False},
    {'originals_valid': False}, {'running': 'running'}, {'button': False},
    {'host': 'example.invalid'},
])
def test_unready_or_foreign_fixture_cannot_start_output(change):
    assert not ready(**change)
