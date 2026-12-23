"""Synthetic inspection acceptance while the real Streamlit grid hydrates.

The test holds the grid JavaScript response across a genuine pointer gesture;
it does not delay, replace, or mock the application dataframe. Only the marked,
loopback-only synthetic fixture and invented workbook/PDF are accepted.
"""
import argparse
import asyncio
from io import BytesIO
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlparse
from urllib.request import urlopen

from openpyxl import Workbook
from playwright.async_api import async_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.qa_inspection_acceptance_diagnostic import OBSERVE
from scripts.qa_inspection_review_browser import free_port, inputs
from scripts.inspection_acceptance_diagnostic import validate_observations


def workbook(rows):
    book = Workbook()
    sheet = book.active
    sheet.title = 'Synthetic inspections'
    sheet.append(('Site', 'Equipment ID', 'Inspection date', 'Measurement type', 'Reading', 'Unit', 'Note'))
    for index in range(rows):
        sheet.append(('Demo North', f'DRIVE-{index}', '2026-09-12', 'Voltage', str(index), 'V', 'Inspected'))
    data = BytesIO()
    book.save(data)
    return data.getvalue()


async def settled(page, predicate):
    await page.wait_for_function("predicate => {const e=document.querySelector('[data-inspection-receipt]'); "
        "return e && document.querySelector('[data-testid=stApp]')?.getAttribute('data-test-script-state')==='notRunning' "
        "&& Function('v','return ('+predicate+')(v)')(JSON.parse(e.getAttribute('data-inspection-receipt')));}",
        arg=predicate, timeout=45000)
    assert await page.get_by_test_id('stException').count() == 0


# Sample the exact review only after Streamlit and its current layout settle.
# The browser still blocks the real grid module until after pointer-down.
_ACCEPT_GESTURE_READY = r'''({prior, count}) => {
    const capture = () => {
        const app = document.querySelector('[data-testid="stApp"]');
        const main = document.querySelector('[data-testid="stMain"]');
        const ready = document.querySelector('[data-inspection-receipt]');
        if (!main || !ready || app?.dataset.testScriptState !== 'notRunning') return null;
        const v = JSON.parse(ready.getAttribute('data-inspection-receipt'));
        if (v.decisions !== 0 || !v.originals_valid || v.fingerprint === prior) return null;
        const choices = [...main.querySelectorAll('button')].filter(n => !n.disabled &&
            !n.closest('[data-stale="true"], [inert], [hidden]') && n.getClientRects().length &&
            n.textContent.trim() === `Accept these ${count} readings`);
        if (choices.length !== 1) return null;
        const button = choices[0], {x,y,width,height} = button.getBoundingClientRect();
        if (width <= 0 || height <= 0) return null;
        return {button, fingerprint:v.fingerprint, revision:v.revision, box:{x,y,width,height},
            hit:button.contains(document.elementFromPoint(x+width/2,y+height/2)),
            state:{run:app.dataset.testScriptState, scroll:main.scrollTop}};
    };
    const current = capture(), previous = window.__qaGridGestureBaseline;
    window.__qaGridGestureBaseline = current;
    if (!current || !previous || current.button !== previous.button ||
        current.fingerprint !== previous.fingerprint || current.revision !== previous.revision ||
        current.state.scroll !== previous.state.scroll ||
        JSON.stringify(current.box) !== JSON.stringify(previous.box)) return false;
    return {box:current.box, state:current.state, hit:current.hit};
}'''


async def gesture_baseline(page, button, prior, count):
    deadline = time.monotonic() + 30
    for _ in range(3):
        budget = max(1, (deadline - time.monotonic()) * 1000)
        await button.scroll_into_view_if_needed(timeout=budget)
        await page.evaluate('() => {delete window.__qaGridGestureBaseline;}')
        result = await page.wait_for_function(_ACCEPT_GESTURE_READY, polling='raf',
            arg={'prior': prior, 'count': count}, timeout=max(1, (deadline - time.monotonic()) * 1000))
        try:
            sample = await result.json_value()
        finally:
            await result.dispose()
        if sample['hit']:
            return sample
    raise AssertionError('The settled, current Accept button never owned the intended pointer target')


