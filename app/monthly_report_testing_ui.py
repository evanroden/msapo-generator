"""Hidden synthetic QA controls for the existing ordered Monthly Report editor."""
from __future__ import annotations

from datetime import datetime, timezone
from uuid import uuid4

import streamlit as st

from app import monthly_report_library as library
from app import monthly_report_qa_fixture as fixture
from app import monthly_report_testing as testing
from app.monthly_report_editor import _key, _signature


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _queue_fixture_request(mode: str) -> None:
    """An accepted click survives a fragment/editor rerun until committed or rejected."""
    if mode not in ("prefill", "replay"):
        raise ValueError("Invalid isolated fixture action.")
    if not st.session_state.get("monthly_qa_fixture_pending"):
        st.session_state["monthly_qa_fixture_pending"] = {
            "mode": mode, "id": uuid4().hex, "accepted_at": _now(),
        }


def _queue_reset_request() -> None:
    """Do not treat an always-visible Replay button as a reset acknowledgment."""
    if not st.session_state.get("monthly_qa_reset_pending"):
        st.session_state["monthly_qa_reset_pending"] = {
            "id": uuid4().hex, "accepted_at": _now(),
        }
    st.session_state.pop("_monthly_qa_reset_receipt", None)
    # Reset takes precedence over a not-yet-committed fixture action.
    st.session_state.pop("monthly_qa_fixture_pending", None)


def _select_fixture():
    st.session_state["report_contract"] = fixture.CONTRACT
    st.session_state["report_change_contract"] = False
    st.session_state["report_month_number"] = fixture.PERIOD.month
    st.session_state["report_year"] = fixture.PERIOD.year
    prefix = "report_sites_" + _key(fixture.CONTRACT)
    for facility in fixture.profile().facilities:
        st.session_state[prefix + "_" + facility.key] = True
    # New real-report visitors enter their own name. QA, unlike a real report,
    # has a verified invented author baked into its known-value fixture. Seed
    # this editor widget only on explicit fixture load; never reinstate a name
    # that the tester deliberately edits or clears on a later rerun.
    editor_prefix = "report_guided_" + _signature((
        fixture.CONTRACT, fixture.profile().key, fixture.PERIOD.key))
    st.session_state[editor_prefix + "_prepared"] = fixture.ACTOR
    # This is a non-widget attribution seed; the input owns its native default.
    st.session_state.pop(editor_prefix + "_prepared_editor", None)


def _working_report(saved):
    # Export what the editor is showing. The guided editor records its
    # current draft key each run; after the operator derives a report for a
    # different site set, that draft — not the fixture-profile draft — is
    # the working report. Silently exporting the stale fixture draft hid
    # every edit made under the derived profile.
    key = st.session_state.get("monthly_current_draft_key")
    draft = st.session_state.get(key) if isinstance(key, str) else None
    if draft is None or (draft.profile.contract, draft.period) != (fixture.CONTRACT, fixture.PERIOD):
        profile = fixture.profile()
        prefix = "report_guided_" + _signature((fixture.CONTRACT, profile.key, fixture.PERIOD.key))
        draft = st.session_state.get(prefix + "_draft", saved.draft)
    if (draft.profile.contract, draft.period) != (fixture.CONTRACT, fixture.PERIOD):
        raise ValueError("The current QA editor does not match this isolated fixture.")
    return draft


def _working_revision(working, saved):
    saved_draft = getattr(saved, "draft", None)
    if saved_draft is None or saved_draft.profile.key == working.profile.key:
        return saved.revision
    snapshot = library.load_snapshot(
        working.profile.contract, working.profile.key, working.period)
    return snapshot.revision if snapshot else 0


def _qa_asset_loader(draft, live_storage_root):
    """Resolve one accepted QA draft without a worker or reset escaping scope."""
    if testing.scope() is None or testing.generation() is None:
        raise ValueError("QA image resolution requires the current isolated test generation.")
    activate = testing.capture_namespace()
    prefix = "report_guided_" + _signature((draft.profile.contract, draft.profile.key, draft.period.key))
    assets = dict(st.session_state.get(prefix + "_assets", {}))

    def load(reference):
        # A renderer may invoke its resolver in a thread without ContextVars.
        # Restore only the captured QA identity/lease, never Streamlit context.
        with activate():
            # Validate even a memory hit against the on-disk generation marker.
            # A reset cannot reuse these bytes or silently create a new lease.
            testing.data_dir(live_storage_root)
            return (assets[reference] if reference in assets else
                    library.read_asset(draft.profile.contract, draft.profile.key, reference))

    return load


