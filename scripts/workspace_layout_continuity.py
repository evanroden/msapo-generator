"""One unsaved field through every screen shape, on synthetic forms only (#305).

Window sizes, browser zoom (as the smaller window it leaves a page), fold
segments, an input method, a slow answer and a lost connection are simulated
here. Nothing in this file stands for a real device.
"""
from __future__ import annotations

import time

from streamlit.proto.BackMsg_pb2 import BackMsg

BOOK = [{'x': 0, 'y': 0, 'width': 820, 'height': 900}, {'x': 860, 'y': 0, 'width': 580, 'height': 900}]
TABLETOP = [{'x': 0, 'y': 0, 'width': 1440, 'height': 380}, {'x': 0, 'y': 410, 'width': 1440, 'height': 490}]
UNUSABLE = [{'x': 0, 'y': 0, 'width': 0, 'height': 900}, {'x': 860, 'y': 0, 'width': 580, 'height': 900}]

# Name, window size, what the browser reports as fold segments, and the layout
# it has to lead to (None where the form's own sidebar decides).
SHAPES = (
    ('portrait', 669, 885, None, 'wide'),
    ('landscape', 885, 669, None, None),
    ('keyboard-open', 669, 420, None, None),
    ('phone', 390, 844, None, 'compact'),
    ('phone-landscape', 844, 390, None, None),
    ('zoom-200', 720, 450, None, None),
    ('zoom-400', 320, 256, None, 'compact'),
    ('desktop', 1440, 900, None, 'wide'),
    ('book', 1440, 900, BOOK, 'book'),
    ('tabletop', 1440, 900, TABLETOP, 'tabletop'),
    ('no-segments', 1440, 900, [], 'wide'),
    ('unusable-segments', 1440, 900, UNUSABLE, 'wide'),
    ('unfolded', 1440, 900, None, 'wide'),
)

REMEMBER = """field => {
  window.__epcContinuityField = field;
  if (field.__epcContinuityWatched) return;
  field.__epcContinuityWatched = true;
  window.__epcComposition = {open: false, started: 0, ended: 0};
  field.addEventListener('compositionstart', () => {
    window.__epcComposition.open = true; window.__epcComposition.started += 1; });
  field.addEventListener('compositionend', () => {
    window.__epcComposition.open = false; window.__epcComposition.ended += 1; });
}"""

SETTLE = """async wanted => {
  const field = window.__epcContinuityField;
  let last = '', still = 0;
  for (let frame = 0; frame < 600; frame++) {
    const mode = document.querySelector('.epc-workspace:not([data-epc-retired-monthly])')?.dataset.epcMode;
    const box = field.getBoundingClientRect();
    const now = JSON.stringify([mode, box.top, box.left, box.width, box.height]);
    // While a run is in progress the layout is measured only now and then. A
    // run cut off together with the connection never reports its end.
    const app = document.querySelector('[data-testid="stApp"]');
    const running = app?.getAttribute('data-test-script-state') === 'running' &&
      app.getAttribute('data-test-connection-state') === 'CONNECTED';
    still = now === last && mode && !running && (!wanted || mode === wanted) ? still + 1 : 0;
    if (still >= 5) return mode;
    last = now;
    await new Promise(requestAnimationFrame);
  }
  throw new Error('The layout did not settle: ' + last);
}"""

OBSERVE = """field => {
  const box = node => {
    const r = node?.getBoundingClientRect();
    return r && r.width && r.height && getComputedStyle(node).visibility === 'visible' ?
      {left: r.left, top: r.top, right: r.right, bottom: r.bottom} : null;
  };
  const place = field.getBoundingClientRect();
  const middle = Math.min(innerWidth - 1, Math.max(0, place.left + place.width / 2));
  let visible = 0;
  for (let y = Math.max(0, Math.ceil(place.top)); y < Math.min(innerHeight, place.bottom); y++)
    visible += document.elementFromPoint(middle, y) === field;
  return {value: field.value, start: field.selectionStart, end: field.selectionEnd,
    focused: document.activeElement === field, same: field === window.__epcContinuityField,
    composition: {...window.__epcComposition}, disabled: field.disabled,
    visible, height: place.height, field: box(field),
    preview: box(field.closest('.epc-workspace-pair')?.querySelector('.epc-workspace-reference')),
    overflow: document.documentElement.scrollWidth - innerWidth};
}"""


def expect(target):
    # Imported late: the plain test run has no browser package and needs none.
    from playwright.sync_api import expect as browser_expect
    return browser_expect(target)