async def check_touch_scroll(context, page, grid, rect, count):
    """Exercise trusted Chromium touch swipes in the native grid viewport."""
    session = await context.new_cdp_session(page)
    main = page.get_by_test_id('stMain')
    outer = await main.evaluate('node => node.scrollTop')

    async def scroll_info():
        return await grid.evaluate("""e => [...e.querySelectorAll('*')]
            .filter(n => n.scrollWidth > n.clientWidth + 100 || n.scrollHeight > n.clientHeight + 100)
            .map(n => ({top:n.scrollTop, ymax:n.scrollHeight-n.clientHeight,
                       left:n.scrollLeft, xmax:n.scrollWidth-n.clientWidth}))
            .sort((a,b) => b.ymax-a.ymax || b.xmax-a.xmax)[0]""")

    async def swipe(x, y, dx, dy):
        await session.send('Input.dispatchTouchEvent', {'type':'touchStart', 'touchPoints':[{'x':x, 'y':y}]})
        for step in range(1, 13):
            await session.send('Input.dispatchTouchEvent', {'type':'touchMove',
                'touchPoints':[{'x':x + dx * step/12, 'y':y + dy * step/12}]})
            await page.wait_for_timeout(15)
        await session.send('Input.dispatchTouchEvent', {'type':'touchEnd', 'touchPoints':[]})
        await page.wait_for_timeout(80)

    info = await scroll_info()
    assert info
    if count > 10:
        assert info['ymax'] > 100
        for _ in range(15):
            await swipe(rect['x'] + rect['width']/2, rect['y'] + min(rect['height']-40, 300), 0, -240)
            info = await scroll_info()
            if info['top'] >= info['ymax'] - 1:
                break
        assert info['top'] >= info['ymax'] - 1
    assert info['xmax'] > 100
    for _ in range(25):
        await swipe(rect['x'] + rect['width']-25, rect['y'] + rect['height'] * .65, -180, 0)
        info = await scroll_info()
        if info['left'] >= info['xmax'] - 1:
            break
    print('Synthetic touch end:', info, flush=True)
    assert info['left'] >= info['xmax'] - 1
    assert await main.evaluate('node => node.scrollTop') == outer
    await session.detach()


