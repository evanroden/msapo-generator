"""Independent synthetic controls for exact non-brand Starting replacement."""
from dataclasses import replace
from io import BytesIO
from contextlib import contextmanager
from threading import Event, Thread

from docx import Document
from docx.shared import Inches
from PIL import Image
import pytest

from app import monthly_report_library as library
from app.monthly_report_asset_review import pending_asset_indexes
from app.monthly_report_model import ReportDraft, ReportPeriod, ReportTable, ResolvedBlock, default_sections, synthetic_profiles
from app.monthly_report_setup import merge_drafts
from app.monthly_report_start_conflicts import image_conflicts, apply_replacements, snapshot_guard
from app.monthly_report_start_replay import merge_starting_drafts
from tests.test_monthly_report_start_import import start_app, save_start, PERIOD
from tests.test_monthly_report_starting_replay_edits import repeat_saved_start


def block(draft, key="org_chart"):
    return next(b for b in draft.blocks if b.key == key)


def pair(slot="org_chart"):
    profile = synthetic_profiles()[0]
    old = ResolvedBlock(slot, "This month", asset_hashes=("old.png",), references=("human:separate",))
    new_ref = "docx:" + "a" * 64 + ":item-0004"
    new = ResolvedBlock(slot, "This month", asset_hashes=("new.png",), references=(new_ref,),
                        asset_provenance=(("new.png", (new_ref,)),))
    d = ReportDraft(profile, PERIOD, "Synthetic", default_sections(), (old,))
    return d, replace(d, blocks=(new,))


def context(**changes):
    return dict(verified=True, source_sha256="a" * 64, profile_revision=2,
                snapshot_revision=1, incarnation="one-review", **changes)


@pytest.mark.parametrize("slot", ["org_chart", "contact_matrix", "business_hours_workflow", "after_hours_workflow"])
def test_exact_conflict_replaces_only_detached_target_without_review_transfer(slot):
    old, new = pair(slot)
    current = replace(block(old, slot), client_reviewed_fingerprint=block(old, slot).fingerprint,
                      client_asset_reviews=("old-review",), asset_provenance=(("old.png", ("human:separate",)),))
    sibling = replace(current, key="independent_same_bytes")
    old = replace(old, blocks=(current, sibling))
    conflicts = image_conflicts(old, new, None, **context())
    assert len(conflicts) == 1
    with pytest.raises(ValueError, match="Two different images"):
        merge_drafts(old, new)  # Default guard stays unchanged.
    revised = apply_replacements(old, new, None, {slot: conflicts[0].binding}, **context())
    merged = merge_starting_drafts(revised, new)
    assert block(merged, slot) == block(new, slot)
    assert block(merged, "independent_same_bytes") == sibling
    assert old.blocks == (current, sibling)
    assert not block(merged, slot).client_asset_reviews
    assert pending_asset_indexes(block(merged, slot)) == (0,)


@pytest.mark.parametrize("key,value", [("source_sha256", "b" * 64), ("profile_revision", 3),
    ("snapshot_revision", 2), ("incarnation", "new-review"), ("verified", False)])
def test_stale_binding_never_applies(key, value):
    old, new = pair()
    choice = image_conflicts(old, new, None, **context())[0]
    altered = context(); altered[key] = value
    with pytest.raises(ValueError, match="changed after preview"):
        apply_replacements(old, new, None, {choice.slot: choice.binding}, **altered)


@pytest.mark.parametrize("change", ["old_caption", "new_reference", "same_bytes_other_owner", "other_work", "scope", "month"])
def test_every_relevant_content_and_scope_change_invalidates_intent(change):
    old, new = pair()
    choice = image_conflicts(old, new, None, **context())[0]
    if change == "old_caption": old = replace(old, blocks=(replace(block(old), asset_captions=("Changed",)),))
    if change == "new_reference": new = replace(new, blocks=(replace(block(new), references=("another:occurrence",)),))
    if change == "same_bytes_other_owner": old = replace(old, blocks=(replace(block(old), asset_provenance=(("old.png", ("new:owner",)),)),))
    if change == "other_work": old = replace(old, blocks=(*old.blocks, ResolvedBlock("activity_summary", "This month", text="Unsaved work")))
    if change == "scope": new = replace(new, profile=synthetic_profiles()[1])
    if change == "month": new = replace(new, period=ReportPeriod(2026, 10))
    with pytest.raises(ValueError):
        apply_replacements(old, new, None, {choice.slot: choice.binding}, **context())


@pytest.mark.parametrize("slot", ["brand_logo", "client_logo", "cover_photo", "divider_organization", "improvements"])
def test_finite_nonbrand_scope_never_offers_logo_cover_or_multi_picture_recovery(slot):
    old, new = pair(slot)
    assert image_conflicts(old, new, None, **context()) == ()