def _queue_compare_request() -> None:
    """Keep Compare through editor/preview reruns; do not mistake click styling for result."""
    if not st.session_state.get("monthly_qa_compare_pending"):
        st.session_state["monthly_qa_compare_pending"] = {
            "id": uuid4().hex, "accepted_at": _now(),
        }


def _queue_generation_request(context):
    """Bind the accepted click to the report last presented by this toolbar."""
    if not st.session_state.get("monthly_qa_generate_queued"):
        request = {**context, "id": uuid4().hex, "accepted_at": _now(), "status": "accepted"}
        st.session_state["monthly_qa_generate_queued"] = request
        st.session_state["monthly_qa_generation_receipt"] = request


def _hash_generation_part(value):
    """One-way structural QA digest: never emit source words, names or assets."""
    from dataclasses import asdict, is_dataclass
    from hashlib import sha256
    import json
    from app.monthly_report_model import ReportFollowUp, ResolvedBlock

    structured = asdict(value) if is_dataclass(value) else value
    if isinstance(value, ResolvedBlock) and not value.asset_instances:
        # Keep the recorded pre-occurrence diagnostic comparable. Real
        # occurrence metadata still changes this digest and the report guards.
        structured.pop("asset_instances")
    if isinstance(value, ResolvedBlock) and value.cover_original is None:
        # Match screenshots recorded before optional original provenance existed.
        # Populated provenance remains part of this synthetic diagnostic only.
        structured.pop("cover_original")
    if isinstance(value, ResolvedBlock) and not value.client_asset_deferrals:
        # Match diagnostics recorded before durable picture deferrals existed.
        # A recorded deferral remains part of this synthetic diagnostic.
        structured.pop("client_asset_deferrals")
    if isinstance(value, ResolvedBlock) and not value.automatic_workflow_reviews:
        # Keep older synthetic diagnostics comparable when no automatic
        # workflow decision is present; populated decisions remain bound.
        structured.pop("automatic_workflow_reviews")
    if isinstance(value, ResolvedBlock) and not value.manual_page_order:
        # The old synthetic diagnostic predates manual page-order receipts;
        # retain its digest only while no explicit ordering is recorded.
        structured.pop("manual_page_order", None)
    if isinstance(value, ResolvedBlock) and not getattr(value, "water_prose_references", ()):
        # Empty ownership metadata added by newer Water reviews did not exist
        # in the recorded synthetic result. Populated ownership stays bound.
        structured.pop("water_prose_references", None)
    if isinstance(value, ResolvedBlock) and not value.contact_layout_receipt:
        # Preserve historical synthetic diagnostics when no contact-layout
        # decision exists; an actual choice remains bound to the digest.
        structured.pop("contact_layout_receipt", None)

    def text(item):
        # Likewise for follow-ups recorded before their month stamp existed.
        if isinstance(item, ReportFollowUp):
            # The same empty-field rule as followup_record(): an absent month
            # stamp or original-item reference leaves earlier digests
            # unchanged, while a populated value remains part of the digest.
            # Rebuild the dataclass repr field by field so only the field
            # itself is omitted, never matching text inside a value.
            from dataclasses import fields
            optional = ("update_period", "source_item_ref", "carryover_candidate")
            parts = [f"{f.name}={getattr(item, f.name)!r}" for f in fields(item)
                     if f.repr and not (f.name in optional and not getattr(item, f.name))]
            return f"{type(item).__name__}({', '.join(parts)})"
        return str(item)

    raw = json.dumps(structured, sort_keys=True, separators=(",", ":"), default=text)
    return sha256(raw.encode("utf-8")).hexdigest()


