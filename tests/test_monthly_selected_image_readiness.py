"""Pure readiness controls; native mounted-image assertions remain in hosted CI."""
import ast
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / 'scripts/qa_monthly_adaptive.py'


def test_selected_page_readiness_rejects_divider_and_unsettled_output():
    tree = ast.parse(SOURCE.read_text())
    constants = {
        node.targets[0].id: ast.literal_eval(node.value)
        for node in tree.body if isinstance(node, ast.Assign)
        and isinstance(node.targets[0], ast.Name)
        and node.targets[0].id in {'DEEP', 'CURRENT_IMAGE_READY'}
    }
    predicate = 'wanted => {' + constants['DEEP'] + constants['CURRENT_IMAGE_READY'] + '}'
    script = r'''
const assert=require('node:assert/strict');
const ready=PREDICATE;
let status='Current · 5 pages', position='2 / 5', present=true;
let selected=[], divider=[{complete:true,naturalWidth:816}];
const pair={querySelectorAll(selector) {
 if(selector==='*') return [];
 if(selector==='.report-preview-status') return [{textContent:status}];
 if(selector==='.report-preview-position') return [{textContent:position}];
 if(selector==='.report-preview img') return divider.concat(selected);
 if(selector==='.report-preview figure[data-index="1"] img') return selected;
 throw Error('unexpected selector: '+selector);
}};
global.document={querySelector(selector){assert.equal(selector,'.activity');return present?pair:null;}};
const wanted={selector:'.activity',selected_page:2};
assert.equal(ready(wanted),false,'decoded divider cannot satisfy selected content');
selected=[{complete:false,naturalWidth:0}];
assert.equal(ready(wanted),false,'mounted but undecoded selected image');
selected=[{complete:true,naturalWidth:0}];
assert.equal(ready(wanted),false,'broken completed image');
selected=[{complete:true,naturalWidth:816}];
assert.equal(ready(wanted),true,'current selected decoded page');
position='1 / 5';assert.equal(ready(wanted),false,'old divider position');
position='20 / 25';assert.equal(ready(wanted),false,'prefix is not selected page');
position='2 / 5';status='Updating preview…';
assert.equal(ready(wanted),false,'old decoded image with new output pending');
status='Current · 5 pages';present=false;assert.equal(ready(wanted),false);
present=true;selected=[];
assert.equal(ready({...wanted,selected_page:null}),true,'explicit null generic readiness');
assert.equal(ready({...wanted,selected_page:undefined}),true,'undefined generic readiness');
assert.equal(ready({selector:'.activity'}),true,'actual omitted optional key');
divider=[];
assert.equal(ready({selector:'.activity'}),false,'generic still requires decoded imagery');
'''.replace('PREDICATE', predicate)
    subprocess.run(['node', '-e', script], check=True, capture_output=True, text=True)


def test_initial_activity_capture_requires_selected_page_without_weakening_gates():
    source = SOURCE.read_text()
    assert 'actual = current_image(page, ACTIVITY, selected_page=1)\n        baseline = capture' in source
    assert 'image.wait_for(state="visible", timeout=45000)' in source
    assert 'expect(image).to_have_js_property("complete", True, timeout=20000)' in source
    assert 'timeout=20000)\n    return pair' in source
    assert 'bool(activity["surface"]) and any(i["loaded"] for i in activity["images"])' in source
    assert 'activity["page"].startswith("1 /")' in source
    assert 'long text produced real multiple preview pages' in source


def test_current_image_argument_shape_preserves_all_callers():
    from types import SimpleNamespace
    import re
    tree = ast.parse(SOURCE.read_text())
    function = next(n for n in tree.body if isinstance(n, ast.FunctionDef)
                    and n.name == 'current_image')
    calls = []
    image = SimpleNamespace(wait_for=lambda **kwargs: None)
    pair = SimpleNamespace(locator=lambda selector: SimpleNamespace(first=image))
    page = SimpleNamespace(locator=lambda selector: pair,
                           wait_for_function=lambda expression, **kwargs: calls.append(kwargs))
    assertion = SimpleNamespace(to_have_text=lambda *a, **kw: None,
                                to_have_js_property=lambda *a, **kw: None)
    namespace = {'expect': lambda target: assertion, 're': re,
                 'DEEP': '', 'CURRENT_IMAGE_READY': ''}
    exec(compile(ast.Module(body=[function], type_ignores=[]), str(SOURCE), 'exec'), namespace)
    for selector in ('.activity', '.water'):
        namespace['current_image'](page, selector)
        assert calls[-1] == {'arg': {'selector': selector}, 'timeout': 20000}
        namespace['current_image'](page, selector, selected_page=None)
        assert calls[-1] == {'arg': {'selector': selector}, 'timeout': 20000}
    namespace['current_image'](page, '.activity', selected_page=2)
    assert calls[-1] == {'arg': {'selector': '.activity', 'selected_page': 2}, 'timeout': 20000}