async def case(browser, url, server_log, out, rows, width, font_scale, mixed=False, keyboard=False, mobile=False):
    name = 'mixed-normal' if mixed else 'named-normal'
    count = 1 if mixed else rows
    offset = server_log.stat().st_size
    context = await browser.new_context(viewport={'width': width, 'height': 900}, has_touch=mobile, is_mobile=mobile)
    await context.add_cookies([{'name': 'epc_device_id', 'value': secrets.token_hex(16), 'url': url},
                               {'name': 'qa_accept_case', 'value': name, 'url': url}])
    gate, requested = asyncio.Event(), asyncio.Event()
    external = []
    geometry = {}

    async def measure(label):
        # Only numbers and fixed labels from the isolated synthetic DOM. This
        # is an observation, not a condition for changing product behavior.
        geometry[label] = await page.evaluate(r"""() => {
          const owners = [...document.querySelectorAll('[class*=st-key-inspection_ready_grid_]')].slice(0, 3);
          const panel = [...document.querySelectorAll('[data-testid=stExpander]')].find(n => n.querySelector('summary')?.textContent.includes('Inspection measurements'));
          const skeleton = panel?.querySelector('[data-testid=stSkeleton]');
          const owner = owners.length === 1 ? owners[0] : skeleton?.parentElement || null;
          const rect = node => { const r = node.getBoundingClientRect();
            return [r.x, r.y, r.width, r.height].map(v => Math.round(v * 100) / 100); };
          const ancestors = []; let current = owner;
          for (let i=0; current && i<6; i++, current=current.parentElement)
            ancestors.push({rect: rect(current), minHeight: getComputedStyle(current).minHeight,
                            display: getComputedStyle(current).display});
          const token = owner && [...owner.classList].find(c => c.startsWith('st-key-inspection_ready_grid_'));
          const styles = [...document.querySelectorAll('style')].slice(0, 512);
          const matches = token ? styles.filter(s => s.textContent.includes('.' + token + '{')) : [];
          return {time: performance.now(), ownerCount: owners.length, nativeFallback: !!skeleton, ancestors,
                  rulePresent: matches.length > 0, matchingStyles: matches.length,
                  matchingSheetCount: matches.filter(s => s.sheet !== null).length,
                  selectorMatches: !!token && owner.matches('.' + token),
                  scroll: document.querySelector('[data-testid=stMain]')?.scrollTop ?? null,
                  run: document.querySelector('[data-testid=stApp]')?.dataset.testScriptState || null};
        }""")

    async def route(request):
        target = urlparse(request.request.url)
        if target.scheme not in ('data', 'blob') and target.hostname not in {'127.0.0.1', 'localhost'}:
            external.append(True)
            await request.abort()
            return
        if '/DataFrame.' in target.path and target.path.endswith('.js'):
            requested.set()
            await gate.wait()
        await request.continue_()

    await context.route('**/*', route)
    await context.add_init_script(script=OBSERVE)
    await context.tracing.start(screenshots=True, snapshots=True)
    page = await context.new_page()
    page.set_default_timeout(30000)
    try:
        await page.goto(url, wait_until='domcontentloaded')
        await page.add_style_tag(content=f'html {{font-size: {16 * font_scale}px !important}}')
        await settled(page, 'v=>v.sources===0 && v.decisions===0')
        if mixed:
            data, pdf = inputs()
            files = [{'name': 'synthetic.xlsx', 'mimeType': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', 'buffer': data},
                     {'name': 'synthetic.pdf', 'mimeType': 'application/pdf', 'buffer': pdf}]
        else:
            files = {'name': 'synthetic-named.xlsx', 'mimeType': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', 'buffer': workbook(rows)}
        await page.locator('input[type=file]').set_input_files(files)
        await settled(page, f'v=>v.sources==={2 if mixed else 1} && v.originals_valid && v.decisions===0')
        panel = page.get_by_test_id('stExpander').filter(has=page.get_by_text('Inspection measurements', exact=True))
        if not await panel.evaluate("n=>(n.matches('details')?n:n.querySelector('details')).open"):
            await panel.locator('summary').click()
        old = json.loads(await page.locator('[data-inspection-receipt]').get_attribute('data-inspection-receipt'))
        await page.evaluate('window.__qaAcceptStart()')
        await page.get_by_role('button', name='Review current inspection files', exact=True).click()
        await settled(page, 'v=>v.decisions===0 && v.fingerprint!==' + json.dumps(old['fingerprint']))
        await asyncio.wait_for(requested.wait(), 30)
        button = page.get_by_role('button', name=f'Accept these {count} readings', exact=True)
        await button.wait_for()
        assert not gate.is_set()
        if keyboard:
            gate.set()
            grid = panel.get_by_test_id('stDataFrame')
            await grid.wait_for(timeout=30000)
            canvas = grid.locator('canvas[tabindex="0"]').first
            assert int(await grid.locator('[role=grid]').get_attribute('aria-rowcount')) == count + 1
            if mobile:
                await grid.scroll_into_view_if_needed()
                rect = await grid.bounding_box()
                await page.touchscreen.tap(rect['x'] + rect['width'] / 2,
                                           rect['y'] + min(rect['height'] / 2, 75))
                # WebKit exposes touch tap but not a native swipe in Playwright.
                # Chromium's CDP sends real touch input to the browser. This is
                # a simulation and does not replace a physical iPhone check.
                if browser.browser_type.name == 'chromium':
                    await check_touch_scroll(context, page, grid, rect, count)
            await canvas.focus()
            await page.keyboard.press('ArrowDown')
            await page.keyboard.press('Control+End')
            if count > 10:
                scroll = await grid.evaluate("""e => [...e.querySelectorAll('*')]
                    .filter(n => n.scrollHeight > n.clientHeight + 100)
                    .map(n => ({top:n.scrollTop, max:n.scrollHeight-n.clientHeight}))
                    .sort((a,b) => b.max-a.max)[0]""")
                assert scroll and scroll['top'] >= scroll['max'] - 1
            assert await canvas.evaluate('(node) => document.activeElement === node')
            await settled(page, 'v=>v.decisions===0 && v.originals_valid && v.fingerprint!==' + json.dumps(old['fingerprint']))
            await button.focus()
            assert await button.evaluate('(node) => document.activeElement === node')
            await page.keyboard.press('Enter')
            await settled(page, f'v=>v.decisions==={count} && v.originals_valid && v.valid')
            records = [json.loads(line.split('QA_ACCEPT ', 1)[1])
                       for line in server_log.read_bytes()[offset:].decode('utf-8').splitlines()
                       if 'QA_ACCEPT ' in line]
            records = [record for record in records if record.get('case') == name]
            assert sum(record.get('event') == 'accept_enter' and record.get('confirmed') is True
                       for record in records) == 1
            assert sum(record.get('event') == 'accept_return' and record.get('decisions') == count
                       for record in records) == 1
            assert not external
            print(f'PASS keyboard rows={count} width={width}', flush=True)
            return
        await measure('before_gesture_baseline')
        baseline = await gesture_baseline(page, button, old['fingerprint'], count)
        box, state = baseline['box'], baseline['state']
        geometry['gesture_baseline'] = baseline
        assert not gate.is_set()
        await page.mouse.move(box['x'] + box['width']/2, box['y'] + box['height']/2)
        await page.mouse.down()
        pressed = await page.evaluate("""() => (window.__qaAcceptEvents || [])
            .filter(e => e.type === 'pointerdown' && e.phase === 'capture' && e.trusted).at(-1)""")
        assert (pressed and pressed['run'] == 'notRunning' and pressed['target']['kind'] == 'accept'
                and pressed['target']['id'] == pressed['hit']['id']), pressed
        await measure('after_pointerdown')
        gate.set()
        grid = panel.get_by_test_id('stDataFrame')
        await grid.wait_for(timeout=30000)
        await page.wait_for_function("() => !!document.querySelector('[data-testid=stDataFrame] [role=grid]')")
        # Let the hydrated grid complete its normal layout, not an artificial
        # replacement. The second frame catches a layout scheduled at paint.
        await page.evaluate('() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))')
        await measure('after_hydration')
        after = await button.bounding_box()
        end_state = await page.evaluate("() => ({run:document.querySelector('[data-testid=stApp]').dataset.testScriptState, scroll:document.querySelector('[data-testid=stMain]').scrollTop})")
        assert end_state == state
        assert abs(after['y'] - box['y']) < 1, (box, after)
        assert int(await grid.locator('[role=grid]').get_attribute('aria-rowcount')) == count + 1
        assert await grid.locator('canvas[tabindex="0"]').count() >= 1
        await page.mouse.up()
        await settled(page, f'v=>v.decisions==={count} && v.originals_valid && v.valid')
        events = await page.evaluate('window.__qaAcceptEvents || []')
        records = [json.loads(line.split('QA_ACCEPT ', 1)[1])
                   for line in server_log.read_bytes()[offset:].decode('utf-8').splitlines()
                   if 'QA_ACCEPT ' in line]
        records = [record for record in records if record.get('case') == name]
        validate_observations(events, records, count, False)
        gestures = [event for event in events if event.get('phase') == 'capture'
                    and event.get('trusted') and event.get('type') in ('pointerdown', 'pointerup', 'click')
                    and event.get('target', {}).get('kind') == 'accept']
        assert [event['type'] for event in gestures] == ['pointerdown', 'pointerup', 'click']
        assert len({(event['target']['id'], event['target']['revision']) for event in gestures}) == 1
        assert all(event['run'] == 'notRunning' and event['decisions'] == 0 for event in gestures)
        assert all(event['hit'].get('id') == event['target']['id'] for event in gestures)
        assert sum(record.get('event') == 'accept_return' for record in records) == 1
        assert not external
        print(f'PASS {name} rows={count} width={width} font={font_scale}', flush=True)
    except Exception:
        out.mkdir(parents=True, exist_ok=True)
        await page.screenshot(path=str(out / 'failure.png'), full_page=True)
        (out / 'failure.html').write_text(await page.content(), encoding='utf-8')
        (out / 'events.json').write_text(json.dumps(await page.evaluate('window.__qaAcceptEvents || []'), indent=2), encoding='utf-8')
        raise
    finally:
        gate.set()
        out.mkdir(parents=True, exist_ok=True)
        (out / 'geometry.json').write_text(json.dumps(geometry, indent=2), encoding='utf-8')
        await context.tracing.stop(path=str(out / 'trace.zip'))
        await context.close()


async def main(engine):
    port = free_port()
    url = f'http://127.0.0.1:{port}'
    output_root = ROOT / 'test-artifacts' / 'inspection-grid-hydration'
    output_root.mkdir(parents=True, exist_ok=True)
    out = Path(tempfile.mkdtemp(prefix='run-', dir=output_root))
    print('Synthetic artifacts:', out, flush=True)
    with tempfile.TemporaryDirectory(prefix='inspection-diagnostic-') as directory:
        base = Path(directory)
        (base / 'monthly-dom-synthetic-only.marker').write_text('synthetic-monthly-dom-v1', encoding='ascii')
        env = dict(os.environ, EPC_DATA_DIR=str(base), EPC_MONTHLY_DOM_FIXTURE='1',
                   EPC_INSPECTION_REVIEW_FIXTURE='1', EPC_INSPECTION_DIAGNOSTIC='1',
                   ANTHROPIC_API_KEY='', SMARTSHEET_API_MODE='disabled')
        log_path = out / 'server.log'
        with log_path.open('w', encoding='utf-8') as log:
            process = subprocess.Popen([sys.executable, '-m', 'streamlit', 'run',
                'tests/fixtures/workspaces/inspection_acceptance_diagnostic.py', '--server.address', '127.0.0.1',
                '--server.port', str(port), '--server.headless', 'true', '--browser.gatherUsageStats', 'false'],
                cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
            try:
                for _ in range(300):
                    if process.poll() is not None:
                        raise RuntimeError('Synthetic fixture stopped')
                    try:
                        with urlopen(url + '/_stcore/health', timeout=1) as response:
                            if response.status == 200:
                                break
                    except OSError:
                        await asyncio.sleep(.1)
                else:
                    raise RuntimeError('Synthetic fixture did not start')
                async with async_playwright() as playwright:
                    browser = await getattr(playwright, engine).launch(headless=True)
                    try:
                        for rows, width, scale, mixed in [(1, 1280, 1, True), (5, 1280, 1, False),
                                                          (15, 390, 1.25, False), (50, 390, 1.5, False)]:
                            await case(browser, url, log_path, out / f'{engine}-{rows}-{width}', rows, width, scale, mixed)
                        await case(browser, url, log_path, out / f'{engine}-phone-50', 50, 390, 1.5, keyboard=True, mobile=True)
                        await case(browser, url, log_path, out / f'{engine}-phone-1', 1, 390, 2, keyboard=True, mobile=True)
                    finally:
                        await browser.close()
            finally:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--browser', choices=['chromium', 'webkit'], required=True)
    asyncio.run(main(parser.parse_args().browser))