def _generation_parts(draft):
    """Identify the exact immutable part changed between click and execution.

    This is confined to the synthetic-only QA route. For production/customer
    reports there is no request/field logging, and the pre-existing fail-closed
    fingerprint and journal boundaries remain authoritative.
    """
    parts = {key: _hash_generation_part(getattr(draft, key))
             for key in ("profile", "period", "prepared_by", "sections",
                         "address_line", "synthetic", "follow_ups")}
    # Knowing that 'blocks' changed was insufficient for the prior failures:
    # Activity was unchanged, while another field could have been normalized.
    from dataclasses import fields
    for block in draft.blocks:
        prefix = "block:" + block.key
        parts[prefix] = _hash_generation_part(block)
        # The real live failure changed only subcontractor_matrix while Activity
        # stayed identical. Identify the specific field and cell, without ever
        # emitting customer/vendor names or values. Only isolated synthetic QA
        # invokes this routine; per-cell work is bounded by the fixture budget.
        if block.key in {"subcontractor_matrix", "contact_matrix"}:
            for attr in fields(block):
                field_name = attr.name
                parts[prefix + "." + field_name] = _hash_generation_part(getattr(block, field_name))
            for t, table in enumerate(block.extra_tables[:16]):
                table_prefix = prefix + ".extra_tables[" + str(t) + "]"
                parts[table_prefix + ".columns"] = _hash_generation_part(table.columns)
                for row_index, row in enumerate(table.rows[:100]):
                    for col_index, cell in enumerate(row[:32]):
                        parts[f"{table_prefix}.row[{row_index}].cell[{col_index}]"] = _hash_generation_part(cell)
    parts.update({"source:" + str(index): _hash_generation_part(source)
                  for index, source in enumerate(draft.sources)})
    parts["block-count"] = _hash_generation_part(len(draft.blocks))
    parts["source-count"] = _hash_generation_part(len(draft.sources))
    return parts


def _generation_part_changes(request, working):
    previous = request.get("part_hashes", {}) if isinstance(request, dict) else {}
    current = _generation_parts(working)
    return {name: {"accepted": previous.get(name, "")[:12],
                   "current": current.get(name, "")[:12]}
            for name in sorted(set(previous) | set(current))
            if previous.get(name) != current.get(name)}


def _generation_context(saved, generation):
    working = _working_report(saved)
    return {"generation": generation, "revision": _working_revision(working, saved),
            "fingerprint": working.fingerprint,
            "part_hashes": _generation_parts(working),
            "identity": (working.profile.contract, working.profile.key, working.period.key)}


def _generation_matches(request, working, saved, generation):
    return (isinstance(request, dict) and request.get("generation") == generation
            and request.get("revision") == _working_revision(working, saved)
            and request.get("identity") == (working.profile.contract, working.profile.key, working.period.key)
            and request.get("fingerprint") == working.fingerprint)


def _finish_generation(request, status, message=""):
    st.session_state["monthly_qa_generation_receipt"] = {
        **request, "status": status, "finished_at": _now(), "message": message,
    }
    st.session_state.pop("monthly_qa_generate_queued", None)


def _record_rejection_diagnostic(exc):
    """Bounded synthetic-CI cause capture; ordinary sessions never reach this."""
    try:
        import json
        import os
        if (os.getenv("MSAPO_CI_STAGE_RECEIPTS") != "1"
                or os.getenv("EPC_MONTHLY_COVER_SERVICE_TASK") != "1"
                or os.getenv("EPC_MONTHLY_DOM_FIXTURE") != "1"
                or testing.scope() is None):
            return
        # Do not emit arbitrary exception text or subclass names.
        detail = "ValueError" if isinstance(exc, ValueError) else "OSError"
        if isinstance(exc, OSError) and type(exc.errno) is int and 0 <= exc.errno <= 4095:
            detail += f" errno={exc.errno}"
        print("MSAPO_QA_DIAG " + json.dumps(
            {"schema": 1, "kind": "generation_rejected", "detail": detail},
            separators=(",", ":")), flush=True)
    except Exception:
        pass  # A diagnostic failure must never change the gate result.


def _render_generation_receipt(generation):
    receipt = st.session_state.get("monthly_qa_generation_receipt")
    if not isinstance(receipt, dict) or receipt.get("generation") != generation:
        return
    st.caption(f"QA generation action {receipt['status']}: action {receipt['id'][:12]} · "
               f"generation {generation[:12]} · revision {receipt['revision']} · "
               f"fingerprint {receipt['fingerprint'][:12]} · received {receipt['accepted_at']}")
    if receipt["status"] == "rejected":
        st.caption("QA generation failure detail: " + receipt["message"])
        changes = receipt.get("part_changes") or {}
        if changes:
            st.caption("QA structural change since accepted click (hashes only): " +
                       ", ".join(f"{name} {item['accepted']} → {item['current']}"
                                 for name, item in changes.items()))