@pytest.mark.parametrize("change", ["text", "rows", "extra_picture", "omitted"])
def test_mixed_or_ambiguous_old_content_is_not_silently_replaced(change):
    old, new = pair()
    b = block(old)
    b = replace(b, **{"text": {"text": "Retain my note"}, "rows": {"rows": (("Keep",),)},
                      "extra_picture": {"asset_hashes": ("old.png", "another.png")},
                      "omitted": {"source": "Omit"}}[change])
    assert image_conflicts(replace(old, blocks=(b,)), new, None, **context()) == ()


FOUR_SLOT_LABELS = {
    "org_chart": "Organization Chart",
    "business_hours_workflow": "Business Hours Outage Procedure",
    "after_hours_workflow": "After Hours Outage Procedure",
    "contact_matrix": "Facility Contact Matrix",
}
CONTACT_TABLE_COLUMNS = ("Facility", "Role", "Name", "Phone", "Email")
CONTACT_TABLE_ROWS = (("North", "Site lead", "Synthetic Contact", "555-0100", "synthetic@example.test"),)


def four_slot_pair():
    """Both sides change all four pictures; labels travel as captions on the
    existing side and as accumulated block text on the incoming side, as a
    saved-design import builds them. The contact table is identical content
    under a different source reference on each side."""
    profile = synthetic_profiles()[0]
    table_old = ReportTable(CONTACT_TABLE_COLUMNS, CONTACT_TABLE_ROWS,
                            "docx:" + "a" * 64 + ":item-0004")
    table_new = replace(table_old, reference="docx:" + "b" * 64 + ":item-0004")
    old_blocks, new_blocks = [], []
    for slot, label in FOUR_SLOT_LABELS.items():
        old_blocks.append(ResolvedBlock(slot, "This month", asset_hashes=(f"{slot}-old.png",),
                                        asset_captions=(label,), references=("human:separate",),
                                        extra_tables=(table_old,) if slot == "contact_matrix" else ()))
        new_blocks.append(ResolvedBlock(slot, "This month",
                                        text="\n\n".join(FOUR_SLOT_LABELS.values()) if slot == "org_chart" else "",
                                        asset_hashes=(f"{slot}-new.png",),
                                        references=("docx:" + "a" * 64 + ":item-0004",),
                                        asset_provenance=((f"{slot}-new.png", ("docx:" + "a" * 64 + ":item-0004",)),),
                                        extra_tables=(table_new,) if slot == "contact_matrix" else ()))
    old = ReportDraft(profile, PERIOD, "Synthetic", default_sections(), tuple(old_blocks))
    return old, replace(old, blocks=tuple(new_blocks))


def test_combined_four_slot_labels_cannot_authorize_unshown_org_text_changes():
    old, new = four_slot_pair()
    conflicts = image_conflicts(old, new, None, **context())
    assert {c.slot for c in conflicts} == set(FOUR_SLOT_LABELS) - {"org_chart"}
    with pytest.raises(ValueError):
        apply_replacements(old, new, None, {"org_chart": "unreviewed"}, **context())
    assert block(old, "org_chart").text == ""


def test_labels_as_text_on_both_sides_still_offer_replacement():
    """Saved-design imports keep picture titles as block text on both sides."""
    old, new = four_slot_pair()
    labels = "\n\n".join(FOUR_SLOT_LABELS.values())
    old = replace(old, blocks=tuple(
        replace(b, asset_captions=(), text=labels if b.key == "org_chart" else "")
        for b in old.blocks))
    new = replace(new, blocks=tuple(replace(b, asset_captions=()) for b in new.blocks))
    conflicts = image_conflicts(old, new, None, **context())
    assert {c.slot for c in conflicts} == set(FOUR_SLOT_LABELS)


def test_changed_contact_table_and_unshown_org_text_both_block_replacement():
    old, new = four_slot_pair()
    changed_table = replace(block(new, "contact_matrix").extra_tables[0],
                            rows=(("South", "Site lead", "Other Contact", "555-0200", "other@example.test"),))
    changed = replace(block(new, "contact_matrix"), extra_tables=(changed_table,))
    new = replace(new, blocks=tuple(changed if b.key == "contact_matrix" else b for b in new.blocks))
    conflicts = image_conflicts(old, new, None, **context())
    assert {c.slot for c in conflicts} == set(FOUR_SLOT_LABELS) - {"contact_matrix", "org_chart"}


def test_one_sided_narrative_beside_picture_labels_still_blocks_replacement():
    old, new = four_slot_pair()
    extra = replace(block(new, "org_chart"),
                    text=block(new, "org_chart").text + "\n\nRetain my note")
    new = replace(new, blocks=tuple(extra if b.key == "org_chart" else b for b in new.blocks))
    conflicts = image_conflicts(old, new, None, **context())
    assert {c.slot for c in conflicts} == set(FOUR_SLOT_LABELS) - {"org_chart"}


