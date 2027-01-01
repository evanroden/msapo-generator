"""Keep application imports stable regardless of the pytest working directory."""

from __future__ import annotations

import os
import re
import shutil
import sys
import threading
from pathlib import Path

import pytest


REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

# pytest's own entry point, captured before any test runs. Streamlit's AppTest
# installs the script it runs as ``sys.modules['__main__']`` (see the fixture
# below); this snapshot is what spawned children must start from again.
_REAL_MAIN_MODULE = sys.modules.get("__main__")

# Existing suites drive the single-scroll Monthly editor; paged-editor tests
# opt in explicitly (tests/test_monthly_paged_editor.py).
os.environ.setdefault("EPC_MONTHLY_PAGED_EDITOR", "0")
os.environ.setdefault("EPC_FORM_PAGES", "0")


@pytest.fixture(autouse=True, scope="session")
def _private_memory_status_dir(tmp_path_factory):
    """Keep app.memory's failure-status files out of the machine's temp folder.

    Outage tests make the memory module record failures, and it publishes the
    counts for scripts/host_check.py in a status folder. Pointing that folder at
    a per-session directory (inherited by spawned app processes) means a test
    run never leaves counts behind for a real host check to report.
    """
    previous = os.environ.get("EPC_MEMORY_STATUS_DIR")
    os.environ["EPC_MEMORY_STATUS_DIR"] = str(tmp_path_factory.mktemp("memory-status"))
    yield
    if previous is None:
        os.environ.pop("EPC_MEMORY_STATUS_DIR", None)
    else:
        os.environ["EPC_MEMORY_STATUS_DIR"] = previous


@pytest.fixture(autouse=True)
def _restore_script_main_module():
    """Undo AppTest's replacement of ``sys.modules['__main__']`` after each test.

    A script run from a string lives in a temporary file, and
    multiprocessing's spawn start method re-executes ``__main__`` by path in
    every child it starts. A child spawned after such a test therefore
    re-runs that temporary script instead of the test target and dies on its
    first session-state read (``st.session_state['date_draft']``), so the
    fixture-process tests exit with code 1 instead of the expected 23 and
    the lifecycle events other tests wait for never fire. Restoring the
    genuine entry point after each test keeps spawned children starting
    from pytest's own no-op main.
    """
    yield
    if _REAL_MAIN_MODULE is not None:
        sys.modules["__main__"] = _REAL_MAIN_MODULE


def libreoffice_can_convert() -> bool:
    """Whether LibreOffice can actually open a DOCX or XLSX here.

    ``shutil.which("soffice")`` is NOT enough. ``libreoffice-core`` alone puts
    the binary on PATH while shipping neither import filter, so a conversion
    fails with "source file could not be loaded" -- a red test that looks like a
    code regression and is not one. This container is exactly that case.

    The filter registries are the thing that has to be present, and they arrive
    with ``libreoffice-writer`` and ``libreoffice-calc``. Probing for them rather
    than running a trial conversion keeps collection fast and deterministic.

    Skipping here is safe ONLY because CI cannot lose those packages silently:
    ``tests/test_expense_deployment.py`` pins the workflow's apt list against the
    Dockerfile's. Before that pin existed, every renderer test skipped on CI and
    the combined-PDF test had never once run there. Do not loosen one without
    the other.
    """
    return _converting_office_executable() is not None


def _office_candidates():
    """Every named office binary on PATH, in PATH order.

    Deliberately a raw PATH scan, not ``shutil.which``: fixtures legitimately
    redirect ``shutil.which`` to synthetic binaries, and discovery must keep
    describing the real environment underneath.
    """
    for directory in os.environ.get("PATH", "").split(os.pathsep):
        if not directory:
            continue
        for name in ("libreoffice", "soffice"):
            yield Path(directory) / name


def _registry_has_filters(binary: Path) -> bool:
    try:
        if not binary.is_file() or not os.access(binary, os.X_OK):
            return False
        registry = binary.resolve().parent.parent / "share" / "registry"
        if not registry.is_dir():
            registry = Path("/usr/lib/libreoffice/share/registry")
        return (registry / "writer.xcd").exists() and (registry / "calc.xcd").exists()
    except OSError:
        # A candidate inside an unreadable directory cannot convert here, but
        # it must not hide a later accessible candidate either.
        return False


def _converting_office_executable() -> Path | None:
    """The first PATH candidate that can actually convert here, or None.

    One selector for both the collection probe and the tests that need the
    real binary, so the capability answer and the runtime choice can never
    point at different candidates.
    """
    for candidate in _office_candidates():
        if _registry_has_filters(candidate):
            return candidate
    return None


def accessible_office_executable() -> str | None:
    """The converting office binary as a string, or None.

    Conversion tests use this instead of scanning PATH themselves so the
    collection probe and the test body agree on the exact executable.
    """
    candidate = _converting_office_executable()
    return str(candidate) if candidate is not None else None


requires_libreoffice = pytest.mark.skipif(
    not libreoffice_can_convert(),
    reason=(
        "LibreOffice cannot convert here: the writer/calc import filters are "
        "missing (libreoffice-core alone is not sufficient)"
    ),
)


@pytest.fixture(autouse=True)
def _no_ai_page_reads(monkeypatch):
    """No test sends a page to the AI reader; its own tests call it directly."""
    from app import monthly_report_page_ai_read as ai_read
    monkeypatch.setattr(ai_read, "fill_unread_pages", lambda profile, content: (content, ()))