def _render_generation_problem(generation, draft):
    """Place the QA export's human remedy above its action, not in the trace."""
    from app.monthly_report_checks import preflight
    from app.monthly_report_guided import render_generation_block_actions
    blocking = tuple(check for check in preflight(draft)
                     if check.blocking and check.code != "empty")
    if blocking:
        render_generation_block_actions(
            draft, conflict=False, checks=blocking, warnings_ok=True)
    receipt = st.session_state.get("monthly_qa_generation_receipt")
    if (isinstance(receipt, dict) and receipt.get("generation") == generation
            and receipt.get("status") == "rejected"):
        st.error("Before generating: " + receipt["message"])
        st.caption("[Review the report and its corrections](#report-review)")


def _active_jobs() -> bool:
    for key, entry in st.session_state.items():
        if key.endswith("_ai_job") and isinstance(entry, dict):
            future = entry.get("future")
            if future is not None and not future.done():
                return True
        if key.endswith("_ordered_previews") and isinstance(entry, dict):
            running = entry.get("running")
            if running is not None and not running[2].done():
                return True
    return False


def _reset_readiness(base):
    """Observe the same guard as reset, without draining or changing jobs."""
    if not testing.current_generation_matches(base):
        return "unavailable"
    return "busy" if _active_jobs() else "ready"


def _render_reset_readiness(base):
    # Only render() inside the server-isolated QA route calls this helper.
    # Keep the existing opaque generation prefix; never expose an owner cookie
    # or full lease. A stale fragment cannot authorize a replacement namespace.
    if testing.scope() is None or testing.generation() is None:
        raise ValueError("Reset readiness requires an owned synthetic namespace.")
    captured = testing.capture_namespace()
    generation = testing.generation()[:12]

    @st.fragment
    def readiness():
        # A native probe reruns ONLY this fragment. Never schedule automatic
        # work while ordinary editor/upload/history fragments are active.
        st.button("Check reset readiness", key="monthly_qa_reset_probe")
        with captured():
            # Metadata has no text or layout footprint, including its Streamlit
            # wrapper. Never expose cookies, owner IDs, or the full lease.
            st.html(
                '<style>[data-testid="stElementContainer"]:has([data-monthly-qa-reset-readiness])'
                '{display:none!important}</style>'
                '<span hidden aria-hidden="true" data-monthly-qa-reset-readiness="'
                + _reset_readiness(base) + '" data-generation="' + generation
                + '" data-observation="' + uuid4().hex[:12] + '"></span>'
            )

    readiness()


# Outside every prefix the QA route and the Monthly entry point clear, so a
# fixture load or a reset does not close the disclosure the reader opened.
QA_DETAILS_KEY = "_qa_details_disclosure"


def _qa_entry_site_keys(fixture_profile, account, profile_key, profiles):
    """Site keys a fresh QA session starts with.

    A remembered report for this contract wins: its own sites, so a
    single-site import can be reopened under its own profile. Anything
    else (nothing remembered, or remembered for a different contract, or a
    profile that no longer exists) falls back to the fixture's own sites.
    """
    remembered = next((p for p in profiles if p.key == profile_key and p.contract == account), None)
    source = remembered or fixture_profile
    return tuple(f.key for f in source.facilities)


def _clear_report_widgets():
    # Never let a QA widget, in-memory PDF, or old viewport flow into a real
    # report when the browser switches workflow modes.
    for key in tuple(st.session_state):
        if key.startswith(("report_", "report_guided_", "monthly_qa_")) and key != "monthly_qa_bad_docs_zip":
            del st.session_state[key]