class Connection:
    """The page's own connection: which runs it asks for, and ways to slow or lose it.

    Notes only whether a request came from a fragment and whether the watched
    entry was part of it; no other value is kept.
    """

    def __init__(self, page):
        self.page, self.online, self.socket, self.held = page, True, None, None
        self.watch(None)
        page.route_web_socket('**/_stcore/stream*', self._attach)
        page.route('**/_stcore/*', lambda route: route.fallback() if self.online else route.abort())

    def _attach(self, socket):
        if not self.online:
            socket.close(code=1001)
            return
        self.socket = socket
        server = socket.connect_to_server()

        def sent(payload):
            message = BackMsg.FromString(payload)
            if message.WhichOneof('type') == 'rerun_script':
                run = message.rerun_script
                self.requests.append({'fragment': bool(run.fragment_id), 'entry': any(
                    self.entry in (widget.string_value, widget.double_value) for widget in run.widget_states.widgets)})
            server.send(payload)

        def answered(payload):
            if self.held is None:
                socket.send(payload)
            else:
                self.held.append(payload)

        socket.on_message(sent)
        server.on_message(answered)

    def watch(self, entry):
        """Look for this entry, text or number, in the requests from here on."""
        self.entry, self.requests = entry, []

    def delivered(self):
        return any(request['entry'] for request in self.requests)

    def wait_delivered(self):
        deadline = time.monotonic() + 20
        while not self.delivered() and time.monotonic() < deadline:
            self.page.wait_for_timeout(100)
        assert self.delivered(), f'The entry never reached the server: {self.requests}'

    def hold_answers(self):
        """Keep what the server sends, in order, until release_answers."""
        self.held = []

    def release_answers(self):
        answers, self.held = self.held, None
        for payload in answers:
            self.socket.send(payload)
        return len(answers)

    def _state(self, state):
        expect(self.page.get_by_test_id('stApp')).to_have_attribute(
            'data-test-connection-state', state, timeout=60000)

    def lose(self):
        self.online = False
        self.socket.close(code=1001)
        self._state('PINGING_SERVER')

    def restore(self):
        self.online = True
        self._state('CONNECTED')


def idle(page):
    expect(page.get_by_test_id('stApp')).to_have_attribute('data-test-script-state', 'notRunning', timeout=60000)


def reshape(page, name):
    """Give the page one of SHAPES and wait until its layout has settled."""
    _, width, height, segments, wanted = next(shape for shape in SHAPES if shape[0] == name)
    page.set_viewport_size({'width': width, 'height': height})
    page.evaluate("""segments => {
      Object.defineProperty(window, 'viewport', {configurable: true, value: segments ? {segments} : undefined});
      window.dispatchEvent(new Event('resize'));
    }""", segments)
    return page.evaluate(SETTLE, wanted)


def _on_one_side(box, segment, across):
    """Is the box on this side of the fold, and is enough of it to be seen there?"""
    start, end = ('left', 'right') if across == 'x' else ('top', 'bottom')
    size = 'width' if across == 'x' else 'height'
    seen = min(box['bottom'], segment['y'] + segment['height']) - max(box['top'], segment['y'])
    return (box[start] >= segment[across] - 1 and box[end] <= segment[across] + segment[size] + 1
            and seen >= min(120, box['bottom'] - box['top']) - 2)


def _same_writing(before, seen, where):
    for key in ('value', 'start', 'end', 'focused', 'same', 'composition'):
        assert seen[key] == before[key], f'{where}: {key} was {before[key]!r}, is {seen[key]!r}'


def _usable(page, field, name, mode):
    seen = field.evaluate(OBSERVE)
    size = next(shape for shape in SHAPES if shape[0] == name)
    assert seen['visible'] >= min(seen['height'] - 2, 44), f'{name}: the field is covered or off screen: {seen}'
    assert seen['overflow'] <= 1, f'{name}: the page scrolls sideways: {seen}'
    if mode in ('book', 'tabletop'):
        across = 'x' if mode == 'book' else 'y'
        own = [side for side in size[3] if _on_one_side(seen['field'], side, across)]
        assert len(own) == 1, f'{name}: the field crosses the fold: {seen}'
        other = next(side for side in size[3] if side is not own[0])
        assert seen['preview'] and _on_one_side(seen['preview'], other, across), (
            f'{name}: the preview is not on the other side of the fold: {seen}')
    return seen


def start_writing(page, field, connection, entry):
    """Type the entry over what the field holds and stay in the field."""
    field.scroll_into_view_if_needed()
    field.click()
    page.keyboard.press('ControlOrMeta+a')
    connection.watch(entry)
    page.keyboard.type(str(entry))
    field.evaluate(REMEMBER)