def test_unchanged_consumed_source_does_not_reprompt_after_report_only_edit():
    old, new = pair()
    assert image_conflicts(old, new, new, **context()) == ()
    assert merge_starting_drafts(old, new, new) == old


def source_file(tmp_path, color):
    doc = Document()
    doc.add_heading(synthetic_profiles()[0].facilities[0].title, 0)
    doc.add_paragraph("September 2026")
    doc.add_heading("1 Organizational Chart", 1)
    image = BytesIO(); Image.new("RGB", (240, 160), color).save(image, "PNG")
    # These replacement tests exercise an explicitly identified team chart;
    # an unlabeled image now correctly waits for its own role review.
    doc.add_paragraph("Organization chart").add_run().add_picture(image, width=Inches(3))
    path = tmp_path / (color + ".docx"); doc.save(path)
    return path


@pytest.fixture
def collision(monkeypatch, tmp_path):
    from app import monthly_report_section_ui as ui
    first, second = source_file(tmp_path, "navy"), source_file(tmp_path, "red")
    initial = save_start(start_app(monkeypatch, tmp_path, first))
    library.save_snapshot(initial, expected_revision=0, entered_editor="Synthetic")
    state = {"raw": second.read_bytes()}
    real = ui.st.file_uploader
    def upload(label, *args, **kwargs):
        if label != "Starting report": return real(label, *args, **kwargs)
        result = BytesIO(state["raw"]); result.name = "reused-filename.docx"; result.size = len(result.getvalue())
        return result
    monkeypatch.setattr(ui.st, "file_uploader", upload)
    return initial, first, second, state, repeat_saved_start()


def button(app, label):
    return next(b for b in app.button if b.label == label)


def manifest(initial):
    return library._profile_path(initial.profile.contract, initial.profile.key) / "manifest.json"


def test_real_ui_preflight_keep_and_explicit_save_reload_replay(collision):
    initial, first, second, upload, app = collision
    before = manifest(initial).read_bytes()
    assert not app.exception and not app.error
    assert button(app, "Continue to this month’s updates").disabled
    assert len(app.image) == 2  # Actual current/incoming previews, not names alone.
    button(app, "Keep current organization chart and return to review").click().run()
    assert manifest(initial).read_bytes() == before
    assert not library.starting_contribution(initial.profile.contract, initial.profile.key, PERIOD,
        __import__("hashlib").sha256(second.read_bytes()).hexdigest())[1]
    button(app, "Use incoming organization chart").click().run()
    assert manifest(initial).read_bytes() == before
    assert not button(app, "Continue to this month’s updates").disabled
    saved = save_start(app)
    assert block(saved).asset_hashes != block(initial).asset_hashes
    assert pending_asset_indexes(block(saved)) == (0,)
    from app.monthly_report_checks import preflight
    assert any(check.code == "client_pages" and check.block_key == "org_chart" for check in preflight(saved))
    # Existing saved report/history/standing art have not been overwritten.
    assert library.load_snapshot(initial.profile.contract, initial.profile.key, PERIOD).draft == initial
    assert library.load_profile(initial.profile.contract, initial.profile.key).block("org_chart").asset_hashes == block(initial).asset_hashes
    assert first.read_bytes() == library._profile_path(initial.profile.contract, initial.profile.key).joinpath("imports", __import__("hashlib").sha256(first.read_bytes()).hexdigest()+".docx").read_bytes()
    reopened = repeat_saved_start()
    assert not any(b.label == "Use incoming organization chart" for b in reopened.button)
    replayed = save_start(reopened)
    assert block(replayed) == block(saved)


def test_save_failure_retires_intent_and_preserves_original_report(collision, monkeypatch):
    initial, _, _, _, app = collision
    before = manifest(initial).read_bytes()
    button(app, "Use incoming organization chart").click().run()
    old_key = button(app, "Use incoming organization chart").key
    atomic = library._atomic_write
    def fail(path, raw):
        if path == manifest(initial): raise OSError("Synthetic final publication failure")
        return atomic(path, raw)
    monkeypatch.setattr(library, "_atomic_write", fail)
    button(app, "Continue to this month’s updates").click().run()
    assert not app.exception and any("publication failure" in e.value for e in app.error)
    assert manifest(initial).read_bytes() == before
    monkeypatch.setattr(library, "_atomic_write", atomic)
    app.run()
    assert button(app, "Continue to this month’s updates").disabled
    assert button(app, "Use incoming organization chart").key != old_key
    button(app, "Use incoming organization chart").click().run()
    assert block(save_start(app)).asset_hashes != block(initial).asset_hashes


def test_saved_revision_change_invalidates_staged_replacement_even_when_bytes_return(collision):
    initial, _, _, _, app = collision
    button(app, "Use incoming organization chart").click().run()
    old_key = button(app, "Use incoming organization chart").key
    library.save_snapshot(replace(initial, prepared_by="Temporary editor"), expected_revision=1, entered_editor="Synthetic")
    library.save_snapshot(initial, expected_revision=2, entered_editor="Synthetic")
    app.run()
    assert button(app, "Continue to this month’s updates").disabled
    assert button(app, "Use incoming organization chart").key != old_key