def render(browser_token: str, browser_timezone: str, field, move, live_storage_root, *,
           qa_details_expanded: bool = False):
    """QA fixture page. The hosted QA route keeps diagnostics collapsed until
    opened; the synthetic browser fixture opens them, because its journeys read
    those receipts after every rerun, including the first after a reload."""
    if testing.scope() is None:
        raise ValueError("Testing controls require a server-side isolated context.")
    st.warning("ISOLATED SYNTHETIC TESTING — not a client report. No live report, contact, capacity, logo or design records are accessible here.")
    st.caption("Choose one route below. Known-value prefill checks report editing and generation; original-source replay separately exercises file extraction and placement. Both use the existing report engine.")
    a, b, c = st.columns(3)
    a.button("Load known-value report", key="monthly_qa_prefill",
             on_click=_queue_fixture_request, args=("prefill",))
    b.button("Replay synthetic source files", key="monthly_qa_replay",
             on_click=_queue_fixture_request, args=("replay",))
    c.button("Reset this test only", key="monthly_qa_reset",
             on_click=_queue_reset_request)

    # Optional public/invented examples only. The protected authentic report
    # workflow is distinct and is not unlocked by this hidden QA route.
    with st.expander("Imperfect vendor and water-treatment sample documents"):
        st.caption("One checksummed archive of invented PDF and Word service reports, water readings, a legal page, "
                   "signature-only and blank pages, a price page, a different site, "
                   "an invalid date and an image-only scan. No client source files.")
        if st.button("Load checked-in synthetic documents", key="monthly_qa_build_bad_docs"):
            try:
                from app.monthly_report_qa_imperfect_docs import load_pack
                with st.spinner("Verifying the archived PDF/DOCX samples…"):
                    st.session_state["monthly_qa_bad_docs_zip"] = load_pack()
            except (OSError, ValueError):
                st.error("The synthetic document archive is missing or failed verification. No report data was changed.")
        package_bytes = st.session_state.get("monthly_qa_bad_docs_zip")
        if package_bytes:
            st.download_button("Download sample PDF/DOCX pack", package_bytes,
                               file_name="SYNTHETIC-Imperfect-Report-Sources.zip",
                               mime="application/zip", key="monthly_qa_bad_docs_download",
                               on_click="ignore")

    reset_request = st.session_state.get("monthly_qa_reset_pending")
    if reset_request:
        if _active_jobs():
            st.session_state.pop("monthly_qa_reset_pending", None)
            st.error("Test reset rejected: a preview or document-reading job is still running. "
                     "Finish it before trying again; the current fixture was kept.")
        else:
            prior_generation = testing.generation()
            try:
                # First release only this QA browser's cached pages; no report
                # data has been destroyed if that separate cleanup fails.
                # The old sequence removed storage before touching cache and
                # could claim the fixture was "kept" after rmtree had started.
                from app.monthly_report_preview_store import STORE
                from app.monthly_report_final_preview_store import FINAL_STORE
                STORE.reset_scope()
                FINAL_STORE.reset_scope()
                testing.reset(live_storage_root)
            except (ValueError, OSError):
                st.session_state.pop("monthly_qa_reset_pending", None)
                st.error("Isolated reset could not be confirmed. Reload this test "
                         "to inspect its current state before retrying; no live "
                         "report records were accessed.")
            else:
                _clear_report_widgets()
                # The parent entry point clears monthly_qa_* across generation
                # changes. Keep this one receipt outside that prefix, and show
                # it ONLY after the new empty namespace has really been read.
                st.session_state["_monthly_qa_reset_receipt"] = {
                    "id": reset_request["id"],
                    "accepted_at": reset_request["accepted_at"],
                    "prior_generation": prior_generation,
                }
                st.rerun()

    pending = st.session_state.get("monthly_qa_fixture_pending")
    if pending:
        chosen = pending["mode"]
        try:
            draft = fixture.prepare(chosen)
            persisted = library.load_snapshot(
                fixture.CONTRACT, fixture.profile().key, fixture.PERIOD)
            if persisted is None or persisted.draft.fingerprint != draft.fingerprint:
                raise ValueError("The requested synthetic fixture was not committed.")
            # A receipt must reflect real source routing and committed values,
            # not merely the callback or a caption from a previous generation.
            checks = fixture.compare(persisted.draft)["checks"]
            if not checks or not all(checks.values()):
                raise ValueError("The synthetic fixture was saved but its source comparison failed.")
            if bool(persisted.draft.sources) != (chosen == "replay"):
                raise ValueError("The committed fixture has the wrong source mode.")
        except (ValueError, OSError) as exc:
            st.session_state.pop("monthly_qa_fixture_pending", None)
            st.session_state["monthly_qa_fixture_error"] = str(exc)
        else:
            _clear_report_widgets()
            _select_fixture()
            st.session_state["monthly_qa_fixture_receipt"] = {
                "mode": chosen, "id": pending["id"],
                "accepted_at": pending["accepted_at"], "committed_at": _now(),
                "generation": testing.generation(),
                "revision": persisted.revision,
            }
            st.rerun()

    if message := st.session_state.pop("monthly_qa_fixture_error", None):
        st.error("Isolated fixture could not be installed; retry this action: " + message)

    saved = library.load_snapshot(fixture.CONTRACT, fixture.profile().key, fixture.PERIOD)
    current_generation = testing.generation()
    kind = ("original-source replay" if saved.draft.sources else "known-value prefill") if saved else "empty"
    working = None
    active = None
    if saved:
        # A fresh browser session has no widget state. Keep the same QA
        # fixture's contract, site set and month across refresh/reconnect;
        # otherwise the real editor silently opens this calendar month while
        # the testing header still describes the September fixture.
        # setdefault honors any deliberate selection already in this session.
        st.session_state.setdefault("report_contract", fixture.CONTRACT)
        # A period this browser already worked on wins over the fixture
        # default, so a changed month survives a reload with its own draft.
        from app.memory import remembered_report_period
        _remembered_period = remembered_report_period(browser_token)
        _remembered_month = _remembered_year = 0
        if _remembered_period:
            try:
                _remembered_year, _remembered_month = (int(part) for part in _remembered_period.split("-", 1))
            except ValueError:
                _remembered_month = _remembered_year = 0
        if _remembered_month in range(1, 13) and _remembered_year:
            st.session_state.setdefault("report_month_number", _remembered_month)
            st.session_state.setdefault("report_year", _remembered_year)
        else:
            st.session_state.setdefault("report_month_number", fixture.PERIOD.month)
            st.session_state.setdefault("report_year", fixture.PERIOD.year)
        site_prefix = "report_sites_" + _key(fixture.CONTRACT)
        # A fresh session honors the remembered report for this contract
        # instead of force-selecting both fixture sites, so a single-site
        # import can be reopened under its own profile. Nothing remembered
        # (or remembered for a different contract) falls back to the
        # fixture's own sites.
        from app.memory import remembered_report_preferences
        entry_keys = _qa_entry_site_keys(
            fixture.profile(), *remembered_report_preferences(browser_token),
            library.list_profiles(fixture.CONTRACT))
        for key in entry_keys:
            st.session_state.setdefault(site_prefix + "_" + key, True)
        st.caption("Current fixture: " + ("original-source replay" if saved.draft.sources else "known-value prefill") +
                   " · September 2026 · two invented sites · synthetic only")
        # Stage the actual generated bytes through the normal local importer,
        # inside this disposable synthetic namespace. Review is still required;
        # this action never approves pages or inserts them into exported output.
        if st.session_state.get("monthly_qa_bad_docs_zip"):
            sample_format = st.selectbox(
                "Sample files to stage",
                ("PDF", "DOCX"),
                help="Both formats are in the downloadable pack. Choose one to avoid duplicate reports.",
                key="monthly_qa_bad_docs_format",
            )
            if st.button("Stage sample files for review in this test",
                         key="monthly_qa_stage_bad_docs"):
                from io import BytesIO
                from zipfile import ZipFile
                from app import monthly_report_sources as monthly_sources
                archive_bytes = st.session_state["monthly_qa_bad_docs_zip"]
                with ZipFile(BytesIO(archive_bytes)) as archive:
                    selected = tuple(
                        (name, archive.read(name))
                        for name in archive.namelist()
                        if name.startswith("QA_")
                        and name.lower().endswith("." + sample_format.lower())
                    )
                if selected:
                    # Stage into the report currently on screen, not the
                    # fixture's September two-site identity: after a month
                    # or site change the staged files must still be listed
                    # for review in the current report. The fixture identity
                    # is only the fallback before any report has rendered.
                    current_key = st.session_state.get("monthly_current_draft_key")
                    current = st.session_state.get(current_key) if current_key else None
                    if current is not None and current.profile.contract == fixture.CONTRACT:
                        stage_profile, stage_period = current.profile, current.period
                    else:
                        stage_profile, stage_period = fixture.profile(), fixture.PERIOD
                    editor = "report_guided_" + _signature((
                        stage_profile.contract, stage_profile.key, stage_period.key))
                    cache_key = editor + "_evidence"
                    previous = st.session_state.get(cache_key, ())
                    try:
                        with st.spinner("Ingesting synthetic sources in isolated QA…"):
                            contents, notices = monthly_sources.ingest_batch(
                                stage_profile, selected, previous)
                    except (ValueError, OSError):
                        st.error("The synthetic source import did not finish. Existing test edits were not applied.")
                    else:
                        st.session_state[cache_key] = contents
                        st.session_state[cache_key + "_messages"] = notices
                        st.session_state[editor + "_batch_files_open"] = True
                        st.session_state[editor + "_batch_files_open_open_request"] = True
                        st.session_state["monthly_qa_bad_docs_stage_result"] = (
                            sample_format, len(contents))
                        st.rerun()
            if staged_result := st.session_state.get("monthly_qa_bad_docs_stage_result"):
                st.caption(f"Staged {staged_result[1]} synthetic source files "
                           f"({staged_result[0]}). Review them under Activity → "
                           "Manage source files (File to review) before including anything.")

        x, y = st.columns(2)
        x.button("Compare fixture facts", key="monthly_qa_compare",
                 on_click=_queue_compare_request)
        generation_context = _generation_context(saved, current_generation)
        # A container, not st.empty(): the browser keeps a container's earlier
        # children until this run replaces them, so the explanation above the
        # editor keeps its height while the editor re-renders. An empty
        # placeholder is cleared as each rerun starts and refilled only after
        # the editor, which moved the whole report twice per rerun: Chromium's
        # scroll anchoring then scrolled the page and closed an open dropdown.
        generation_surface = y.container()
        y.button("Generate QA Word and PDF", key="monthly_qa_generate",
                 on_click=_queue_generation_request,
                 args=(generation_context,))
        # Allocate this near the toolbar; resolve content after the editor finalizes.
        result_surface = st.container()
        st.divider()
        st.caption("Edit the loaded synthetic report below; its journals and history remain in this test namespace.")
        from app.monthly_report_guided import render_guided_workflow
        render_guided_workflow(browser_token, browser_timezone, field, move)
        working = _working_report(saved)
        # Bind the mounted toolbar to the finalized editor for this completed run.
        # Streamlit retains this callback argument object until the next click.
        generation_context.update(_generation_context(saved, current_generation))
        with result_surface:
            compare_request = st.session_state.get("monthly_qa_compare_pending")
            if compare_request:
                # The immediate widget boolean used to race preview fragment
                # reruns. Like QA Generate, record the accepted action before
                # rendering the full editor, then compare its final draft.
                try:
                    result = fixture.compare(working)
                except (ValueError, OSError) as exc:
                    st.session_state.pop("monthly_qa_compare_pending", None)
                    st.error("QA comparison failed; the fixture was retained: " + str(exc))
                else:
                    checks = result["checks"]
                    st.session_state["monthly_qa_comparison"] = {
                        "mode": result["mode"], "checks": checks,
                        "fingerprint": working.fingerprint,
                        "matched": sum(bool(v) for v in checks.values()),
                        "id": compare_request["id"], "at": _now(),
                    }
                    st.session_state.pop("monthly_qa_compare_pending", None)
            if request := st.session_state.get("monthly_qa_generate_queued"):
                # Preview callbacks may interrupt an accepted action. Keep its
                # receipt, but never silently export a different finalized draft.
                if not _generation_matches(request, working, saved, current_generation):
                    # Preserve the first failing attempt's component changes;
                    # never silently retry or accept a different draft.
                    diagnosed = {**request, "part_changes": _generation_part_changes(request, working),
                                 "current_fingerprint": working.fingerprint,
                                 "current_revision": _working_revision(working, saved),
                                 "current_generation": current_generation}
                    _finish_generation(diagnosed, "rejected", "The report changed after this generation request. "
                                       "Review the current report and choose Generate QA Word and PDF again.")
                else:
                    from app.monthly_report_docx import generate_report
                    try:
                        with st.spinner("Generating isolated Word and PDF files…"):
                            package = generate_report(
                                working, acknowledged_fingerprint=working.fingerprint,
                                asset_loader=_qa_asset_loader(working, live_storage_root))
                    except (ValueError, OSError) as exc:
                        _finish_generation(request, "rejected", str(exc))
                        _record_rejection_diagnostic(exc)
                    else:
                        st.session_state["monthly_qa_package"] = (working.fingerprint, package)
                        _finish_generation(request, "completed")
            with generation_surface:
                _render_generation_problem(current_generation, working)
            if state := st.session_state.get("monthly_qa_comparison"):
                if state.get("fingerprint") != working.fingerprint:
                    st.info("Previous comparison is outdated. Run Compare fixture facts again after editing.")
                else:
                    st.write(f"{state['mode']}: {state['matched']}/{len(state['checks'])} independent content/provenance checks.")
            retained = st.session_state.get("monthly_qa_package")
            if retained and retained[0] != working.fingerprint:
                st.info("The previous QA export is outdated. Generate again to include your latest edits.")
            if retained and retained[0] == working.fingerprint:
                package = retained[1]
                st.download_button("Download isolated QA DOCX", package.docx,
                                   file_name="SYNTHETIC-QA-only.docx", key="monthly_qa_docx",
                                   on_click="ignore")
                if package.pdf:
                    st.download_button("Download isolated QA PDF", package.pdf,
                                       file_name="SYNTHETIC-QA-only.pdf", key="monthly_qa_pdf",
                                       on_click="ignore")
                if package.pdf_error:
                    st.warning(package.pdf_error)
        # Preserve a one-way test-only recovery identity; render it only in the
        # collapsed diagnostics below, never in the ordinary editor viewport.
        from app.monthly_report_active_work import load as load_active
        try:
            active = load_active(browser_token, fixture.CONTRACT,
                                 fixture.profile().key, fixture.PERIOD)
        except (library.LibraryError, OSError):
            st.warning("The isolated QA recovery journal could not be verified.")
    else:
        st.info("Choose known-value prefill or source replay to populate this isolated test.")

    # Exactly one QA-only disclosure owns all fingerprints, action receipts,
    # revision captions and callback traces. Production never calls this route.
    # It renders after the editor, below it: filled late into a placeholder
    # above the editor, its changing height moved the page under WebKit, which
    # has no scroll anchoring, and sent sections and toolbar out of view.
    # Its key keeps it open once opened: without one, every rerun that changed
    # how many elements the editor drew above it rebuilt it closed, and the
    # hosted live check found its fixture receipt hidden (main d662220d).
    with st.expander("QA details", expanded=qa_details_expanded, key=QA_DETAILS_KEY):
        from hashlib import sha256
        _render_reset_readiness(live_storage_root)
        st.caption(f"QA fixture state: {kind} · generation {current_generation[:12]} · "
                   f"revision {saved.revision if saved else 0}")
        receipt = st.session_state.get("monthly_qa_fixture_receipt")
        if (saved and receipt and receipt["generation"] == current_generation
                and receipt["revision"] == saved.revision
                and receipt["mode"] == ("replay" if saved.draft.sources else "prefill")):
            st.caption(f"QA fixture action accepted and committed: {receipt['mode']} · "
                       f"action {receipt['id'][:12]} · revision {saved.revision} · "
                       f"received {receipt['accepted_at']} · committed {receipt['committed_at']}")
        reset_receipt = st.session_state.get("_monthly_qa_reset_receipt")
        if (not saved and reset_receipt
                and reset_receipt["prior_generation"] != current_generation):
            st.caption(f"QA reset acknowledged: empty fixture · generation {current_generation[:12]} · "
                       f"action {reset_receipt['id'][:12]} · received {reset_receipt['accepted_at']}")
        _render_generation_receipt(current_generation)
        if working is not None:
            activity_text = next((block.text for block in working.blocks
                                  if block.key == "activity_summary"), "")
            st.caption("QA working report SHA256: " + working.fingerprint)
            st.caption("QA working Activity SHA256: " +
                       sha256(activity_text.encode("utf-8")).hexdigest())
            for index, callback in enumerate(st.session_state.get("monthly_qa_activity_callbacks", ())):
                st.caption(f"QA Activity callback {index + 1}: widget {callback['widget']} · "
                           f"scope {callback['scope']} · baseline {callback['baseline']} · "
                           f"before {callback['before']} · after {callback['after']}")
            state = st.session_state.get("monthly_qa_comparison")
            if state and state.get("fingerprint") == working.fingerprint:
                if state.get("id"):
                    st.caption(f"QA comparison completed: {state['mode']} · "
                               f"{state['matched']}/{len(state['checks'])} · "
                               f"action {state['id'][:12]} · at {state['at']}")
                for name, passed in state["checks"].items():
                    st.write(("PASS — " if passed else "CHECK — ") + name)
        if active:
            st.caption("QA durable report SHA256: " + active.draft.fingerprint)
            activity = next((b.text for b in active.draft.blocks
                             if b.key == "activity_summary"), "")
            st.caption("QA durable Activity SHA256: " +
                       sha256(activity.encode("utf-8")).hexdigest())
