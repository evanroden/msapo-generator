"""The finished-PDF viewer uses only exact current-session bytes; never history."""
from contextlib import contextmanager
from hashlib import sha256
from types import SimpleNamespace

import pytest

from app import monthly_report_output_ui as output_ui
from app import reference_preview


@pytest.fixture
def rendered(monkeypatch):
    state, previews, containers, captions, info, headings, hashes = {}, [], [], [], [], [], []

    @contextmanager
    def container(*, key):
        containers.append(key)
        yield

    monkeypatch.setattr(output_ui.st, "session_state", state)
    monkeypatch.setattr(output_ui.st, "container", container)
    monkeypatch.setattr(output_ui.st, "expander", lambda *a, **k: container(key="verification"))
    monkeypatch.setattr(output_ui.st, "code", lambda value, **k: hashes.append(value))
    monkeypatch.setattr(output_ui.st, "markdown", headings.append)
    monkeypatch.setattr(output_ui.st, "caption", captions.append)
    monkeypatch.setattr(output_ui.st, "info", info.append)
    monkeypatch.setattr(reference_preview, "render_reference", lambda **kwargs: previews.append(kwargs))
    return SimpleNamespace(state=state, previews=previews, containers=containers,
                           captions=captions, info=info, headings=headings, hashes=hashes)


def package(*, pdf=b"%PDF-synthetic", fingerprint="draft-1"):
    return SimpleNamespace(docx=b"word", pdf=pdf, pdf_name="final.pdf",
                           fingerprint=fingerprint)


def test_exact_current_package_renders_existing_pdf_bytes_only(rendered):
    current = package()
    rendered.state["monthly_package"] = current
    draft = SimpleNamespace(fingerprint="draft-1")

    output_ui.render_current_session_pdf_preview(current, draft, "monthly", session_scope="session-A")

    assert rendered.containers == ["monthly_finished_pdf_view", "verification"]
    assert rendered.headings == ["**Final PDF · current draft**"]
    assert len(rendered.previews) == 1
    shown = rendered.previews[0]
    assert shown["key"] == "finished_report_pdf"
    assert shown["raw"] is current.pdf and shown["filename"] == "final.pdf"
    assert shown["owner_scope"] == output_ui._final_pdf_scope("monthly", "session-A")
    # Hashes belong in the optional verification panel, not ordinary captions.
    assert not any(sha256(current.pdf).hexdigest() in caption or sha256(current.docx).hexdigest() in caption
                   for caption in rendered.captions)
    assert rendered.hashes == [sha256(current.docx).hexdigest(), sha256(current.pdf).hexdigest()]
    assert shown["focus_on_open"] is True


def test_saved_version_caller_can_label_the_same_exact_view(rendered):
    current = package()
    rendered.state["monthly_package"] = current
    output_ui.render_current_session_pdf_preview(
        current, SimpleNamespace(fingerprint="draft-1"), "monthly", session_scope="session-A",
        heading="Final PDF · selected saved version")
    assert rendered.headings == ["**Final PDF · selected saved version**"]
    assert rendered.previews[0]["raw"] is current.pdf
    assert output_ui.MAX_INLINE_FINAL_PDF_BYTES > 25 * 1024 * 1024


@pytest.mark.parametrize("change", ("retired", "different_package", "different_draft", "no_pdf"))
def test_no_preview_for_retired_or_wrong_package(rendered, change):
    current = package()
    rendered.state["monthly_package"] = current
    draft = SimpleNamespace(fingerprint=current.fingerprint)
    candidate = current
    if change == "retired":
        rendered.state.pop("monthly_package")
    elif change == "different_package":
        candidate = package()
    elif change == "different_draft":
        draft = SimpleNamespace(fingerprint="draft-2")
    else:
        candidate = package(pdf=None)
        rendered.state["monthly_package"] = candidate

    output_ui.render_current_session_pdf_preview(candidate, draft, "monthly", session_scope="session-A")
    assert rendered.previews == [] and rendered.containers == []


@pytest.mark.parametrize("pdf", (b"not-a-pdf",))
def test_non_pdf_bytes_do_not_reach_the_viewer(rendered, pdf):
    current = package(pdf=pdf)
    rendered.state["monthly_package"] = current
    output_ui.render_current_session_pdf_preview(
        current, SimpleNamespace(fingerprint="draft-1"), "monthly", session_scope="session-A")
    assert rendered.containers and not rendered.previews
    assert "unavailable" in rendered.info[-1].lower()