def test_source_aba_requires_fresh_review(collision):
    _, first, second, upload, app = collision
    button(app, "Use incoming organization chart").click().run()
    old_key = button(app, "Use incoming organization chart").key
    upload["raw"] = first.read_bytes(); app.run()
    upload["raw"] = second.read_bytes(); app.run()
    assert not app.exception
    assert button(app, "Continue to this month’s updates").disabled
    assert button(app, "Use incoming organization chart").key != old_key


def test_snapshot_guard_holds_writer_until_publication_and_releases_after_exception(collision, monkeypatch):
    initial, _, _, _, _ = collision
    entering, finished = Event(), Event()
    failures = []
    original_lock = library._locked
    snapshot_path = library._profile_path(initial.profile.contract, initial.profile.key, snapshots=True)
    @contextmanager
    def observed(path):
        if path == snapshot_path: entering.set()
        with original_lock(path): yield
    def competing_save():
        try: library.save_snapshot(initial, expected_revision=1, entered_editor="Other editor")
        except Exception as exc: failures.append(exc)
        finally: finished.set()
    with pytest.raises(RuntimeError, match="Synthetic save failure"):
        with snapshot_guard(initial.profile, PERIOD, 1, initial.fingerprint):
            monkeypatch.setattr(library, "_locked", observed)
            thread = Thread(target=competing_save); thread.start()
            assert entering.wait(5)
            assert not finished.is_set()
            assert library.load_snapshot(initial.profile.contract, initial.profile.key, PERIOD).revision == 1
            raise RuntimeError("Synthetic save failure")
    assert finished.wait(5); thread.join(5)
    assert not failures
    assert library.load_snapshot(initial.profile.contract, initial.profile.key, PERIOD).revision == 2
    with pytest.raises(ValueError, match="Another report version"):
        with snapshot_guard(initial.profile, PERIOD, 1, initial.fingerprint): pass


def test_final_profile_cas_failure_retires_intent(collision, monkeypatch):
    initial, _, _, _, app = collision
    button(app, "Use incoming organization chart").click().run()
    real_save = library.save_report_setup
    def competing_profile(*args, **kwargs):
        current = library.load_profile(initial.profile.contract, initial.profile.key)
        library.save_profile(current.profile, expected_revision=current.revision,
                             actor="Other editor", confirmed=True)
        return real_save(*args, **kwargs)
    monkeypatch.setattr(library, "save_report_setup", competing_profile)
    button(app, "Continue to this month’s updates").click().run()
    assert not app.exception and app.error
    assert library.load_imported_draft(initial.profile.contract, initial.profile.key).blocks == initial.blocks
    monkeypatch.setattr(library, "save_report_setup", real_save)
    app.run()
    assert button(app, "Continue to this month’s updates").disabled


def test_changed_source_at_final_save_is_not_published(collision, monkeypatch):
    initial, _, _, _, app = collision
    before = manifest(initial).read_bytes()
    button(app, "Use incoming organization chart").click().run()
    real_save = library.save_report_setup
    def changed_source(profile, draft, source, *args, **kwargs):
        # Mutate only the staged synthetic copy, never the immutable old source.
        source.write_bytes(source.read_bytes() + b"Synthetic changed source")
        return real_save(profile, draft, source, *args, **kwargs)
    monkeypatch.setattr(library, "save_report_setup", changed_source)
    button(app, "Continue to this month’s updates").click().run()
    assert not app.exception and any("changed during review" in e.value for e in app.error)
    assert manifest(initial).read_bytes() == before
    assert all(not value for key, value in app.session_state.filtered_state.items()
               if key.endswith("_image_replacements"))


def test_final_snapshot_race_after_preview_fails_without_publication(collision, monkeypatch):
    from app import monthly_report_start_conflicts as recovery
    initial, _, _, _, app = collision
    before = manifest(initial).read_bytes()
    button(app, "Use incoming organization chart").click().run()
    real_guard = recovery.snapshot_guard
    @contextmanager
    def late_save(profile, period, revision, fingerprint):
        library.save_snapshot(initial, expected_revision=1, entered_editor="Other editor")
        with real_guard(profile, period, revision, fingerprint): yield
    monkeypatch.setattr(recovery, "snapshot_guard", late_save)
    button(app, "Continue to this month’s updates").click().run()
    assert not app.exception and any("Another report version" in e.value for e in app.error)
    assert manifest(initial).read_bytes() == before
    assert library.load_snapshot(initial.profile.contract, initial.profile.key, PERIOD).revision == 2


def test_snapshot_same_revision_different_content_is_not_accepted(collision):
    initial, _, _, _, _ = collision
    with pytest.raises(ValueError, match="Another report version"):
        with snapshot_guard(initial.profile, PERIOD, 1, replace(initial, prepared_by="Changed").fingerprint): pass


