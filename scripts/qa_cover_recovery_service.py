"""Hosted-only full Streamlit service smoke, browser OUTSIDE capped container.

Does not launch a server, change cgroups, inject report state, or replace any
production guard. The workflow owns the real 512 MiB/.5 CPU service. All edits
use native browser controls in the marked isolated synthetic fixture.
"""
from __future__ import annotations
import argparse
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import secrets
import re
import subprocess
import time
from urllib.parse import urlparse
from urllib.request import urlopen
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
import sys
sys.path.insert(0, str(ROOT))
MIB = 1024 * 1024
RECEIPT = '[data-cover-service-receipt]'



def synthetic_photo(visitor):
    """Known visual signature independent of report state and asset receipts."""
    from PIL import Image, ImageDraw
    image=Image.new('RGB',(420,250),('navy','purple')[visitor])
    draw=ImageDraw.Draw(image)
    draw.rectangle((30,30,130,220),fill=(12,230,210))
    draw.rectangle((280,30,390,220),fill=(240,70,15))
    stream=BytesIO();image.save(stream,'PNG')
    return stream.getvalue()


def assert_visible_last_good(raster):
    """Independent first-page raster check, not an expected-assets echo.

    Two unusual source colors must occupy visible areas in the correct order.
    This proves the invented chosen art survived failed replacement in rendered
    PDF, not full cover layout fidelity (which still needs visual acceptance).
    """
    from app.image_open import open_image
    with open_image(BytesIO(raster), formats=("JPEG", "PNG")) as image:
        image=image.convert('RGB')
        assert image.width*image.height<=2_000_000
        points=[[],[]]
        colors=((12,230,210),(240,70,15))
        for y in range(image.height):
            for x in range(image.width):
                color=image.getpixel((x,y))
                for n,expected in enumerate(colors):
                    if max(abs(a-b) for a,b in zip(color,expected))<=14:
                        points[n].append((x,y))
        assert all(len(p)>100 for p in points), 'Last-good artwork color regions missing from rendered cover'
        centers=[(sum(x for x,y in p)/len(p),sum(y for x,y in p)/len(p)) for p in points]
        assert centers[0][0]<centers[1][0], 'Last-good artwork orientation changed'
        assert abs(centers[0][1]-centers[1][1])<image.height*.08, 'Last-good artwork regions displaced'
        return {'matching_pixels':[len(p) for p in points],'region_centers':centers,
                'raster_size':image.size}

def docker_json(container, code):
    result = subprocess.run(['docker', 'exec', container, 'python', '-c', code],
                            capture_output=True, text=True, timeout=20)
    if result.returncode:
        print('container command failed, stderr follows:', result.stderr[-4000:], flush=True)
    result.check_returncode()
    return json.loads(result.stdout)


def resources(container):
    return docker_json(container, """
import json
from pathlib import Path
p=Path('/sys/fs/cgroup')
print(json.dumps({k:(p/k).read_text().strip() for k in
 ('memory.current','memory.peak','memory.max','memory.swap.max','memory.events','cpu.max')}))
""")


def assert_resources(value):
    assert int(value['memory.max']) == 512*MIB
    assert value['memory.swap.max'] == '0'
    quota, period = map(int, value['cpu.max'].split())
    assert quota / period == .5
    assert int(value['memory.peak']) <= 512*MIB
    events = dict(line.split() for line in value['memory.events'].splitlines())
    assert int(events['oom_kill']) == int(events['oom']) == 0