@pytest.fixture(autouse=True)
def _fresh_visible_queue(monkeypatch):
    """Give every test its own A24 admission queue.

    ``QUEUE`` is process-wide and remembers how many previews were admitted in
    a row (``_preview_burst``). Without a fresh queue, a test that admits two
    previews changes which waiter the next test admits first: after
    tests/test_monthly_report_section_preview.py, a waiting export went
    ahead of a waiting Review in tests/test_review_preview_priority.py.
    """
    from app import monthly_report_visible_queue as visible
    monkeypatch.setattr(visible, "QUEUE", visible.VisibleFirstQueue())


@pytest.fixture(autouse=True)
def _fresh_source_view_cache():
    """Start each test without native source views remembered by another test.

    The cache is keyed by file bytes, so a test that patches the derivation to
    fail must not be handed a view that an earlier test built from the same
    fixture file.
    """
    from app import monthly_report_compatibility_view as compatibility_view
    compatibility_view.clear_view_cache()
    yield
    compatibility_view.clear_view_cache()


@pytest.fixture(autouse=True)
def _fresh_native_preview_caches():
    """Start each test without repeat-preview proofs remembered by another test.

    Both caches are keyed by verified source hashes, so a test that patches a
    scan or image read to fail must not be handed an earlier test's result.
    """
    from app import monthly_report_native_art_review as art
    from app import monthly_report_native_layout as layout
    art.clear_physical_cache()
    layout.clear_view_image_digests()


@pytest.fixture(autouse=True)
def _word_can_open_every_report(monkeypatch):
    """Hold every report file that a test builds to the rules Word insists on (#304).

    LibreOffice opens files that Word calls unreadable, so a PDF of a report
    says nothing about them. What an uploaded design breaks by itself is not
    held against the report that is made from it.
    """
    import word_file_rules
    from app import monthly_report_docx, monthly_report_native_layout, monthly_report_word_order
    built, design, open_design = {}, threading.local(), monthly_report_word_order.design_marks

    def opened(document):
        design.breaks = word_file_rules.of_design(document)
        return open_design(document)

    def kept(build):
        def run(*args, **kwargs):
            design.breaks = set()
            raw = build(*args, **kwargs)
            if isinstance(raw, bytes) and raw.startswith(b"PK"):
                built.setdefault(raw, design.breaks)
            return raw
        return run

    monkeypatch.setattr(monthly_report_word_order, "design_marks", opened)
    for module, name in ((monthly_report_docx, "_build_verified_docx"),
                         (monthly_report_native_layout, "_build_verified_native_docx")):
        monkeypatch.setattr(module, name, kept(getattr(module, name)))
    yield
    # A test may end while a report it asked for is still being built in the background.
    broken = {rule for raw, own in tuple(built.items()) for rule in word_file_rules.of_file(raw) - own}
    assert not broken, "Word may refuse a report file from this test: " + "; ".join(sorted(broken))


@pytest.fixture
def print_source_page_labels(monkeypatch):
    """Print automatic "file · page/item N" captions in rendered reports.

    Client reports leave these working labels off (#1780). Tests that find
    each attached page in the output by its label opt back in here.
    """
    import app.monthly_report_client_captions as captions
    monkeypatch.setattr(captions, "hide_source_page_labels", lambda draft: draft)


def _workflow_escape(value: str, *, property_value: bool = False) -> str:
    value = value.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
    if property_value:
        value = value.replace(":", "%3A").replace(",", "%2C")
    return value


def github_failure_annotation(path: str, line: int | None, title: str, message: str) -> str:
    """One GitHub Actions ``::error`` command for a failed test or collection.

    Coding agents that cannot run this suite locally read pull-request results
    through the checks API. An annotation carries the test id, file, line and
    the failure's last line there, without downloading the job log.
    """
    raw = [text.rstrip() for text in str(message or "").splitlines() if text.strip()]
    errors = [re.sub(r"^E\s+", "", text) for text in raw if re.match(r"^E\s", text)]
    summary = ("\n".join(errors[:8]) if errors else (raw[-1].strip() if raw else "failed"))[:900]
    return (f"::error file={_workflow_escape(path, property_value=True)},line={max(int(line or 0), 0) + 1},"
            f"title={_workflow_escape(title[:240], property_value=True)}::{_workflow_escape(summary)}")


class _GithubFailureAnnotations:
    """Print one annotation per failure when the suite runs on GitHub Actions."""

    def __init__(self, config):
        self.config = config

    def _emit(self, text):
        reporter = self.config.pluginmanager.get_plugin("terminalreporter")
        if reporter is not None:
            # Workflow commands must start a line; -q progress dots do not end one.
            reporter.write("\n" + text + "\n")
        else:
            print(text, flush=True)

    def pytest_runtest_logreport(self, report):
        if report.failed:
            path, line, _ = report.location
            self._emit(github_failure_annotation(path, line, f"{report.nodeid} ({report.when})",
                                                 report.longreprtext))

    def pytest_collectreport(self, report):
        if report.failed:
            path = report.nodeid.split("::", 1)[0] or "tests"
            self._emit(github_failure_annotation(path, 0, f"collection error: {report.nodeid or path}",
                                                 report.longreprtext))


def pytest_configure(config):
    if os.environ.get("GITHUB_ACTIONS") == "true":
        config.pluginmanager.register(_GithubFailureAnnotations(config), "github-failure-annotations")