def test_duplicate_destination_or_unshown_extra_caption_cannot_gain_replacement():
    old, new = pair()
    ambiguous = replace(old, sections=(*old.sections, old.sections[0]))
    with pytest.raises(ValueError, match="ambiguous section"):
        image_conflicts(ambiguous, new, None, **context())
    extra_caption = replace(old, blocks=(replace(block(old), asset_captions=("Visible", "Unshown")),))
    assert image_conflicts(extra_caption, new, None, **context()) == ()


def test_continue_reuses_one_admitted_import_and_never_caches_assets_across_reruns(collision, monkeypatch):
    from app import monthly_report_start_import as importer
    from app import monthly_report_render_jobs as jobs
    _, _, _, _, app = collision
    button(app, "Use incoming organization chart").click().run()
    calls = []
    real = importer.build_starting_import
    def counted(*args, **kwargs):
        assert getattr(jobs._WORK_LOCAL, "active", False)
        calls.append(1)
        return real(*args, **kwargs)
    monkeypatch.setattr(importer, "build_starting_import", counted)
    save_start(app)
    assert calls == [1]
    from app.monthly_report_import import MappedImport
    assert not any(isinstance(value, MappedImport) for value in app.session_state.filtered_state.values())


def test_busy_admission_never_decodes_or_retains_old_action(collision, monkeypatch):
    from app import monthly_report_start_import as importer
    from app import monthly_report_render_jobs as jobs
    initial, _, _, _, app = collision
    before = manifest(initial).read_bytes()
    button(app, "Use incoming organization chart").click().run()
    old_key = button(app, "Use incoming organization chart").key
    real = importer.build_starting_import
    def forbidden(*args, **kwargs): raise AssertionError("Busy preflight must not decode")
    monkeypatch.setattr(importer, "build_starting_import", forbidden)
    monkeypatch.setattr(jobs, "memory_headroom", lambda: 0)
    app.run()
    assert not app.exception and not app.error
    assert any("waiting for capacity" in c.value for c in app.caption)
    assert button(app, "Continue to this month’s updates").disabled
    assert manifest(initial).read_bytes() == before
    monkeypatch.setattr(jobs, "memory_headroom", lambda: None)
    monkeypatch.setattr(importer, "build_starting_import", real)
    app.run()
    assert button(app, "Continue to this month’s updates").disabled
    assert button(app, "Use incoming organization chart").key != old_key


def test_explicit_page_replacement_is_never_a_pricing_waiver():
    from app.monthly_report_checks import preflight
    old, new = pair()
    priced = replace(block(new), asset_captions=("Service charge $500",))
    new = replace(new, blocks=(priced,))
    choice = image_conflicts(old, new, None, **context())[0]
    revised = apply_replacements(old, new, None, {choice.slot: choice.binding}, **context())
    delivered = merge_starting_drafts(revised, new)
    checks = preflight(delivered)
    assert any(check.code == "pricing" and check.block_key == "org_chart" and check.blocking for check in checks)
    assert any(check.code == "client_pages" and check.block_key == "org_chart" and check.blocking for check in checks)


