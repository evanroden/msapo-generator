"""Fixed-ID delivery evidence for the loopback synthetic Monthly browser test."""
from collections import deque
import json
import re

from google.protobuf.message import DecodeError
from playwright.sync_api import Error as BrowserError
from streamlit.proto.BackMsg_pb2 import BackMsg
from streamlit.proto.ForwardMsg_pb2 import ForwardMsg

LABELS = {
    "Sources": "sources", "Cover": "cover", "Review and download": "report_review",
    "Monthly Activity Summary": "activity", "Equipment Performance Issues": "issues",
    "Organizational Chart": "organization",
}
_IDS = frozenset(LABELS.values()) | {"other", "outside", "unavailable"}
_CONTROLS = '.st-key-monthly_page_navigation_top [role="combobox"]'
_BROWSER_PREFIX = "SYNTHETIC_MONTHLY_PICKER "
_MARKER = re.compile(r'<span hidden data-epc-monthly-surface="([a-z_]+)"></span>')
_SELECT_KEY = "_editor_page_select_top"
_STAGES = {"request", "boundary_end", "pointer_option", "click_option", "outgoing_section", "server_surface"}


def section_label(label):
    """Reduce known synthetic labels to fixed identifiers, never echo a value."""
    return LABELS.get(re.sub(r"^\d{1,2} of \d{1,2} · ", "", label), "other")


# The listener is passive and only records hits while the report picker is
# open. Look at the actual event target, not the locator the test asked for.
# In a mismatched click, preserve a fixed outside marker, never other text.
CLIENT_INIT = "(() => {\nconst labels = new Map(" + json.dumps(list(LABELS.items())) + r''');
const controls = ''' + json.dumps(_CONTROLS) + r''';
let observedDown = false;
const record = (kind, section) => console.info('SYNTHETIC_MONTHLY_PICKER ' + kind + ' ' + section);
function observe(event) {
    if (!event.isTrusted) return;
    const picker = [...document.querySelectorAll(controls)].find(node =>
        node.getAttribute('aria-expanded') === 'true' && node.getClientRects().length &&
        !node.closest('[data-epc-retired-monthly]'));
    if (event.type === 'pointerdown') observedDown = Boolean(picker);
    else if (!observedDown) return;
    const option = event.target?.closest?.('[role="option"]');
    const listbox = option?.closest('[role="listbox"]');
    const belongs = listbox && (picker ? picker.getAttribute('aria-controls') === listbox.id : observedDown);
    const id = belongs ? (labels.get(option.textContent.trim().replace(/^\d{1,2} of \d{1,2} · /, '')) || 'other') : 'outside';
    if (observedDown) record(event.type === 'pointerdown' ? 'pointer_option' : 'click_option', id);
    if (event.type === 'click') observedDown = false;
}
for (const type of ['pointerdown', 'click']) document.addEventListener(type, observe, {capture:true, passive:true});
})();'''


class PickerDelivery:
    def __init__(self):
        self.events = deque(maxlen=160)
        self.attempt = 0

    def _record(self, stage, section):
        if self.attempt and stage in _STAGES and section in _IDS:
            self.events.append({"attempt": self.attempt, "stage": stage, "section": section})

    def boundary(self, stage, title):
        if stage == "request":
            self.attempt += 1
        self._record(stage, section_label(title))

    def browser_message(self, text):
        if not text.startswith(_BROWSER_PREFIX):
            return
        tokens = text[len(_BROWSER_PREFIX):].split()
        if len(tokens) == 2 and tokens[0] in {"pointer_option", "click_option"}:
            self._record(*tokens)

    def sent(self, payload):
        # Decode only in memory. Never retain the payload, widget ID, other
        # values, protobuf error, or any unrecognized section label.
        if not self.attempt or not isinstance(payload, bytes) or _SELECT_KEY.encode() not in payload:
            return
        try:
            message = BackMsg.FromString(payload)
        except DecodeError:
            return
        if not message.HasField("rerun_script"):
            return
        for widget in message.rerun_script.widget_states.widgets:
            if widget.id.endswith(_SELECT_KEY) and widget.HasField("string_value"):
                self._record("outgoing_section", section_label(widget.string_value))

    def received(self, payload):
        if not self.attempt or not isinstance(payload, bytes) or b'data-epc-monthly-surface=' not in payload:
            return
        try:
            message = ForwardMsg.FromString(payload)
        except DecodeError:
            return
        delta = message.delta
        if not delta.HasField("new_element") or not delta.new_element.HasField("html"):
            return
        marker = _MARKER.match(delta.new_element.html.body.lstrip())
        if marker:
            self._record("server_surface", marker[1] if marker[1] in _IDS else "other")

    def failure_evidence(self, page):
        # Read the owned rendered surface once at the existing failure boundary.
        # This is separate from a server message, which may not have painted.
        try:
            visible = page.evaluate('''() => {
                const app = document.querySelector('[data-testid="stMainBlockContainer"]');
                const holder = app?._epcPagedMonthlyOwner?.node;
                if (!holder?.isConnected || holder.hasAttribute('data-epc-retired-monthly')) return null;
                return holder.querySelector('[data-epc-monthly-surface]')?.dataset.epcMonthlySurface || null;
            }''')
        except BrowserError:
            visible = None
        section = visible if isinstance(visible, str) and visible in _IDS else "unavailable"
        return {"events": list(self.events), "rendered_surface_at_failure": section}