def through_shapes(page, field, connection, counts, *, names=tuple(shape[0] for shape in SHAPES)):
    """Every shape keeps the same field, its text and selection, and asks the server for nothing.

    A preview that becomes visible may still be drawn: that is a fragment of
    its own, never a run of the form, a saved draft or a finished document.
    """
    if not field.evaluate('() => window.__epcComposition.open'):
        field.evaluate('field => field.setSelectionRange(10, 16)')
    before, count = field.evaluate(OBSERVE), counts()
    asked, rows = len(connection.requests), []
    for name in names:
        mode = reshape(page, name)
        seen = _usable(page, field, name, mode)
        _same_writing(before, seen, name)
        rows.append({'shape': name, 'mode': mode, 'visible': seen['visible'],
                     'preview': bool(seen['preview']), 'overflow': seen['overflow']})
    runs = [request for request in connection.requests[asked:] if not request['fragment']]
    assert not runs and not connection.delivered(), f'A layout change ran the form: {connection.requests[asked:]}'
    idle(page)
    assert counts() == count, f'A layout change had a side effect: {count} -> {counts()}'
    return rows


def typing_goes_on(page, field, text):
    """The next keys replace the selection that was there before every change."""
    page.keyboard.type(text[10:16])
    seen = field.evaluate(OBSERVE)
    assert (seen['value'], seen['start'], seen['end']) == (text, 16, 16), seen


def compose_through_shapes(page, field, connection, counts, text):
    """An unfinished composition stays open through layout changes (Chromium only)."""
    field.evaluate('field => field.setSelectionRange(10, 16)')
    browser = page.context.new_cdp_session(page)
    browser.send('Input.imeSetComposition', {'text': 'にほ', 'selectionStart': 2, 'selectionEnd': 2})
    seen = field.evaluate(OBSERVE)
    assert seen['composition'] == {'open': True, 'started': 1, 'ended': 0}, seen
    rows = through_shapes(page, field, connection, counts,
                          names=('portrait', 'phone', 'desktop', 'book', 'tabletop', 'unfolded'))
    browser.send('Input.insertText', {'text': '日本'})
    seen = field.evaluate(OBSERVE)
    assert seen['composition'] == {'open': False, 'started': 1, 'ended': 1}, seen
    assert seen['value'] == text[:10] + '日本' + text[16:], seen
    field.evaluate('field => field.setSelectionRange(10, 12)')
    page.keyboard.type(text[10:16])
    assert field.input_value() == text
    browser.detach()
    return [row['shape'] for row in rows]


def survive_lost_connection(page, field, connection):
    """The watched entry stays on screen, and reaches the server without another press.

    A browser may leave the focus in a field that cannot be used for a while.
    The person is then still writing, and leaving the field hands it over.
    """
    shown = field.input_value()
    assert shown == str(connection.entry) and not connection.delivered()
    asked = len(connection.requests)
    connection.lose()
    expect(field).to_be_disabled()
    assert field.input_value() == shown
    for name in ('phone', 'desktop'):
        reshape(page, name)
        assert field.input_value() == shown, name
    connection.restore()
    expect(field).to_be_enabled(timeout=60000)
    still_writing = field.evaluate('field => document.activeElement === field')
    if still_writing:
        page.keyboard.press('Tab')
    connection.wait_delivered()
    sent = connection.requests[asked:]
    idle(page)
    assert field.evaluate('field => field === window.__epcContinuityField')
    return {'requests': len(sent), 'with_entry': sum(request['entry'] for request in sent),
            'focus_stayed': still_writing}


def survive_late_answer(page, field, connection, first, second, arrived):
    """What the server says about one entry comes while the next is being typed.

    `arrived` waits until the page shows that answer, a new preview included.
    """
    start_writing(page, field, connection, first)
    connection.hold_answers()
    page.keyboard.press('Tab')
    connection.wait_delivered()
    start_writing(page, field, connection, second)
    before = field.evaluate(OBSERVE)
    assert before['value'] == second and before['focused'], before
    late = connection.release_answers()
    assert late, 'The server had answered before the next words were typed'
    arrived()
    idle(page)
    _same_writing(before, field.evaluate(OBSERVE), 'late answer')
    assert not connection.delivered(), 'Words still being typed went out with the late answer'
    page.keyboard.press('Tab')
    connection.wait_delivered()
    idle(page)
    assert field.input_value() == second
    return {'late_messages': late}