@pytest.mark.parametrize("labeled", [True, False])
def test_native_preserved_single_page_gets_same_explicit_recovery(collision, monkeypatch, tmp_path, labeled):
    from app import monthly_report_visual_preservation as preservation
    from app import monthly_report_word_pages_ui as pages_ui
    from app.monthly_report_import import inspect_docx
    from app.monthly_report_word_pages import WordPage
    from tests.test_monthly_report_word_pages import drawing_report
    initial, _, _, upload, app = collision
    source = drawing_report(tmp_path)
    document = Document(source)
    document.paragraphs[0].text = initial.profile.facilities[0].title + " — September 2026"
    from docx.oxml.ns import qn
    for node in document.element.body.iter(qn("w:t")):
        if node.text in ("Synthetic Lead", "Synthetic Technician"):
            node.text = ""  # Image-only native drawing, with no separately mapped text.
    document.save(source)
    data = BytesIO(); Image.new("RGB", (640, 480), "green").save(data, "PNG")
    # Stub only native conversion. Actual source inspection, section proof,
    # preserved-page records, mapping, UI, commit and replay stay real.
    page = WordPage(1, data.getvalue(), 640, 480, "Organization Chart" if labeled else "", False)
    monkeypatch.setattr(preservation, "preserve_word_pages", lambda *_: (page,))
    monkeypatch.setattr(pages_ui, "preserve_word_pages", lambda *_: (page,))
    upload["raw"] = source.read_bytes(); app.run()
    if not labeled:
        # An image-only page has no automatic role. Choose its role and check
        # that exact page before exercising the same collision recovery.
        assert button(app, "Continue to this month’s updates").disabled
        button(app, "Show original chart pages").click().run()
        next(w for w in app.checkbox if w.label == "Use complete pages for this section").check().run()
        next(w for w in app.checkbox if w.label == "Include page 1").check().run()
        role = next(w for w in app.radio if w.label == "Use this page as")
        assert role.value is None
        role.set_value("org_chart").run()
        next(w for w in app.checkbox if w.label.startswith("Page 1 matches")).check().run()
        app.run()
    assert not app.exception and not app.error
    assert any(b.label == "Use incoming organization chart" for b in app.button)
    assert button(app, "Continue to this month’s updates").disabled
    plan = next(value["organization"] for key, value in app.session_state.filtered_state.items()
                if key.endswith("_section_plans") and (value.get("organization", {}).get("auto_native_diagrams")
                   or value.get("organization", {}).get("page_layout")))
    assert plan["preserved_assets"] and not plan.get("new_assets") and not plan.get("destinations")
    # The manual path also shows the source page in its role chooser.
    assert len(app.image) == (2 if labeled else 3)
    before = manifest(initial).read_bytes()
    button(app, "Use incoming organization chart").click().run()
    assert manifest(initial).read_bytes() == before
    from app import monthly_report_start_import as importer
    from app import monthly_report_render_jobs as jobs
    mapped = []
    real_import = importer.build_starting_import
    def counted(*args, **kwargs):
        assert getattr(jobs._WORK_LOCAL, "active", False)
        mapped.append(1)
        return real_import(*args, **kwargs)
    monkeypatch.setattr(importer, "build_starting_import", counted)
    saved = save_start(app)
    assert mapped == [1]
    monkeypatch.setattr(importer, "build_starting_import", real_import)
    assert block(saved).asset_hashes != block(initial).asset_hashes
    assert block(saved).references == (f"docx:{inspect_docx(source).sha256}:word-sections:2:page:1",)
    assert pending_asset_indexes(block(saved)) == ((0,) if labeled else ())
    assert library.load_snapshot(initial.profile.contract, initial.profile.key, PERIOD).draft == initial

    reopened = repeat_saved_start()
    if not labeled:
        # A new import session does not yet persist an ambiguous role choice;
        # recheck it before the existing source replay can continue.
        assert button(reopened, "Continue to this month’s updates").disabled
        button(reopened, "Show original chart pages").click().run()
        next(w for w in reopened.checkbox if w.label == "Use complete pages for this section").check().run()
        next(w for w in reopened.checkbox if w.label == "Include page 1").check().run()
        next(w for w in reopened.radio if w.label == "Use this page as").set_value("org_chart").run()
        next(w for w in reopened.checkbox if w.label.startswith("Page 1 matches")).check().run()
        reopened.run()
    replayed = save_start(reopened)
    assert block(replayed) == block(saved)


def test_equal_bytes_independent_source_requires_explicit_bound_recovery():
    current, incoming = pair()
    incoming = replace(incoming, blocks=(replace(block(incoming),
        asset_hashes=block(current).asset_hashes, asset_provenance=()),))
    conflicts = image_conflicts(current, incoming, None, **context())
    assert len(conflicts) == 1
    with pytest.raises(ValueError, match="single-image"):
        merge_starting_drafts(current, incoming)
    revised = apply_replacements(current, incoming, None,
        {conflicts[0].slot: conflicts[0].binding}, **context())
    saved = merge_starting_drafts(revised, incoming)
    assert block(saved).asset_hashes == block(current).asset_hashes
    assert block(saved).references == block(incoming).references
    assert len(block(saved).asset_hashes) == 1
    assert block(current).references == ("human:separate",)
    assert image_conflicts(saved, incoming, incoming, **context()) == ()


def test_exact_source_equal_picture_never_offers_replacement():
    current, _ = pair()
    assert image_conflicts(current, current, current, **context()) == ()


def test_real_ui_equal_picture_different_docx_keep_use_save_reopen(monkeypatch, tmp_path):
    from app import monthly_report_section_ui as ui
    from hashlib import sha256
    first = source_file(tmp_path, "navy")
    initial = save_start(start_app(monkeypatch, tmp_path, first))
    library.save_snapshot(initial, expected_revision=0, entered_editor="Synthetic")
    second = tmp_path / "independent-source.docx"
    doc = Document(first)
    doc.core_properties.subject = "A distinct synthetic source with the same chart bytes"
    doc.save(second)
    assert sha256(first.read_bytes()).hexdigest() != sha256(second.read_bytes()).hexdigest()
    real = ui.st.file_uploader
    def upload(label, *args, **kwargs):
        if label != "Starting report": return real(label, *args, **kwargs)
        data=BytesIO(second.read_bytes());data.name=second.name;data.size=len(data.getvalue());return data
    monkeypatch.setattr(ui.st, "file_uploader", upload)
    before=manifest(initial).read_bytes()
    snapshot=library.load_snapshot(initial.profile.contract,initial.profile.key,PERIOD)
    app=repeat_saved_start()
    assert not app.exception and not app.error
    assert button(app,"Continue to this month’s updates").disabled
    button(app,"Keep current organization chart and return to review").click().run()
    assert button(app,"Continue to this month’s updates").disabled
    assert manifest(initial).read_bytes()==before
    assert library.load_snapshot(initial.profile.contract,initial.profile.key,PERIOD)==snapshot
    button(app,"Use incoming organization chart").click().run()
    assert not button(app,"Continue to this month’s updates").disabled
    assert manifest(initial).read_bytes()==before
    saved=save_start(app)
    assert block(saved).asset_hashes==block(initial).asset_hashes
    assert len(block(saved).asset_hashes)==1
    assert block(saved).references!=block(initial).references
    assert pending_asset_indexes(block(saved))==(0,)
    assert library.load_snapshot(initial.profile.contract,initial.profile.key,PERIOD)==snapshot
    reopened=repeat_saved_start()
    assert not any(b.label=="Use incoming organization chart" for b in reopened.button)
    replayed=save_start(reopened)
    assert block(replayed)==block(saved)