def runtime_bookkeeping(root, path):
    """Validate exact bounded renderer bookkeeping, never report content.

    These records can change during background previews. Do not compare their
    mtime/hash as user content, but reject links, unexpected bytes or scope.
    """
    import os
    import stat
    relative = path.relative_to(root).as_posix()
    lock_names = {".conversion-lock", ".conversion-mode.lock", ".office-janitor.lock"}
    if relative not in tuple("render-jobs/" + name for name in (*lock_names, ".active-office.json")):
        return False
    assert not root.is_symlink() and not path.parent.is_symlink()
    assert path.parent.is_dir()
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return True  # Only these exact transient records may disappear.
    try:
        info = os.fstat(fd)
        assert stat.S_ISREG(info.st_mode) and info.st_nlink == 1
        limit = 0 if path.name in lock_names else 1024
        assert 0 <= info.st_size <= limit
        raw = os.read(fd, limit + 1)
        assert len(raw) <= limit
        if path.name in lock_names:
            assert raw == b""
        else:
            value = json.loads(raw)
            assert type(value) is dict and set(value) == {"pid", "boot", "started"}
            assert type(value["pid"]) is int and value["pid"] > 1
            assert type(value["started"]) in (int, float) and value["started"] > 0
            boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
            assert value["boot"] == boot + ":" + os.readlink("/proc/self/ns/pid")
    finally:
        os.close(fd)
    return True


def inventory(container, token):
    # Exact namespace only, fresh bounded streaming hashes; no original bytes
    # leave the service. Unlike the small history observer, this inventory is
    # explicitly scoped to the resource gate and accepts bounded64 MiB files.
    assert len(token) == 32 and all(c in '0123456789abcdef' for c in token)
    return docker_json(container, """
import hashlib,json
from pathlib import Path
from app.image_open import open_image
from scripts.qa_cover_recovery_service import runtime_bookkeeping
base=Path('/qa-data')
assert base.is_dir() and not base.is_symlink()
assert (base/'monthly-dom-synthetic-only.marker').read_text()=='synthetic-monthly-dom-v1'
identity=hashlib.sha256(('monthly-qa-v1:'+TOKEN).encode('ascii')).hexdigest()[:32]
parent=base/'_enfra_monthly_report_qa_v1';target=parent/identity
assert not parent.is_symlink() and not target.is_symlink() and target.is_dir()
marker=target/'.enfra-qa-namespace'
assert not marker.is_symlink() and marker.read_text().split('|')[0]==identity
root=target/'monthly_reports'
assert not root.is_symlink() and root.resolve().is_relative_to(base.resolve())
out={};total=0
for n,p in enumerate(sorted(root.rglob('*'))):
 assert n<1024 and not p.is_symlink()
 if runtime_bookkeeping(root,p):continue
 if not p.is_file():continue
 stat=p.stat();total+=stat.st_size
 assert stat.st_size<=64*1024*1024 and total<=384*1024*1024
 with p.open('rb') as f:digest=hashlib.file_digest(f,'sha256').hexdigest()
 out[str(p.relative_to(root))]=[stat.st_size,stat.st_mtime_ns,digest]
print(json.dumps(out))
""".replace('TOKEN', repr(token)))


def unchanged(before, after, *, token, original_digest, allow_derivatives=(), last_good_reference=""):
    """Exact permitted private source/cache and current-journal paths only."""
    from app import monthly_report_qa_fixture as fixture, monthly_report_library as library
    contract = library._contract_directory(fixture.CONTRACT)
    profile = library._valid_key(fixture.profile().key)
    journal = Path('active_work')/sha256(token.encode('ascii')).hexdigest()/contract/profile/fixture.PERIOD.key
    private = Path('library')/contract/profile
    permitted = {str(journal/'working.json')}
    permitted.update(str(private/folder/name) for folder,names in (
        ('cover-originals',('.write-lock',original_digest+'.original')),
        ('cover-recovery',('.write-lock',original_digest+'.json',original_digest+'.image')))
        for name in names)
    for reference in allow_derivatives:
        digest=reference.split('.')[0]
        permitted.update((str(journal/'assets'/reference),str(Path('objects')/digest[:2]/digest),
                          str(Path('objects')/digest[:2]/'.write-lock')))
    if last_good_reference:
        # A shared save clears private journal assets. Keeping a later pending
        # upload may recreate ONLY the already-selected photograph in that
        # browser journal. Bind it to independently hashed pre-action library
        # bytes; never allow a new shared asset, object, profile or arbitrary ref.
        assert re.fullmatch(r'[0-9a-f]{64}\.jpg', last_good_reference)
        source = before.get(str(private/'assets'/last_good_reference))
        assert source is not None and 0 < source[0] <= 4*MIB
        assert source[2] == last_good_reference.split('.')[0]
        target = str(journal/'assets'/last_good_reference)
        if target in after:
            assert after[target][0] == source[0] and after[target][2] == source[2], 'Last-good journal copy changed'
        permitted.add(target)
    for name, record in before.items():
        if name != str(journal/'working.json'):
            assert after.get(name) == record, ('Existing stored file changed', name)
    unexpected = after.keys()-before.keys()-permitted
    assert not unexpected, ('Unrelated stored file added', sorted(unexpected)[:8], len(unexpected))
    original=after[str(private/'cover-originals'/(original_digest+'.original'))]
    assert original[2] == original_digest, 'Retained original is not the exact uploaded source'