def test_changed_pdf_bytes_reuse_scope_but_never_invent_old_bytes(rendered):
    a = package(pdf=b"%PDF-a")
    rendered.state["monthly_package"] = a
    draft = SimpleNamespace(fingerprint="draft-1")
    output_ui.render_current_session_pdf_preview(a, draft, "monthly", session_scope="session-A")
    b = package(pdf=b"%PDF-b")
    rendered.state["monthly_package"] = b
    output_ui.render_current_session_pdf_preview(b, draft, "monthly", session_scope="session-A")
    assert [v["raw"] for v in rendered.previews] == [b"%PDF-a", b"%PDF-b"]
    assert rendered.previews[0]["owner_scope"] == rendered.previews[1]["owner_scope"]
    # The reference renderer binds that owner/key to the content's SHA-256 and
    # invalidates its old raster/ticket on a different payload.
    assert rendered.containers.count("monthly_finished_pdf_view") == 2


def test_scopes_are_isolated_and_cleanup_targets_only_the_active_view(monkeypatch, rendered):
    disposed = []
    monkeypatch.setattr(reference_preview, "discard_reference_scope", disposed.append)
    one = output_ui._final_pdf_scope("monthly", "session-A")
    other = output_ui._final_pdf_scope("monthly", "session-B")
    another_report = output_ui._final_pdf_scope("other-monthly", "session-A")
    assert len({one, other, another_report}) == 3
    output_ui.discard_current_session_pdf_preview("monthly", "session-A")
    assert disposed == [one]


@pytest.mark.parametrize("prefix,scope", (("", "session"), ("report", ""), (None, "session")))
def test_no_anonymous_preview_scope(prefix, scope):
    with pytest.raises(ValueError):
        output_ui._final_pdf_scope(prefix, scope)


@pytest.mark.parametrize("replacement_pdf", (None, b"%PDF-new"))
def test_replacement_retires_old_fragments_before_new_package_becomes_current(
    monkeypatch, rendered, replacement_pdf
):
    previous = package(pdf=b"%PDF-previous")
    rendered.state["monthly_package"] = previous
    discarded = []

    def discard(owner):
        discarded.append((owner, rendered.state["monthly_package"] is previous))

    monkeypatch.setattr(reference_preview, "discard_reference_scope", discard)
    replacement = package(pdf=replacement_pdf)
    output_ui.replace_current_session_pdf_package("monthly", "session-A", replacement)

    # The previous byte-backed fragment is retired while it is still the
    # current package, before any new package (even a failed PDF retry) takes over.
    scope = output_ui._final_pdf_scope("monthly", "session-A")
    assert discarded == [(scope, True)]
    assert rendered.state["monthly_package"] is replacement
    output_ui.render_current_session_pdf_preview(
        replacement, SimpleNamespace(fingerprint="draft-1"),
        "monthly", session_scope="session-A",
    )
    assert bool(rendered.previews) == bool(replacement_pdf)
    # With no usable PDF, rendering revokes the same scope once more for any
    # late callback from the retired fragment; it never shows the old bytes.
    assert discarded[1:] == ([] if replacement_pdf else [(scope, False)])


def test_same_package_rerender_does_not_dispose_current_preview(monkeypatch, rendered):
    current = package()
    rendered.state["monthly_package"] = current
    discarded = []
    monkeypatch.setattr(reference_preview, "discard_reference_scope", discarded.append)
    output_ui.replace_current_session_pdf_package("monthly", "session-A", current)
    assert discarded == []
    assert rendered.state["monthly_package"] is current


def test_guided_generation_and_retry_use_atomic_ticket_retirement():
    from pathlib import Path

    guided = (Path(__file__).resolve().parents[1] / "app/monthly_report_guided.py").read_text()
    assert guided.count(
        "replace_current_session_pdf_package(prefix, _rich_text_scope(prefix), package)"
    ) == 2
    assert 'st.session_state[prefix + "_package"] = package' not in guided