def two_picture_source(tmp_path, name, chart_color, daytime_color):
    """Organization section with a labelled chart and a labelled daytime procedure."""
    doc = Document()
    doc.add_heading(synthetic_profiles()[0].facilities[0].title, 0)
    doc.add_paragraph("September 2026")
    doc.add_heading("1 Organizational Chart", 1)
    grid = doc.add_table(rows=2, cols=5)
    for row, values in zip(grid.rows, (("Facility", "Role", "Name", "Phone", "Email"),
                                       ("North", "Site lead", "Synthetic Contact", "555-0100", "synthetic@example.test"))):
        for cell, value in zip(row.cells, values):
            cell.text = value
    for label, color in (("Organization Chart", chart_color),
                         ("Business Hours Outage Procedure", daytime_color)):
        image = BytesIO()
        Image.new("RGB", (240, 160), color).save(image, "PNG")
        paragraph = doc.add_paragraph()
        run = paragraph.add_run(label + " ")
        run.add_picture(BytesIO(image.getvalue()), width=Inches(3))
    doc.add_heading("2 Monthly Activity Summary", 1)
    doc.add_paragraph("September 2026 synthetic manual activity.")
    path = tmp_path / name
    doc.save(path)
    return path


def test_second_import_offers_both_picture_comparisons_when_labels_share_one_block(monkeypatch, tmp_path):
    """A second import must offer the chart comparison, not just the daytime one.

    Both picture labels sit in the organization section, so on a saved design
    the importer used to accumulate both labels into the chart block's text
    while the saved chart carried its label as a caption. The strict
    picture-text gate then refused the chart comparison and the occurrence
    guard refused the save. Single-image slot titles now travel as captions
    on every design, so both comparisons are offered and the save succeeds.
    """
    from app import monthly_report_section_ui as ui
    first = two_picture_source(tmp_path, "first.docx", "navy", "green")
    initial = save_start(start_app(monkeypatch, tmp_path, first))
    library.save_snapshot(initial, expected_revision=0, entered_editor="Synthetic")
    second = two_picture_source(tmp_path, "second.docx", "navy", "red")
    real = ui.st.file_uploader

    def upload(label, *args, **kwargs):
        if label != "Starting report":
            return real(label, *args, **kwargs)
        data = BytesIO(second.read_bytes())
        data.name = second.name
        data.size = len(data.getvalue())
        return data
    monkeypatch.setattr(ui.st, "file_uploader", upload)
    app = repeat_saved_start()
    assert not app.exception and not app.error
    assert button(app, "Continue to this month’s updates").disabled
    assert {b.label for b in app.button if b.label.startswith("Use incoming")} == {
        "Use incoming organization chart", "Use incoming daytime outage procedure"}
    button(app, "Use incoming organization chart").click().run()
    button(app, "Use incoming daytime outage procedure").click().run()
    assert not button(app, "Continue to this month’s updates").disabled
    saved = save_start(app)
    chart, daytime = block(saved, "org_chart"), block(saved, "business_hours_workflow")
    assert chart.asset_hashes == block(initial, "org_chart").asset_hashes
    assert daytime.asset_hashes != block(initial, "business_hours_workflow").asset_hashes
    assert len(chart.asset_hashes) == len(daytime.asset_hashes) == 1
    assert chart.text == "" and chart.asset_captions == ("Organization Chart",)
    assert daytime.text == "" and daytime.asset_captions == ("Business Hours Outage Procedure",)
    assert pending_asset_indexes(chart) == (0,) and pending_asset_indexes(daytime) == (0,)
    reopened = repeat_saved_start()
    assert not any(b.label.startswith("Use incoming") for b in reopened.button)