def unchanged_large_upload(before, after, *, token, original_digest, baseline, state):
    """Use the same strict selected-art allowance after a saved visitor upload.

    The baseline was captured before the action; unchanged() independently
    binds its reference to the pre-action library hash/size and exact journal.
    """
    request = state['working']['request']
    unchanged(before, after, token=token, original_digest=original_digest,
              allow_derivatives=(request['derivative'],) if request['status']=='ready' else (),
              last_good_reference=baseline['working']['cover']['asset_hashes'][0])


def wait(page, *, after=0, status=None, revision=None):
    from playwright.sync_api import Error as BrowserError, TimeoutError as BrowserTimeout
    try:
        return _wait(page, after=after, status=status, revision=revision)
    except BrowserTimeout:
        # Preserve the first failure, with only the existing bounded synthetic
        # read-only receipt. Never fetch source bytes or alter timeout/assertions.
        serialized = '{"receipt":"unavailable"}'
        try:
            raw = page.locator(RECEIPT).last.get_attribute(
                'data-cover-service-receipt', timeout=1000)
            if raw is not None and len(raw.encode('utf-8')) <= 32 * 1024:
                value = json.loads(raw)
                if isinstance(value, dict):
                    candidate = json.dumps(value, ensure_ascii=False, separators=(',', ':'))
                    if len(candidate.encode('utf-8')) <= 32 * 1024:
                        serialized = candidate
        except (BrowserError, ValueError, RecursionError):
            pass  # Diagnostic failure must not replace the original timeout.
        print('COVER_SERVICE_TIMEOUT_RECEIPT ' + serialized, flush=True)
        raise


def _wait(page, *, after=0, status=None, revision=None):
    page.wait_for_function("""w => {
 const es=document.querySelectorAll('[data-cover-service-receipt]');
 if(!es.length)return false;
 const s=JSON.parse(es[es.length-1].dataset.coverServiceReceipt);
 return s.sequence>w.after && (w.status==null||s.working?.request?.status===w.status) &&
 (w.revision==null||s.revision===w.revision) &&
 JSON.stringify(s.working)===JSON.stringify(s.durable) &&
 document.querySelector('[data-testid="stApp"]')?.getAttribute('data-test-script-state')==='notRunning';
 }""", arg={'after':after, 'status':status, 'revision':revision}, timeout=120000)
    return json.loads(page.locator(RECEIPT).last.get_attribute('data-cover-service-receipt'))


def reviewed_cover(state, reference):
    """The saved receipt must approve this exact selected picture, not a prior one."""
    from app.monthly_report_asset_review import asset_reviewed
    from app.monthly_report_library import block_from_dict
    try:
        block = block_from_dict(state['working']['cover'])
        return len(block.asset_hashes) == 1 and block.asset_hashes[0] == reference and asset_reviewed(block, 0)
    except (KeyError, IndexError, TypeError, ValueError):
        return False