def test_import_rotates_epoch_after_retiring_old_pdf_owner(monkeypatch, rendered):
    """Importing the same report must not target the NEW scope for cleanup."""
    from app import monthly_report_guided as guided

    rendered.state["monthly_rich_text_epoch"] = "prior-report-incarnation"
    prior_scope = guided._rich_text_scope("monthly")
    discarded = []

    def retire(owner):
        # An old fragment remains valid if the epoch has already rotated.
        assert rendered.state["monthly_rich_text_epoch"] == "prior-report-incarnation"
        assert guided._rich_text_scope("monthly") == prior_scope
        discarded.append(owner)

    monkeypatch.setattr(reference_preview, "discard_reference_scope", retire)
    guided._rotate_rich_text_epoch("monthly")
    assert discarded == [output_ui._final_pdf_scope("monthly", prior_scope)]
    assert rendered.state["monthly_rich_text_epoch"] != "prior-report-incarnation"
    assert guided._rich_text_scope("monthly") != prior_scope


def test_first_editor_epoch_has_no_previous_pdf_owner(monkeypatch, rendered):
    from app import monthly_report_guided as guided

    discarded = []
    monkeypatch.setattr(reference_preview, "discard_reference_scope", discarded.append)
    guided._rotate_rich_text_epoch("monthly")
    assert rendered.state["monthly_rich_text_epoch"]
    assert discarded == []


def test_guided_import_calls_guarded_scope_rotation():
    from pathlib import Path

    guided = (Path(__file__).resolve().parents[1] / "app/monthly_report_guided.py").read_text()
    assert guided.count("_rotate_rich_text_epoch(prefix)") == 2


def test_recovery_whole_copy_replacement_disposes_old_pdf_scope(monkeypatch, rendered):
    """Use-newer path must retire old fragments BEFORE it removes the epoch."""
    from app import monthly_report_active_conflict_ui as conflict
    from app import monthly_report_guided as guided

    previous = package(pdf=b"%PDF-previous")
    rendered.state["monthly_package"] = previous
    rendered.state["monthly_rich_text_epoch"] = "previous-incarnation"
    old_scope = guided._rich_text_scope("monthly")
    retired = []

    def discard(scope):
        assert rendered.state["monthly_package"] is previous
        assert rendered.state["monthly_rich_text_epoch"] == "previous-incarnation"
        assert guided._rich_text_scope("monthly") == old_scope
        retired.append(scope)

    monkeypatch.setattr(reference_preview, "discard_reference_scope", discard)
    newer = SimpleNamespace(draft=SimpleNamespace(fingerprint="newer-draft"), assets=(),
                            base_snapshot_revision=4, revision=7,
                            generation="newer-generation", updated_at="now")
    conflict._use_newer("monthly", newer)

    assert retired == [output_ui._final_pdf_scope("monthly", old_scope)]
    assert "monthly_package" not in rendered.state
    assert rendered.state["monthly_draft"] is newer.draft
    assert rendered.state["monthly_rich_text_epoch"] != "previous-incarnation"
    assert guided._rich_text_scope("monthly") != old_scope


def test_newer_copy_first_session_needs_no_old_pdf_retirement(monkeypatch, rendered):
    from app import monthly_report_active_conflict_ui as conflict

    disposed = []
    monkeypatch.setattr(reference_preview, "discard_reference_scope", disposed.append)
    newer = SimpleNamespace(draft=SimpleNamespace(fingerprint="newer-draft"), assets=(),
                            base_snapshot_revision=1, revision=2,
                            generation="test-generation", updated_at="now")
    conflict._use_newer("monthly", newer)
    assert not disposed
    assert rendered.state["monthly_draft"] is newer.draft


def test_pdf_artifact_identity_tracks_exact_bytes_independently_of_word_save_receipt():
    first = package(pdf=b"%PDF-first")
    changed_pdf = package(pdf=b"%PDF-second")
    changed_word = package(pdf=b"%PDF-first")
    changed_word.docx = b"new Word layout"
    absent = package(pdf=None)

    assert output_ui.package_identity(first) == output_ui.package_identity(changed_pdf)
    assert output_ui.final_pdf_artifact_identity(first) == (
        first.fingerprint, sha256(first.docx).hexdigest(), sha256(first.pdf).hexdigest())
    assert output_ui.final_pdf_artifact_identity(first) != output_ui.final_pdf_artifact_identity(changed_pdf)
    assert output_ui.final_pdf_artifact_identity(first) != output_ui.final_pdf_artifact_identity(changed_word)
    assert output_ui.final_pdf_artifact_identity(absent) is None
    assert output_ui.final_pdf_artifact_identity(package(pdf="not bytes")) is None