@pytest.mark.parametrize("slot", ["org_chart", "contact_matrix", "business_hours_workflow", "after_hours_workflow"])
@pytest.mark.parametrize("incoming_text", ["Step3\nStep2\nStep1", "Step1\nStep2\nStep3\nStep3"])
def test_picture_replacement_refuses_reordered_or_repeated_narrative(slot, incoming_text):
    old, new = pair(slot)
    old = replace(old, blocks=(replace(block(old, slot), text="Step1\nStep2\nStep3"),))
    new = replace(new, blocks=(replace(block(new, slot), text=incoming_text),))
    assert image_conflicts(old, new, None, **context()) == ()
    assert image_conflicts(new, old, None, **context()) == ()
    with pytest.raises(ValueError, match="not offered|changed after preview|no longer"):
        apply_replacements(old, new, None, {slot: "unreviewed"}, **context())
    assert block(old, slot).text == "Step1\nStep2\nStep3"


@pytest.mark.parametrize("slot", ["org_chart", "contact_matrix", "business_hours_workflow", "after_hours_workflow"])
@pytest.mark.parametrize("text", ["Step1\r\nStep1\r\nStep2", "Caption\nStep1\nCaption"])
def test_picture_replacement_preserves_identical_full_narrative(slot, text):
    old, new = pair(slot)
    old = replace(old, blocks=(replace(block(old, slot), text=text, asset_captions=(" Old picture ",)),))
    new = replace(new, blocks=(replace(block(new, slot), text=text, asset_captions=("New picture",)),))
    choice, = image_conflicts(old, new, None, **context())
    revised = apply_replacements(old, new, None, {slot: choice.binding}, **context())
    assert block(merge_starting_drafts(revised, new), slot).text == text


@pytest.mark.parametrize("slot", ["org_chart", "contact_matrix", "business_hours_workflow", "after_hours_workflow"])
@pytest.mark.parametrize("before,after", [("Caption\nCaption", "Caption"), ("Step1\nCaption\nCaption\nStep2", "Step1\nStep2"), ("Old picture\nStep1\nStep2", "Step1\nStep2\nNew picture")])
def test_picture_replacement_refuses_ambiguous_caption_prose_changes(slot, before, after):
    old, new = pair(slot)
    old = replace(old, blocks=(replace(block(old, slot), text=before, asset_captions=("Caption",)),))
    new = replace(new, blocks=(replace(block(new, slot), text=after, asset_captions=("Caption",)),))
    assert image_conflicts(old, new, None, **context()) == ()
    assert image_conflicts(new, old, None, **context()) == ()


@pytest.mark.parametrize("slot", ["org_chart", "contact_matrix", "business_hours_workflow", "after_hours_workflow"])
@pytest.mark.parametrize("before,after", [("Caption", ""), ("", "Caption"), ("Old picture", "New picture")])
def test_picture_replacement_refuses_even_single_caption_equal_prose_changes(slot, before, after):
    old, new = pair(slot)
    old = replace(old, blocks=(replace(block(old, slot), text=before, asset_captions=("Caption", "Old picture")[:1]),))
    new = replace(new, blocks=(replace(block(new, slot), text=after, asset_captions=("Caption",)),))
    assert image_conflicts(old, new, None, **context()) == ()
    assert image_conflicts(new, old, None, **context()) == ()


@pytest.mark.parametrize("slot", ["business_hours_workflow", "after_hours_workflow"])
@pytest.mark.parametrize("before,after", [("Other slot caption", ""), ("", "Other slot caption")])
def test_other_slot_caption_cannot_mask_prose_change(slot, before, after):
    old, new = pair(slot)
    sibling = ResolvedBlock("org_chart", "This month", asset_hashes=("other.png",), asset_captions=("Other slot caption",))
    old = replace(old, blocks=(replace(block(old, slot), text=before), sibling))
    new = replace(new, blocks=(replace(block(new, slot), text=after), sibling))
    assert image_conflicts(old, new, None, **context()) == ()
    assert image_conflicts(new, old, None, **context()) == ()


def test_differing_org_chart_is_left_behind_not_a_dead_end():
    """Served 2026-12-11: a differing incoming org chart blocked Continue
    forever with guidance to replace the chart after an import that could
    never run. The saved chart now stays and the merge proceeds."""
    from app.monthly_report_start_conflicts import org_chart_left_behind
    profile = synthetic_profiles()[0]
    saved = ResolvedBlock("org_chart", "This month", org_nodes=(("Boss", ""),))
    incoming_block = ResolvedBlock("org_chart", "This month", asset_hashes=("chart.png",))
    existing = ReportDraft(profile, PERIOD, "Synthetic", default_sections(), (saved,))
    incoming = replace(existing, blocks=(incoming_block,))
    notice = org_chart_left_behind(existing, incoming, None, verified=True)
    assert "saved chart stays" in notice
    merged = merge_starting_drafts(existing, incoming)
    assert block(merged, "org_chart").org_nodes == (("Boss", ""),)
    assert not block(merged, "org_chart").asset_hashes