def wait_for_picture_review(page, *, after, reference):
    # An unrelated preview rerun can advance the receipt sequence after a
    # trusted click, before the picture-review event has been applied. Do not
    # save the shared version until the selected picture's review is durable.
    page.wait_for_function("""w => {
 const es=document.querySelectorAll('[data-cover-service-receipt]');
 if(!es.length)return false;
 const s=JSON.parse(es[es.length-1].dataset.coverServiceReceipt);
 const c=s.working?.cover;
 return s.sequence>w.after && c?.asset_hashes?.length===1 && c.asset_hashes[0]===w.reference &&
 c.client_asset_reviews?.length>0 && JSON.stringify(s.working)===JSON.stringify(s.durable) &&
 document.querySelector('[data-testid="stApp"]')?.getAttribute('data-test-script-state')==='notRunning';
 }""", arg={'after':after, 'reference':reference}, timeout=120000)
    result = wait(page, after=after)
    if not reviewed_cover(result, reference):
        raise AssertionError('The selected picture review did not match its exact saved fingerprint.')
    return result


def panel(page):
    return page.locator('.st-key-epc_pair_monthly_cover').get_by_test_id('stExpander').filter(
        has=page.locator('summary').get_by_text('Change cover photograph', exact=True))


_VISIBLE_PAGER_POINT = r"""(scrollPlan = false) => {
    const buttons = [...document.querySelectorAll('.st-key-monthly_page_navigation_top button[aria-haspopup=listbox]')]
        .filter(b => !b.disabled && b.offsetParent !== null && !b.closest('[inert],[data-stale=true],[data-epc-retired-monthly]'));
    if (buttons.length !== 1) return null;
    const b = buttons[0], r = b.getBoundingClientRect();
    const x = r.left+r.width/2, y = r.top+r.height/2;
    if (!scrollPlan) return b.contains(document.elementFromPoint(x,y)) ? {x,y} : null;
    const main = b.closest('[data-testid=stMain]');
    if (!main || main.scrollHeight <= main.clientHeight) return null;
    const bounds = main.getBoundingClientRect();
    const left = Math.max(0, bounds.left), right = Math.min(innerWidth, bounds.right);
    const top = Math.max(0, bounds.top), bottom = Math.min(innerHeight, bounds.bottom);
    if (right <= left || bottom <= top) return null;
    const wheelX = (left + right)/2, wheelY = (top + bottom)/2;
    if (!main.contains(document.elementFromPoint(wheelX,wheelY))) return null;
    const delta = Math.max(-main.scrollTop,
        Math.min(y-wheelY, main.scrollHeight-main.clientHeight-main.scrollTop));
    return {x: wheelX, y: wheelY, delta};
}"""
_VISIBLE_COVER_POINT = r"""() => {
    const boxes = [...document.querySelectorAll('[role=listbox]')].filter(b => b.getClientRects().length);
    if (boxes.length !== 1) return null;
    const box = boxes[0], bounds = box.getBoundingClientRect();
    const options = [...box.querySelectorAll('[role=option]')].filter(o => /^\d+ of \d+ · Cover$/.test(o.textContent.trim()));
    if (options.length !== 1) return null;
    const o=options[0], r=o.getBoundingClientRect(), x=r.left+r.width/2, y=r.top+r.height/2;
    return x>=bounds.left&&x<bounds.right&&y>=bounds.top&&y<bounds.bottom&&o.contains(document.elementFromPoint(x,y))
        ? {x,y} : null;
}"""


_STABLE_VISIBLE_COVER_POINT = r"""() => {
    const point = (""" + _VISIBLE_COVER_POINT + r""")();
    if (!point) { delete window.qaCoverPoint; return null; }
    const hit = document.elementFromPoint(point.x, point.y).closest('[role=option]');
    const now = performance.now(), prev = window.qaCoverPoint;
    if (!prev || prev.hit !== hit || prev.x !== point.x || prev.y !== point.y) {
        window.qaCoverPoint = {...point, hit, since: now};
        return null;
    }
    return now - prev.since >= 150 ? point : null;
}"""


_STABLE_PAGER_MENU = r"""() => {
    const boxes = [...document.querySelectorAll('[role=listbox]')].filter(n => n.getClientRects().length);
    if (boxes.length !== 1) { delete window.qaPagerMenu; return false; }
    const box=boxes[0], rows=[...box.querySelectorAll('[role=option]')];
    if (!rows.length) { delete window.qaPagerMenu; return false; }
    const bounds=box.getBoundingClientRect(), first=rows[0].getBoundingClientRect();
    const state=[box.scrollTop,bounds.x,bounds.y,bounds.width,bounds.height,first.x,first.y,rows.length].join(',');
    const now=performance.now(), prior=window.qaPagerMenu;
    if(!prior||prior.box!==box||prior.state!==state) {
        window.qaPagerMenu={box,state,since:now}; return false;
    }
    return now-prior.since>=300;
}"""


