"""Harness contracts only; these do not claim real browser acceptance."""
import inspect
import sys
from types import ModuleType

from scripts import qa_shared_fixture_testing as qa


def test_review_journey_never_precommits_or_retries_the_native_click(monkeypatch):
    events = []

    class Control:
        def __init__(self, name):
            self.name = name

        def __getattr__(self, action):
            return lambda *args: events.append((self.name, action, *args))

    class Page:
        def get_by_role(self, role, *, name, exact):
            assert exact
            return Control(name)

        def locator(self, selector):
            return Control(selector)

    # Unit-test our action ordering without requiring a browser installation.
    sync_api = ModuleType("playwright.sync_api")
    sync_api.expect = lambda control: control
    monkeypatch.setitem(sys.modules, "playwright.sync_api", sync_api)
    monkeypatch.setattr(qa, "idle", lambda page: events.append(("idle",)))
    monkeypatch.setattr(qa, "check", lambda *args: events.append(("check", args[1])))

    def durable(page, root, expected):
        assert root == "isolated-root" and expected == qa.REVIEW_TEXT
        events.append(("durable", expected))
        return {"revision": 2}

    monkeypatch.setattr(qa, "durable_activity", durable)
    monkeypatch.setattr(qa, "section_order", lambda page: [
        {'id': 'monthly_cover'}, {'id': 'monthly_activity'}, {'id': 'monthly_final'}, {'id': 'report_review'}])
    monkeypatch.setattr(qa, "navigate_sections", lambda page, target, **kwargs:
                        events.append(("navigate", target, kwargs)))
    qa.sequential_review_journey(Page(), "isolated-root", "synthetic-engine")
    fill = events.index(("Activity summary", "fill", qa.REVIEW_TEXT))
    click = events.index((".epc-section-next", "click"))
    durable_index = events.index(("durable", qa.REVIEW_TEXT))
    focus = events.index(("#report-review", "to_be_focused"))
    assert events[fill + 1:click] == [("Activity summary", "to_be_focused")]
    assert fill < click < durable_index < focus
    assert events.count((".epc-section-next", "click")) == 2
    assert events.count((".epc-section-next", "press", "Enter")) == 1
    assert len([event for event in events if event[:2] == ("navigate", "monthly_activity")]) == 3
    assert events.count(("Activity summary", "to_have_value", qa.REVIEW_TEXT)) == 2
    assert events.count(("durable", qa.REVIEW_TEXT)) == 3
    keyboard = events.index((".epc-section-next", "press", "Enter"))
    assert events[keyboard - 2:keyboard] == [
        (".epc-section-back", "press", "Tab"), (".epc-section-next", "to_be_focused")]


def test_continue_acceptance_requires_cover_before_sequential_activity():
    source = inspect.getsource(qa)
    start = source.index('phase["name"] = "enter ordered report/editor after import"')
    end = source.index('capture(page, name, "imported-current-report")', start)
    entry = source[start:end]
    assert '.st-key-epc_pair_monthly_cover' in entry
    assert entry.index('Continue starts directly at Cover') < entry.index('navigate_sections(page, "monthly_activity")')
    assert 'select_option' not in entry
    assert 'coverSection.contains(document.activeElement)' in entry


def test_original_download_waits_for_exact_resource_then_idle_and_uniqueness(monkeypatch):
    events = []

    class Control:
        def __init__(self, identity):
            self.identity = identity

        def get_by_role(self, role, *, name, exact):
            assert role == 'button' and name == 'Download unchanged original' and exact
            return Control(self.identity + '/button')

        def to_be_visible(self, **kwargs):
            events.append(('visible', self.identity, kwargs))

        def to_have_count(self, count):
            events.append(('count', self.identity, count))

    class Page:
        def locator(self, selector):
            return Control(selector)

        def get_by_role(self, role, *, name, exact):
            assert role == 'button' and name == 'Download unchanged original' and exact
            return Control('all-original-buttons')

    sync_api = ModuleType('playwright.sync_api')
    sync_api.expect = lambda control: control
    monkeypatch.setitem(sys.modules, 'playwright.sync_api', sync_api)
    monkeypatch.setattr(qa, 'idle', lambda page: events.append(('idle',)))
    result = qa.fixture_original_control(Page(), 'source-id', '0123456789abcdefextra')
    scope = '.st-key-_shared_fixture_download_source-id_0123456789abcdef'
    assert result.identity == scope + '/button'
    assert events == [('visible', scope, {'timeout': 45000}), ('idle',),
                      ('count', 'all-original-buttons', 1),
                      ('visible', scope + '/button', {})]


def test_caption_child_failure_is_aggregated_without_skipping_parent_journey():
    source = inspect.getsource(qa.main)
    child = source.index('caption_process = subprocess.Popen')
    journey = source.index('exercise(engine, name, base)')
    final = source.index('(OUT / "results.json").write_text')
    assert child < journey < final
    before_journey = source[child:journey]
    assert 'start_new_session=True' in before_journey
    assert 'os.killpg' in before_journey
    assert 'REPORT["failures"].append' in before_journey
    assert 'check=True' not in before_journey