def test_edited_draft_retires_old_pages_before_late_callback(monkeypatch, rendered):
    current = package(pdf=b"%PDF-old")
    rendered.state["monthly_package"] = current
    retired = []
    monkeypatch.setattr(reference_preview, "discard_reference_scope", retired.append)

    output_ui.render_current_session_pdf_preview(
        current, SimpleNamespace(fingerprint="draft-1"), "monthly", session_scope="session-A")
    assert len(rendered.previews) == 1
    output_ui.render_current_session_pdf_preview(
        current, SimpleNamespace(fingerprint="edited-draft"), "monthly", session_scope="session-A")
    assert len(rendered.previews) == 1  # never show the previous PDF as the current draft
    assert retired == [output_ui._final_pdf_scope("monthly", "session-A")]
    assert rendered.containers.count("monthly_finished_pdf_view") == 1

    # A revert to the exact prior fingerprint can re-admit the actual bytes,
    # but only through a fresh authorized owner/ticket, not the old callback.
    output_ui.render_current_session_pdf_preview(
        current, SimpleNamespace(fingerprint="draft-1"), "monthly", session_scope="session-A")
    assert len(rendered.previews) == 2


def test_last_created_output_receipt_is_scope_bound_without_old_file_bytes(monkeypatch, rendered):
    warnings = []
    monkeypatch.setattr(output_ui.st, "warning", warnings.append)
    previous = package(pdf=b"%PDF-old")

    output_ui.replace_current_session_pdf_package("monthly", "session-A", previous)
    assert rendered.state["monthly_last_created_output"] == ("session-A", "draft-1")
    assert output_ui.outdated_output_status(
        "monthly", "session-A", SimpleNamespace(fingerprint="draft-1")) is False
    assert output_ui.outdated_output_status(
        "monthly", "session-B", SimpleNamespace(fingerprint="edited")) is False

    # The real guided editor drops finished bytes before showing the warning.
    rendered.state.pop("monthly_package")
    assert output_ui.outdated_output_status(
        "monthly", "session-A", SimpleNamespace(fingerprint="edited")) is True
    assert len(warnings) == 1 and "Earlier files were retired" in warnings[0]
    assert "monthly_package" not in rendered.state
    assert all(type(value) is not bytes for value in rendered.state.values())