def select_visible_cover(page):
    """No locator auto-scroll on a virtualized option and no selection retry."""
    point = page.evaluate(_VISIBLE_PAGER_POINT)
    if point is None:
        # The pager can be above or below the viewport after a revision save.
        # Scroll the real report pane toward its center, not blindly to the top.
        plan = page.evaluate(_VISIBLE_PAGER_POINT, True)
        if plan and plan['delta']:
            page.mouse.move(plan['x'], plan['y'])
            page.mouse.wheel(0, plan['delta'])
        point = page.wait_for_function(_VISIBLE_PAGER_POINT, timeout=3000).json_value()
    page.mouse.click(point['x'], point['y'])
    menu = page.get_by_role('listbox')
    menu.wait_for(timeout=3000)
    # The virtual list initially renders from the top, then positions the
    # currently selected row. Checking for Cover before that position lands
    # can skip the wheel and leave the test waiting at the opposite end.
    # Some virtual lists initially position the selected row; others open at
    # the top without rendering it at all. Wait for the menu geometry to
    # settle without requiring the selected row to exist in the DOM.
    page.evaluate('delete window.qaPagerMenu')
    page.wait_for_function(_STABLE_PAGER_MENU, timeout=5000)
    if page.evaluate(_VISIBLE_COVER_POINT) is None:
        box = menu.bounding_box()
        assert box, 'Opened pager listbox has no bounds'
        page.mouse.move(box['x'] + box['width']/2, box['y'] + box['height']/2)
        page.mouse.wheel(0, -1000)
        # The virtualized list can restore its selected-row scroll position
        # after the wheel event. Position the list itself if that happened;
        # the actual selection below is still one verified native pointer.
        from playwright.sync_api import TimeoutError as BrowserTimeout
        try:
            page.wait_for_function(_VISIBLE_COVER_POINT, timeout=1200)
        except BrowserTimeout:
            menu.evaluate('(node) => { node.scrollTop = 0; }')
    # Opening and scrolling the virtual list can remount rows after the first
    # hittable sample. Require one stable native target before sending input.
    page.evaluate('delete window.qaCoverPoint')
    point = page.wait_for_function(_STABLE_VISIBLE_COVER_POINT, timeout=3000).json_value()
    page.mouse.move(point['x'], point['y'])
    page.evaluate(r"""() => {
        window.qaCoverInput = [];
        for (const name of ['pointerdown','click']) document.addEventListener(name, e => {
            const option=e.target.closest('[role=option]');
            window.qaCoverInput.push([name,e.isTrusted,option?.textContent.trim()??null]);
        },{capture:true,once:true});
    }""")
    # Recheck the actual hit after the viewport/list scrolled, then send one
    # coordinate click without giving Playwright another reason to scroll.
    assert page.evaluate(_VISIBLE_COVER_POINT) == point, 'Cover moved before the click'
    page.mouse.click(point['x'], point['y'])
    hits = page.evaluate('window.qaCoverInput')
    assert [h[:2] for h in hits] == [['pointerdown',True],['click',True]] and all(
        h[2] and re.fullmatch(r'\d+ of \d+ · Cover', h[2]) for h in hits), ('Cover pointer target changed', hits)
    return hits


def open_panel(page):
    p = panel(page)
    if not p.evaluate("n => n.matches('details') ? n.open : n.querySelector('details').open"):
        p.locator('summary').click()
    return p


def upload(page, raw, name):
    p = open_panel(page)
    sequence = wait(page)['sequence']
    p.get_by_test_id('stFileUploader').filter(has=page.get_by_text(
        'New photograph for this report', exact=True)).locator('input[type=file]').set_input_files(
            {'name': name, 'mimeType': 'image/png', 'buffer': raw} if isinstance(raw, bytes) else str(raw))
    return wait(page, after=sequence)


def same_content(old, new):
    for field in ('fingerprint', 'cover', 'sources'):
        assert old['working'][field] == new['working'][field], ('Unexpected report change', field)
    assert old['versions'] == new['versions'] and old['revision'] == new['revision']


def main(args):
    from PIL import Image
    from playwright.sync_api import sync_playwright
    args.output.mkdir(parents=True, exist_ok=True)
    evidence = {'kind':'full-running-service-browser', 'controlled_contention':True,
                'stages':[], 'acceptance':'pending'}
    parsed = urlparse(args.url)
    assert parsed.scheme == 'http' and parsed.hostname == '127.0.0.1'
    from scripts import qa_stage_receipts
    emit_stage = qa_stage_receipts.journal('cover_browser', url=args.url, path=args.output/'cover-browser-stages.jsonl')
    diagnostic = qa_stage_receipts.enabled(args.url)
    def checkpoint(stage, state=None):
        measured = resources(args.container); assert_resources(measured)
        with urlopen(args.url + '/_stcore/health', timeout=10) as response:
            assert response.status == 200 and response.read(64).strip() == b'ok'
        evidence['stages'].append({'stage':stage, 'resources':measured, 'receipt':state})
        (args.output/'evidence.json').write_text(json.dumps(evidence, indent=2))
    try:
        checkpoint('before-browser')
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            contexts=[]; pages=[]; tokens=[]
            for i in range(2):
                context=browser.new_context(viewport={'width':1365,'height':900})
                token=secrets.token_hex(16)
                context.add_cookies([{'name':'epc_device_id','value':token,'url':args.url}])
                def route(request):
                    target=urlparse(request.request.url)
                    if target.scheme in ('data','blob') or (target.hostname=='127.0.0.1' and target.port==parsed.port):
                        request.continue_()
                    else: request.abort()
                context.route('**/*',route)
                page=context.new_page(); page.set_default_timeout(120000)
                if diagnostic and i == 0:
                    from streamlit.proto.BackMsg_pb2 import BackMsg
                    from streamlit.proto.ForwardMsg_pb2 import ForwardMsg
                    generate_ids = set()
                    seen = set()
                    def once(stage):
                        if stage not in seen:
                            seen.add(stage)
                            emit_stage(stage)
                    def sent(data):
                        if not isinstance(data, bytes):
                            return
                        try:
                            msg = BackMsg.FromString(data)
                            if msg.HasField('rerun_script') and any(
                                    w.id in generate_ids and w.WhichOneof('value') == 'trigger_value' and w.trigger_value
                                    for w in msg.rerun_script.widget_states.widgets):
                                once('trigger_sent')
                        except Exception:
                            pass  # Observation must never break the real click.
                    def received(data):
                        if not isinstance(data, bytes):
                            return
                        try:
                            msg = ForwardMsg.FromString(data)
                            if msg.HasField('delta') and msg.delta.HasField('new_element'):
                                elem = msg.delta.new_element
                                if elem.HasField('button') and elem.button.label == 'Generate QA Word and PDF':
                                    generate_ids.add(elem.button.id)
                                    once('trigger_registered')
                        except Exception:
                            pass
                    def observe_socket(connection):
                        connection.on('framesent', sent)
                        connection.on('framereceived', received)
                    page.on('websocket', observe_socket)
                    page.expose_binding('_qaCoverTrustedReceipt', lambda _: once('click_trusted'))
                    page.add_init_script("""document.addEventListener('click', (e) => {
                        if (e.isTrusted && e.target.closest('button')?.textContent.trim() === 'Generate QA Word and PDF')
                            window._qaCoverTrustedReceipt().catch(() => {});
                    }, true);""")
                page.goto(args.url+'/?workflow=monthly&monthly_qa=isolated', wait_until='domcontentloaded')
                wait(page, revision=0)
                # Real fixture button only; no session-state or report injection.
                page.get_by_role('button',name='Load known-value report',exact=True).click()
                wait(page, revision=1)
                chosen_raw=synthetic_photo(i)
                baseline=wait(page);before=inventory(args.container,token)
                ready=upload(page,chosen_raw,'synthetic-last-good.png')
                assert ready['working']['request']['status']=='ready'
                assert ready['working']['request']['sha256']==sha256(chosen_raw).hexdigest()
                same_content(baseline,ready)
                p=panel(page);p.get_by_role('button',name='Use this photograph',exact=True).click()
                used=wait(page,after=ready['sequence'],status='applied')
                assert used['working']['cover']['asset_hashes']
                derivative=used['working']['cover']['asset_hashes'][0]
                unchanged(before,inventory(args.container,token),token=token,original_digest=sha256(chosen_raw).hexdigest(),allow_derivatives=(derivative,))
                # The new chosen synthetic photograph still requires the normal
                # explicit client-picture review; no backend approval injection.
                pager = page.locator('.st-key-monthly_page_navigation_top')
                paged = pager.get_by_role('combobox', name='Report page', exact=True).is_visible()
                if paged:
                    page.locator('.st-key-monthly_workflow_actions').get_by_role(
                        'button', name='Review and download', exact=True).click()
                review=page.get_by_role('button',name='Confirm this picture is ready (unless left for correction)',exact=True)
                review.click()
                used=wait_for_picture_review(page,after=used['sequence'],reference=derivative)
                # Save normal shared versions so failure checks protect actual history.
                history=page.get_by_test_id('stExpander').filter(has=page.locator('summary').get_by_text('Shared report history',exact=True))
                if not history.evaluate("n => n.matches('details') ? n.open : n.querySelector('details').open"):
                    history.locator('summary').click()
                history.get_by_role('button',name='Save shared version',exact=True).click()
                used=wait(page,revision=2)
                if paged:
                    try:
                        hits = select_visible_cover(page)
                        print('COVER_RETURN_INPUT', i, hits, flush=True)
                        panel(page).wait_for()
                        wait(page, revision=2)
                    except Exception:
                        try:
                            visible = page.locator('.st-key-monthly_page_navigation_top [role=combobox]').filter(visible=True)
                            print('COVER_RETURN_BOUNDARY', i, visible.evaluate_all('nodes=>nodes.map(n=>[n.value,n.getAttribute("aria-expanded")])'), flush=True)
                            page.screenshot(path=str(args.output/f'visitor-{i}-cover-return-failure.png'), timeout=2000)
                        except Exception:
                            pass  # Preserve the first assertion or timeout.
                        raise
                contexts.append(context);pages.append(page);tokens.append(token)
                checkpoint('visitor-'+str(i)+'-last-good-saved',used)
            other_before=inventory(args.container,tokens[1])
            page=pages[0];token=tokens[0]
            baseline=wait(page);before=inventory(args.container,token)
            failed=upload(page,b'not a decodable photograph','synthetic-corrupt.png')
            assert failed['working']['request']['status']=='unrecoverable'
            same_content(baseline,failed);unchanged(before,inventory(args.container,token),token=token,original_digest=sha256(b'not a decodable photograph').hexdigest(),last_good_reference=baseline['working']['cover']['asset_hashes'][0])
            checkpoint('corrupt-retains-last-good-and-history',failed)
            # Bounded real process lock. No decoder or report function mocked.
            page.get_by_role('button',name='QA hold real report work slot for 15 seconds',exact=True).click()
            page.get_by_text('QA controlled contention active: true',exact=True).wait_for()
            out=BytesIO();Image.new('RGB',(430,260),'orange').save(out,'PNG')
            baseline=wait(page);before=inventory(args.container,token)
            busy=upload(page,out.getvalue(),'synthetic-contended.png')
            assert busy['working']['request']['status']=='pending'
            assert busy['working']['request']['reason']=='work_busy'
            same_content(baseline,busy);unchanged(before,inventory(args.container,token),token=token,original_digest=sha256(out.getvalue()).hexdigest())
            checkpoint('controlled-real-lock-retains-last-good',busy)
            page.get_by_role('button',name='QA release controlled report contention',exact=True).click()
            wait(page,after=busy['sequence'])
            page.reload(wait_until='domcontentloaded')
            ready=wait(page,status='ready')
            same_content(baseline,ready)
            # This newly prepared art is NOT selected; generate last-good output.
            checkpoint('pending-resumes-without-auto-applying',ready)
            emit_stage('click_begin')
            page.get_by_role('button',name='Generate QA Word and PDF',exact=True).click()
            emit_stage('click_returned')
            for label,filename in (('Download isolated QA DOCX','last-good.docx'),('Download isolated QA PDF','last-good.pdf')):
                button=page.get_by_role('button',name=label,exact=True)
                button.wait_for(timeout=180000)
                fmt = 'docx' if filename.endswith('.docx') else 'pdf'
                emit_stage(fmt + '_visible')
                with page.expect_download(timeout=120000) as downloaded:button.click()
                downloaded.value.save_as(str(args.output/filename))
                emit_stage(fmt + '_saved')
            with ZipFile(args.output/'last-good.docx') as archive:
                selected=baseline['working']['cover']['asset_hashes'][0]
                assert any(sha256(archive.read(n)).hexdigest()==selected.split('.')[0]
                           for n in archive.namelist() if n.startswith('word/media/'))
            import pymupdf
            with pymupdf.open(args.output/'last-good.pdf') as pdf:
                assert len(pdf)>=10
                assert '3 total, 2 completed, 1 open' in '\n'.join(p.get_text() for p in pdf)
                raster=pdf[0].get_pixmap(matrix=pymupdf.Matrix(1,1),alpha=False).tobytes('png')
                evidence['rendered_last_good_art']=assert_visible_last_good(raster)
                (args.output/'last-good-cover.png').write_bytes(raster)
            same_content(baseline,wait(page))
            checkpoint('real-last-good-word-and-pdf')
            assert inventory(args.container,tokens[1])==other_before, 'Other visitor namespace changed'
            # Two actual native multipart uploads retained in distinct live
            # Streamlit sessions, not BytesIO wrappers or direct function calls.
            large=args.fixtures/'progressive-444.jpg'
            assert 30*MIB<large.stat().st_size<=64*MIB
            with large.open('rb') as source:
                from hashlib import file_digest
                large_digest=file_digest(source,'sha256').hexdigest()
            states=[]
            for page,token in zip(pages,tokens):
                baseline=wait(page);before=inventory(args.container,token)
                state=upload(page,large,large.name)
                same_content(baseline,state)
                assert state['working']['request']['status'] in ('pending','unrecoverable','ready')
                assert large.stat().st_size in state['held_upload_sizes']
                assert state['working']['request']['sha256']==large_digest
                unchanged_large_upload(before,inventory(args.container,token),token=token,original_digest=large_digest,baseline=baseline,state=state)
                states.append(state)
                checkpoint('large-native-upload-'+str(len(states)),state)
            # No reload or Use: a native read-only receipt action proves BOTH
            # sessions are still alive with their own uploader bytes retained.
            for page in pages:
                old=wait(page)
                page.get_by_role('button',name='QA refresh cover service receipt',exact=True).click()
                fresh=wait(page,after=old['sequence'])
                same_content(old,fresh)
                assert large.stat().st_size in fresh['held_upload_sizes']
                assert fresh['working']['request']['sha256']==large_digest
            for page in pages:
                assert page.get_by_test_id('stException').count()==0
            evidence['retained_native_upload_bytes']=2*large.stat().st_size
            checkpoint('two-browser-held-large-uploads')
            browser.close()
        evidence['browser_steps']='passed'
    finally:
        try:
            checkpoint('final')
            inspect=json.loads(subprocess.check_output(['docker','inspect',args.container],text=True))[0]
            evidence['container_state']=inspect['State']
            assert not inspect['State']['OOMKilled'] and inspect['State']['Running']
            if evidence.get('browser_steps')=='passed':evidence['acceptance']='passed'
        finally:
            (args.output/'evidence.json').write_text(json.dumps(evidence,indent=2))


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--container',required=True)
    parser.add_argument('--url',required=True)
    parser.add_argument('--fixtures',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    main(parser.parse_args())