def test_current_pdf_real_raster_parity_and_retired_callbacks(monkeypatch):
    """Use the real reference admission, viewport and raster cache, not a viewer stub."""
    import pymupdf
    from app import monthly_report_preview_store as store_module
    from app import monthly_report_final_preview_store as final_store_module

    state, surfaces, views, captions = {}, [], [], []
    clock = [100.0]
    store = final_store_module.FinalPreviewStore(max_age=10)
    monkeypatch.setattr(store_module, "monotonic", lambda: clock[0])
    monkeypatch.setattr(final_store_module, "monotonic", lambda: clock[0])
    monkeypatch.setattr(reference_preview, "FINAL_STORE", store)
    monkeypatch.setattr(output_ui.st, "session_state", state)
    monkeypatch.setattr(output_ui.st, "fragment", lambda fn: surfaces.append(fn) or fn)
    monkeypatch.setattr(reference_preview, "render_view", lambda **kw: views.append(kw))

    @contextmanager
    def container(*, key):
        yield

    monkeypatch.setattr(output_ui.st, "container", container)
    monkeypatch.setattr(output_ui.st, "expander", lambda *a, **k: container(key="verification"))
    monkeypatch.setattr(output_ui.st, "code", lambda *a, **k: None)
    monkeypatch.setattr(output_ui.st, "markdown", lambda text: None)
    monkeypatch.setattr(output_ui.st, "caption", captions.append)

    def synthetic_pdf(marker):
        with pymupdf.open() as document:
            for index in range(2):
                page = document.new_page(width=240 + 20 * index, height=180)
                page.insert_text((20, 40), f"Synthetic {marker}, page {index + 1}")
            return document.tobytes()

    def expected_rasters(raw):
        with pymupdf.open(stream=raw, filetype="pdf") as document:
            return tuple((index, page.get_pixmap(
                matrix=pymupdf.Matrix(96 / 72, 96 / 72),
                colorspace=pymupdf.csRGB, alpha=False,
            ).tobytes("jpeg", jpg_quality=88)) for index, page in enumerate(document))

    draft = SimpleNamespace(fingerprint="draft-1")
    history_canary = object()
    state.update(monthly_draft=draft, monthly_revision=7, monthly_history_canary=history_canary)

    def render(current):
        output_ui.render_current_session_pdf_preview(
            current, draft, "monthly", session_scope="session-A")
        return surfaces[-1], views[-1]

    def request_pages(surface, view):
        state[view["key"]] = {"viewport": {
            "generation": view["generation"], "visible": True,
            "pages": [0, 1], "dpi": 96,
        }}
        view["on_change"]()
        surface()
        return views[-1]

    def owner():
        scope = output_ui._final_pdf_scope("monthly", "session-A")
        return state["_workspace_reference_owners"][reference_preview._scope_key(scope)]["owner"]

    try:
        a = package(pdf=synthetic_pdf("A"))
        b = package(pdf=synthetic_pdf("B"))
        b.docx = b"synthetic paired Word B"
        output_ui.replace_current_session_pdf_package("monthly", "session-A", a)
        surface_a, initial_a = render(a)
        assert initial_a["ticket"] is None and initial_a["images"] == ()
        assert initial_a["focus_on_open"] is True
        assert any("does not certify native Word layout" in c for c in captions)
        shown_a = request_pages(surface_a, initial_a)
        ticket_a, owner_a = shown_a["ticket"], owner()
        assert ticket_a.pages == 2 and shown_a["images"] == expected_rasters(a.pdf)
        assert store.pages("foreign-owner", ticket_a, (0,), dpi=96) is None

        # Same draft fingerprint and same display filename do not identify a new final.
        output_ui.replace_current_session_pdf_package("monthly", "session-A", b)
        assert not store.available(owner_a, ticket_a)
        assert output_ui.final_pdf_artifact_identity(b) != output_ui.final_pdf_artifact_identity(a)
        surface_b, initial_b = render(b)
        assert initial_b["generation"] != initial_a["generation"]
        shown_b = request_pages(surface_b, initial_b)
        ticket_b, owner_b = shown_b["ticket"], owner()
        assert shown_b["images"] == expected_rasters(b.pdf)
        assert shown_b["images"] != shown_a["images"]
        assert store.pages(owner_a, ticket_b, (0,), dpi=96) is None

        # A previously mounted callback and fragment cannot revive A or replace B.
        before = len(views)
        request = {"generation": initial_a["generation"], "visible": True,
                   "pages": [0], "dpi": 96}
        state[initial_a["key"]] = {"viewport": request}
        initial_a["on_change"]()
        surface_a()
        assert len(views) == before
        assert store.stats()["pdf_entries"] == 1
        assert store.available(owner_b, ticket_b)

        # Expiration invalidates the old ticket; only current session B can
        # repopulate the disposable cache, from its existing exact bytes.
        clock[0] += 11
        assert store.pages(owner_b, ticket_b, (0,), dpi=96) is None
        surface_b()
        reopened = views[-1]
        assert reopened["ticket"] != ticket_b
        assert reopened["images"] == expected_rasters(b.pdf)

        # A callback delivered after package removal is stale even before a
        # new full-page render has had a chance to retire the ticket.
        state.pop("monthly_package")
        before = len(views)
        surface_b()
        assert len(views) == before

        # Removing the current package leaves no fallback to draft/history or
        # retained callbacks, and does not write a new revision.
        output_ui.render_current_session_pdf_preview(
            None, draft, "monthly", session_scope="session-A")
        assert not store.available(owner_b, reopened["ticket"])
        before = len(views)
        surface_b()
        assert len(views) == before
        assert store.stats()["pdf_entries"] == 0
        assert state["monthly_draft"] is draft
        assert state["monthly_revision"] == 7
        assert state["monthly_history_canary"] is history_canary
        assert "monthly_package" not in state
    finally:
        store.close()
