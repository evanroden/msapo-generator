"""Upload a report, confirm its sites, then review recognizable report sections."""

import hashlib
from contextlib import nullcontext
from dataclasses import asdict, replace
from pathlib import Path
from uuid import uuid4

import streamlit as st
from app.monthly_report_picture_uploader import picture_uploader

from app.image_open import open_image
from app import monthly_report_library as library
from app.monthly_report_content_policy import contains_price, table_has_pricing
from app.monthly_report_docx import normalize_report_image
from app.monthly_report_image_upload import image_upload_limit, read_photo_upload
from app.monthly_report_cover_images import image_byte_limit, read_picture_upload, normalize_cover_photo
from app.monthly_report_upload_limits import uploader_limit_mib, byte_limit_label, docx_size_error
from app.monthly_report_editor import _grid, _key, _signature
from app.monthly_report_import import imported_draft
from app import monthly_report_import as docx_import
from app.monthly_report_upload_guidance import starting_upload_options
from app.monthly_report_import_ui import _stage
from app.monthly_report_model import (
    Facility,
    ReportProfile,
    ReportPeriod,
    default_sections,
    ReportSource,
    known_sections,
)
from app.monthly_report_section_help import section_help
from app.monthly_report_sections import (
    default_slot,
    section_reviews,
    table_without_prices,
)
from app.monthly_report_setup import MONTHLY_CARRYOVER_BLOCKS, design_profile, item_findings


_CALM = "\x00calm:"  # marks a progress line shown quietly instead of as a notice

def _cover_action_key(prefix):
    """Retire only the cover radio when an explicit template action replaces it."""
    epoch = st.session_state.get(prefix + "_cover_action_epoch", "")
    return prefix + ("_cover_choice_" + epoch if epoch else "") + "_section_cover_action"


def _replace_cover_action(prefix, action):
    # A browser can submit the old radio alongside the next button click.
    # A new identity isolates that payload without overriding fresh choices.
    st.session_state[prefix + "_cover_action_epoch"] = uuid4().hex
    st.session_state[_cover_action_key(prefix)] = action


def plan_signature(plan):
    value = {k: v for k, v in plan.items() if k not in ("new_assets", "preserved_assets", "approved", "approval_stamp")}
    value["new_assets"] = [(slot, hashlib.sha256(image.data).hexdigest()) for slot, image in plan.get("new_assets", ())]
    value["preserved_assets"] = [(slot, hashlib.sha256(image.data).hexdigest()) for slot, image in plan.get("preserved_assets", ())]
    return _signature(value)


def _site_options(contract):
    from app.monthly_report_site_catalog import site_options
    return site_options(contract)


def _identity(contract, prepared, prefix, field, state, inspection=None):
    if state:
        # The current report header already states these sites. Repeating
        # "Hospital · Hospital" above an import adds no useful decision.
        return state.profile, prepared, [] if prepared.strip() else ["Enter Prepared by above."]
    from app.monthly_report_start_import import source_sites
    options = {f.key: f for f in _site_options(contract)}
    inferred = {f.key for f in source_sites(inspection, options.values())} if inspection else set()
    st.subheader("Report sites")
    st.caption("The sites identified on the uploaded cover are selected. Change only incorrect sites.")
    selected = []
    for site in options.values():
        label = site.title
        if st.checkbox(label, key=field(prefix + "_site_" + site.key, site.key in inferred),
                       help="Include this site in the current report."):
            selected.append(site)
    custom = st.text_input("Add a site not listed (optional)",
                           key=field(prefix + "_custom_site", ""),
                           help="Separate multiple names with semicolons.")
    try:
        facilities = tuple(selected) + tuple(Facility(_key(v.strip()), v.strip())
                                             for v in custom.split(";") if v.strip())
        if facilities:
            ReportProfile(contract, "selection", "Selected sites", facilities,
                          "individual" if len(facilities) == 1 else "multi_site")
    except ValueError:
        message = "A site was entered more than once or overlaps another site's name. Correct the selected sites."
        st.warning(message)
        return None, prepared, [message]
    actor = prepared.strip() or st.text_input("Your name", key=field(prefix + "_actor", ""),
                                              help="Used only when a name has not already been provided.")
    seed_title = facilities[0].title if len(facilities) == 1 else " / ".join(f.title for f in facilities)[:160]
    scope = "individual" if len(facilities) == 1 else "multi_site"
    with st.expander("Report name and alternate site names (optional)"):
        title = st.text_input("Report name",
                              key=field(prefix + "_title_" + _signature(seed_title), seed_title),
                              help="The month and year are added automatically.")
        if len(facilities) > 1 and st.checkbox(
                "This group is a regional report", key=field(prefix + "_regional", False)):
            scope = "regional"
        amended = []
        for facility in facilities:
            aliases = st.text_input("Other names for " + facility.title,
                                    key=field(prefix + "_aliases_" + facility.key, "; ".join(facility.aliases)))
            amended.append(replace(facility, aliases=tuple(v.strip() for v in aliases.split(";") if v.strip())))
        facilities = tuple(amended)
    missing = []
    if not facilities:
        missing.append("Choose the site or sites identified in the starting report.")
    if not title.strip():
        missing.append("Give the report a name.")
    if not actor.strip():
        missing.append("Enter your name.")
    candidate = None
    if not missing:
        try:
            candidate = ReportProfile(contract, _key(title), title.strip(), facilities, scope)
        except ValueError:
            missing.append("A site or alternate name belongs to multiple sites. Correct that overlap.")
    return candidate, actor, missing


def _use_new_cover_photo(key, digest):
    st.session_state[key] = digest


def _replacement_pictures(section, p, plan, *, profile=None):
    """Keep each replacement tied to a named report part across reruns."""
    if section.key == "cover":
        labels = {"cover_photo": "New cover photograph"}
        st.caption("Add only what you want to change. Each new picture replaces the selected picture for that purpose; other cover details stay as they are.")
    elif section.key == "organization":
        labels = {"org_chart": "New organization chart", "business_hours_workflow": "New daytime outage procedure", "after_hours_workflow": "New after-hours outage procedure", "contact_matrix": "New facility contact page"}
        st.caption("Add only the parts that changed. A new picture replaces all previous pictures for that part; the other organization pages stay in the report.")
    else:
        labels = {{"activity": "improvements", "training": "training_summary", "maintenance": "vendor_reports", "water": "water_reports"}.get(section.key, default_slot(section.key)): section_help(section.key).upload_label}
        st.caption("Choose “Leave out” on the old picture when replacing it. Complete vendor, chemical and MBCx files can be added in This month’s work after setup.")
    # Monthly parts start fresh and are filled in the monthly editors, so
    # import never offers a replacement upload into a monthly slot.
    labels = {slot: label for slot, label in labels.items() if slot not in MONTHLY_CARRYOVER_BLOCKS}
    if not labels:
        st.caption("This section's pictures are monthly work. They start fresh and can be added in This month’s work after setup.")
        return
    replacements = {slot: image for slot, image in plan.get("new_assets", ())
                    if slot not in {"client_logo", "brand_logo"}}
    use_key = p + "_new_cover_photo_use"
    pending_use = st.session_state.pop(use_key, "") if section.key == "cover" else ""
    for slot, label in labels.items():
        is_cover_photo = slot == "cover_photo"
        upload = picture_uploader(label,
                                  key=p + "_replacement_" + slot,
                                  max_upload_size=uploader_limit_mib(image_upload_limit(cover_photo=is_cover_photo)))
        if upload:
            try:
                if is_cover_photo:
                    raw = read_picture_upload(upload, cover_photo=True)
                    replacements[slot] = normalize_cover_photo(raw, Path(upload.name).suffix)
                else:
                    from app.monthly_report_image_upload import read_photo_upload_detailed
                    # Owner decision on #1243 (30 Nov): an oversized photo is
                    # compressed silently and used; the original is kept
                    # internally. No notice and no Use-original prompt.
                    outcome = read_photo_upload_detailed(upload)
                    from app.monthly_report_image_upload import bind_photo_original
                    bind_photo_original(outcome, contract=profile.contract if profile else None,
                                        key=profile.key if profile else None)
                    line_art = section.key == "organization" or slot.endswith("logo")
                    replacements[slot] = normalize_report_image(outcome.data, Path(upload.name).suffix, line_art=line_art)
            except (ValueError, OSError) as exc:
                if is_cover_photo:
                    from app.monthly_report_cover_ui import _picture_error
                    st.error(_picture_error(exc))
                else:
                    st.error("This picture could not be read. Choose another image; your previous selection is retained.")
        if slot in replacements:
            if slot == "cover_photo" and pending_use:
                if hashlib.sha256(replacements[slot].data).hexdigest() == pending_use:
                    plan["cover_photo_omitted"] = False
                else:
                    st.error("The new cover photograph changed before that choice was applied. Your No cover photograph choice remains; review the current image before using it.")
            omitted = section.key == "cover" and plan.get("cover_photo_omitted")
            st.image(replacements[slot].data, width="stretch", caption=label + (
                " — retained here; No cover photograph is selected" if omitted else " — included in this report"))
    plan["new_assets"] = list(replacements.items())
    if section.key == "cover" and plan.get("cover_photo_omitted") and "cover_photo" in replacements:
        image = replacements["cover_photo"]
        digest = hashlib.sha256(image.data).hexdigest()
        st.button("Use this new cover photograph", key=p + "_use_new_cover_" + digest[:20],
                  on_click=_use_new_cover_photo, args=(use_key, digest))


def _explicit_quote_price_risk(section, inspection):
    """Only a named uploaded vendor quote may need a price acknowledgment."""
    import re
    if inspection is None or section.key != "proposals":
        return False
    labels = " ".join(inspection.title_candidates)
    if not re.search(r"\b(?:vendor|supplier)\b.{0,60}\b(?:quote|quotation|estimate)\b"
                     r"|\b(?:quote|quotation|estimate)\b.{0,60}\b(?:vendor|supplier)\b",
                     labels, re.I):
        return False
    return any(contains_price(item.text + "\n" +
                              "\n".join(" ".join(row) for row in item.rows))
               for item in section.items)


def accepted_thermal_capacity_tables(plans):
    """Tables accepted into the thermal capacity slot for the Continue feed.

    A section left out of the report keeps its reviewed tables dormant so a
    later restore can pick them up again, and a table missing from the
    section's selection is a deliberate exclusion. Only an included section's
    explicitly selected tables may feed the reusable capacity store.
    """
    return tuple(
        (item_id, table) for plan in plans.values()
        if not plan.get("omit")
        for item_id, table in plan.get("tables", {}).items()
        if item_id in plan.get("selected", ())
        and plan.get("destinations", {}).get(item_id) == "thermal_capacity")


def _section_card(section, path, inspection, period, prefix, field, plans, first, *, cover_photo_ids=(),
                  cover_design_available=False, source_name="Uploaded Word report", source_view=None, profile=None,
                  independent_template=False, native_art_size_limited=False, content_only=False):
    p = prefix + "_section_" + section.key
    old = plans.get(section.key, {})
    if section.key == "other":
        targets = ("", *(spec.key for spec in known_sections()))
        target_key = field(p + "_target", old.get("target", ""))
        if st.session_state[target_key] not in targets:
            st.session_state[target_key] = ""
        # An older staged plan or a pending widget change cannot approve an
        # unresolved destination just because its review card is closed.
        if not old.get("omit") and (
                old.get("target") not in targets[1:]
                or st.session_state[target_key] != old.get("target")):
            old["approved"] = False
            old["approval_stamp"] = ""
            # Closed-card widget cleanup must not resurrect the old choice.
            old["target"] = st.session_state[target_key]
    # Streamlit includes an expander's label in its identity, even with a key.
    # A changing "Ready" suffix would close it and discard its active widgets.
    text_only_period_review = (bool(old.get("period_review_items"))
                               and not old.get("new_assets")
                               and not old.get("preserved_assets")
                               and not old.get("word_page_records")
                               and not old.get("native_art_review")
                               and all(item.kind == "text" for item in section.items))
    # A quick close/reopen must not let an older toggle rerun remove an
    # active text editor. Keep this lightweight review mounted client-side.
    # Media, tables and native artwork retain their deliberate lazy boundary.
    box = st.expander(section.title, expanded=first, key=p + "_open",
                      on_change="ignore" if text_only_period_review else "rerun")
    if not text_only_period_review and not box.open:
        return
    with box:
        # Reserve the same position, but do not display stale approval from
        # the previous render. The current decision may have changed below.
        status_slot = st.empty()
        guide = section_help(section.key)
        st.write(guide.guidance)
        st.caption("Next step: if this looks right, leave “" + guide.keep + "” selected and go to the next "
                   "section. Choose “" + guide.edit + "” only to change something.")
        from app.monthly_report_content_kind import section_content_description
        content_description = section_content_description(section.items, section_key=section.key)
        if content_description:
            st.caption(content_description)
        if any(item.kind == "unsupported" and item.position > 0 for item in section.items):
            st.caption("Next step: extracted labels do not make this drawing editable. Keep its "
                       "original page as a picture below, or upload a replacement picture of it. "
                       "The section is ready once one of those is chosen.")
        actions = ["Keep and review", "Edit text or change pictures", "Leave this section out"]
        labels = dict(zip(actions, (guide.keep, guide.edit, "Start this section blank")))
        if section.key == "cover":
            labels[actions[2]] = ("Use selected ENFRA template" if independent_template else
                                 "Use this report’s cover design" if cover_design_available
                                  else "Leave imported cover artwork out")
        if section.key != "other" and any(item.kind == "image" for item in section.items):
            st.caption("Picture text and cells are not directly editable. Choose “" +
                       labels[actions[1]] + "” to reach replacement uploads.")
        action_key = field(_cover_action_key(prefix) if section.key == "cover" else p + "_action",
                           old.get("action", actions[0]))
        current_action = st.session_state.get(action_key)
        # Keep the cover's native remount default consistent with its staged
        # action. Unknown values still fall back to review, never approval.
        action_index = (actions.index(current_action)
                        if section.key == "cover" and current_action in actions else 0)
        action = st.radio("What would you like to do?", actions, index=action_index,
                          format_func=labels.get, key=action_key, horizontal=True)
        plan = {"key": section.key, "action": action, "target": section.key,
                "omit": action == actions[2], "selected": [], "texts": {},
                "tables": {}, "destinations": {},
                "new_assets": [(slot, image) for slot, image in old.get("new_assets", [])
                               if slot not in {"brand_logo", "client_logo"}],
                "image_notes": dict(old.get("image_notes", {})), "automatic": old.get("automatic", False),
                "period_review_items": tuple(old.get("period_review_items", ())),
                "period_review_label": period.label,
                "source_sha256": old.get("source_sha256", ""),
                "source_site_relation": old.get("source_site_relation", ""),
                "content_role_required": list(old.get("content_role_required", ())),
                "content_role_reviews": dict(old.get("content_role_reviews", {})),
                "content_role_aggregate": dict(old.get("content_role_aggregate", {})),
                "table_role_required": list(old.get("table_role_required", ())),
                "table_role_reviews": dict(old.get("table_role_reviews", {})),
                "automatic_logo_skips": {role:list(ids) for role,ids in old.get("automatic_logo_skips", {}).items()},
                "automatic_divider_skips": {role:list(ids) for role,ids in old.get("automatic_divider_skips", {}).items()},
                "automatic_workflow_pictures": dict(old.get("automatic_workflow_pictures", {})),
                "cover_photo_omitted": old.get("cover_photo_omitted", False),
                "cover_photo_source_ids": tuple(old.get("cover_photo_source_ids", ())),
                # A separate price/text question cannot erase an already
                # preserved native source diagram when this card reopens.
                "auto_native_diagrams": old.get("auto_native_diagrams", False),
                "captured_word_sections": old.get("captured_word_sections", ()),
                "preserved_assets": list(old.get("preserved_assets", ())),
                "word_page_records": list(old.get("word_page_records", ())),
                # Monthly work is never carried over; the review card
                # itself stays reachable after approval.
                "monthly_not_carried": list(old.get("monthly_not_carried", ())),
                "review_required": bool(old.get("review_required"))}
        same_capital_source = (section.key == "capital" and inspection is not None
                               and old.get("source_sha256") == inspection.sha256)
        if same_capital_source and old.get("prior_capital_notes"):
            # Opening the card (or editing its standing table) rebuilds the
            # plan, not the source analysis. Keep this seed evidence dormant
            # while omitted; the import builder checks the active source and
            # revalidates the exact cover month and excluded item IDs.
            plan["prior_capital_notes"] = tuple(old["prior_capital_notes"])
            plan["prior_capital_source_period"] = old.get("prior_capital_source_period")
            plan["auto_notes"] = tuple(old.get("auto_notes", ()))
        # The carried covered-asset list beside Training keeps its standing
        # role when the card is opened or edited (#1780).
        standing = (set(old.get("standing_asset_list", ()))
                    if inspection is not None and old.get("source_sha256") == inspection.sha256 else set())
        if standing:
            plan["standing_asset_list"] = [i for i in old.get("standing_asset_list", ()) if i in standing]
        capital_captions = (dict(old.get("prior_capital_captions", ()))
                            if same_capital_source else {})
        if capital_captions:
            plan["prior_capital_captions"] = tuple(capital_captions.items())
        from app.monthly_report_native_art_review import native_cover_furniture_ids
        furniture_ids = native_cover_furniture_ids(inspection.items) if source_view is not None else ()
        kept_native = set()
        if old.get("native_art_review") is not None:
            from app.monthly_report_native_art_review import verify_native_art_review
            context = verify_native_art_review(path, source_view, profile, period, old["native_art_review"])
            kept_native = {item.original_id for item in context.inventory.occurrences}
            plan["native_art_review"] = context.receipt
        blocking = []
        cover_recovery = ("Choose ‘Use selected ENFRA template’ above to leave the uploaded cover out."
                          if independent_template else
                          "Choose ‘Use this report’s cover design’ above to keep its current artwork."
                          if cover_design_available else
                          "Open an existing report if you want to use its saved cover design.")
        if plan["omit"]:
            # Hiding the editors must not discard delivered corrections. These
            # values stay dormant while omitted; selection and approval are
            # rebuilt by the normal review path when the section is restored.
            plan["texts"] = dict(old.get("texts", {}))
            plan["tables"] = dict(old.get("tables", {}))
            plan["destinations"] = dict(old.get("destinations", {}))
            if "combined_text_ids" in old:
                plan["combined_text_ids"] = list(old["combined_text_ids"])
            if section.key == "cover":
                from app.monthly_report_start_import import unresolved_cover_artwork
                unread = any(i.kind == "unsupported" for i in section.items)
                if not cover_design_available and (unread or unresolved_cover_artwork(section.items, native_furniture_ids=furniture_ids)):
                    blocking.append(
                        "This starting report would also supply the new report’s page design. "
                        "Repair the unread or unassigned cover artwork in the original Word file "
                        "and upload it again, or open an existing report with a saved cover design. "
                        "Leaving its cover contribution out cannot make that source artwork safe."
                    )
                else:
                    st.caption(
                        "Uses the selected ENFRA whole-report template. Uploaded cover artwork and footer stay only in the retained original."
                        if independent_template else
                        "Keeps this report’s current cover design, logos, photograph and footer. "
                        "No cover artwork or address from this upload is added; the unchanged "
                        "original is retained."
                        if cover_design_available else
                        "The uploaded cover content stays in the saved original for reference."
                    )
            else:
                st.caption("This section stays in the report. The uploaded content remains in the saved original for reference.")
        else:
            from app.monthly_report_word_pages_ui import chart_page_review
            from app.monthly_report_source_table_roles import source_table_role, review_source_table
            monthly_visual = _monthly_unsupported_only(section)
            marked_tables = any(source_table_role(item) for item in section.items)
            if marked_tables and section.key == "organization":
                st.info("This section has marked table instructions or examples. Review those tables below; copying their complete pages would retain the source values.")
            if not marked_tables and not monthly_visual and chart_page_review(section, path, period, p, field, old, plan, blocking):
                # A deliberate complete-page selection replaces automatic
                # diagram capture; never combine two full-page copies.
                plan["auto_native_diagrams"] = False
                plan["captured_word_sections"] = ()
                if action == actions[1]:
                    _replacement_pictures(section, p, plan, profile=profile)
                elif plan["new_assets"]:
                    from app.monthly_report_sections import readable_label
                    for slot, image in plan["new_assets"]:
                        st.image(image.data, width="stretch", caption="Your updated " + readable_label(slot).lower() + " is retained")
                _approve_plan(plan, p, field, old, plans, blocking,
                              quote_price_risk=_explicit_quote_price_risk(section, inspection),
                              status_slot=status_slot)
                return
            items = list(section.items)
            if section.key == "cover":
                st.info(f"The cover will use the confirmed sites and {period.label}. Old cover dates and the old contents list are not reused.")
                # Logo/cover choices are visual; old cover prose cannot masquerade
                # as this month's activity. It remains in the retained original.
                items = [i for i in items if i.kind == "image" or i.suggested_slot == "footer_text"]
            elif section.key == "other":
                target = st.selectbox("Where should this content appear?", targets,
                                      format_func=lambda k: next((s.title for s in known_sections() if s.key == k), "Choose a report section"), key=target_key)
                plan["target"] = target
                if target not in targets[1:]:
                    blocking.append("Choose a section above, or leave this additional content out of the draft.")
                elif default_slot(target) in MONTHLY_CARRYOVER_BLOCKS:
                    st.caption("Monthly sections start fresh, so starting-report content routed here will not populate this section's monthly parts.")
            from app.monthly_report_picture_cards import review_pictures, review_title
            from app.monthly_report_picture_titles import PictureTitles, keep_titles, read_titles
            from app.monthly_report_source_content_roles import render_role_texts, source_text_role
            # A picture's or contact table's own title is shown and corrected with it.
            titles = (read_titles(inspection.items) if section.key == "organization" and inspection is not None
                      else PictureTitles({}, {}, {}))
            texts = [i for i in items if i.kind == "text" and i.id not in capital_captions and i.id not in titles.owners
                     and i.id not in standing]
            for heading in (i for i in items if i.kind == "text" and i.id in standing):
                plan["selected"].append(heading.id)
                plan["texts"][heading.id] = heading.text
                plan["destinations"][heading.id] = old.get("destinations", {}).get(heading.id, heading.suggested_slot)
            if section.key != "other" and (old.get("period_review_items") or old.get("automatic")):
                # Period review may not bring explicitly old prose back merely
                # because it shares a section with unfinished, undated work.
                # A pending period item may be unselected because its price
                # needs editing. Keep it visible; contains_price still blocks
                # approval until the user removes that price explicitly.
                # Monthly items stay visible so the operator can see what
                # starts fresh, and priced standing text stays visible for
                # editing; prose the seed left out entirely (an earlier
                # month's narrative) stays out.
                retained_ids = old.get("combined_text_ids") or (
                    *old.get("selected", ()), *old.get("period_review_items", ()),
                    *old.get("monthly_not_carried", ()), *old.get("texts", {}))
                texts = [i for i in texts if i.id in retained_ids or source_text_role(i)]
            role_texts = render_role_texts(
                texts, inspection, p, field, old, plan, blocking, editing=action == actions[1])
            if role_texts:
                texts = []
            if texts:
                prior_texts = old.get("texts", {})
                if old.get("combined_text_ids"):
                    # An existing section edit is already an aggregate. Never
                    # append the original paragraphs again on its next rerun.
                    combined = prior_texts.get(texts[0].id, "\n\n".join(i.text for i in texts))
                else:
                    # Automatic plans store one value per paragraph, not one
                    # combined section under the first paragraph's identity.
                    combined = "\n\n".join(prior_texts.get(i.id, i.text) for i in texts)
                text = combined
                if action == actions[1]:
                    text_key = field(p + "_text", combined)
                    # A native remount needs the exact delivered value in its
                    # protobuf default too, including an intentional clear.
                    # Seeding Python session state alone can render blank.
                    text = st.text_area(guide.text_label,
                                        value=st.session_state.get(text_key, combined),
                                        key=text_key, height=200)
                if action != actions[1]:
                    st.text(text[:14000])
                    if len(text) > 14000:
                        st.caption(f"Long text: choose ‘{guide.edit}’ above to review the full section.")
                # Monthly work starts fresh: it is shown for reference but
                # never carried into the new report, and its pricing never
                # blocks a report it cannot populate.
                known_blocks = {b.key for s in known_sections() for b in s.blocks}
                section_keys = {s.key for s in known_sections()}
                text_slot = "footer_text" if section.key == "cover" else (
                    texts[0].suggested_slot if texts[0].suggested_slot in known_blocks
                    else default_slot(section.key) if section.key in section_keys else "")
                monthly_text = text_slot in MONTHLY_CARRYOVER_BLOCKS
                if monthly_text:
                    st.caption("This is monthly work from the starting report. Monthly work starts fresh, so this text is not carried into the new report.")
                    plan.setdefault("monthly_not_carried", []).extend(
                        i.id for i in texts if i.id not in plan["monthly_not_carried"])
                if not monthly_text and contains_price(text):
                    blocking.append(f"This text includes pricing. Choose ‘{guide.edit}’ above and remove the pricing before including it.")
                if not monthly_text:
                    plan["selected"].append(texts[0].id)
                plan["texts"][texts[0].id] = text
                if section.key == "cover":
                    plan["destinations"][texts[0].id] = "footer_text"
                # All original paragraphs remain identifiable in the review record.
                plan["combined_text_ids"] = [i.id for i in texts]
                findings = tuple(dict.fromkeys(f for i in texts for f in item_findings(i, period) if f.startswith("Other-month")))
                if findings:
                    st.warning("Check older dates in this section. Keep valid ongoing history; update only the parts that refer to this month’s work.")
            for n, item in enumerate((i for i in items if i.kind == "table"), 1):
                table, removed = table_without_prices(item)
                if source_table_role(item):
                    table = review_source_table(item, table, n, inspection, p, field, old, plan, blocking)
                    if table is not None:
                        plan["tables"][item.id] = table
                        plan["selected"].append(item.id)
                        plan["destinations"][item.id] = old.get("destinations", {}).get(item.id, item.suggested_slot)
                    continue
                table = old.get("tables", {}).get(item.id, table)
                if table:
                    from app.monthly_report_table_review_ui import review_table_headings
                    table = review_table_headings(table, p + "_table_" + item.id, field)
                # Monthly tables (work orders, monthly updates) start
                # fresh: shown for reference, never carried into the new
                # report, and their pricing never blocks it.
                known_blocks = {b.key for s in known_sections() for b in s.blocks}
                section_keys = {s.key for s in known_sections()}
                table_slot = old.get("destinations", {}).get(item.id, item.suggested_slot)
                if table_slot not in known_blocks:
                    table_slot = default_slot(section.key) if section.key in section_keys else ""
                monthly_table = table_slot in MONTHLY_CARRYOVER_BLOCKS and item.id not in standing
                if monthly_table:
                    if item.id not in plan.setdefault("monthly_not_carried", []):
                        plan["monthly_not_carried"].append(item.id)
                if monthly_table and table:
                    if table_slot == "proposals":
                        st.caption("Same-site proposals from an earlier report are offered for a fresh decision review. Pricing columns are left in the original.")
                    else:
                        st.caption("This is monthly work from the starting report. Monthly work starts fresh, so this table is not carried into the new report.")
                if removed:
                    st.caption("Pricing columns were removed from this client-facing table. The original table is retained in the uploaded report.")
                if table:
                    from app.monthly_report_source_table_labels import table_task_label
                    st.text(table_task_label(table, item.suggested_slot or section.key,
                                             position=n - 1,
                                             total=sum(i.kind == "table" for i in items)))
                    review_title(titles.caption(item.id, table_slot), "table", p, field, old, plan, blocking,
                                 editing=action == actions[1])
                    if not table.columns:
                        if not monthly_table:
                            blocking.append("Name each table column before including these records.")
                        plan["tables"][item.id] = table
                        if not monthly_table:
                            plan["selected"].append(item.id)
                        plan["destinations"][item.id] = old.get("destinations", {}).get(item.id, item.suggested_slot)
                        continue
                    # Headings are source content, not unique cell identities.
                    # Number only colliding display labels; keep the saved schema
                    # and each physical column separate through native grid edits.
                    display_columns = table.columns
                    grid_identity = table.columns
                    if len(set(display_columns)) != len(display_columns):
                        display_columns = tuple(f"{index + 1}. {title}" for index, title in enumerate(display_columns))
                        # Retire any older grid seed that already collapsed cells.
                        grid_identity = (table.columns, display_columns)
                    rows = [dict(zip(display_columns, r)) for r in table.rows]
                    if action == actions[1]:
                        rows = _grid(p + "_table_" + item.id + "_" + _signature(grid_identity), rows, num_rows="dynamic", hide_index=True)
                        table = replace(table, rows=tuple(tuple("" if r.get(c) is None else str(r[c]) for c in display_columns) for r in rows))
                    else:
                        st.dataframe(rows[:300], hide_index=True)
                        if len(rows) > 300:
                            st.caption(f"Showing the first 300 rows. Choose ‘{guide.edit}’ above to inspect all rows.")
                    if not monthly_table and table_has_pricing(table.columns, table.rows):
                        blocking.append(f"A table cell still contains pricing. Choose ‘{guide.edit}’ above and remove it.")
                    plan["tables"][item.id] = table
                    if not monthly_table:
                        plan["selected"].append(item.id)
                    # Keep the seeded table destination (for example the scorecards
                    # thermal capacity slot) across card rebuilds, mirroring the
                    # pictures branch below; the import-review Continue feed reads it.
                    plan["destinations"][item.id] = old.get("destinations", {}).get(item.id, item.suggested_slot)
            pictures = [i for i in items if i.kind == "image" and i.id not in kept_native]
            if (old.get("automatic") and old.get("source_sha256") == inspection.sha256
                    and old.get("source_site_relation") == "same"):
                divider_roles = {"divider_" + section.key for section in known_sections()}
                # Reopening an unrelated card must not reselect native-owned source dividers.
                pictures = [item for item in pictures if not (
                    item.suggested_slot in divider_roles
                    and item.id in old.get("automatic_divider_skips", {}).get(item.suggested_slot, ())
                    and item.id not in old.get("selected", ()))]
            if section.key == "cover":
                fixed_logos = [i for i in pictures if old.get("destinations", {}).get(i.id, i.suggested_slot)
                               in {"brand_logo", "client_logo"}]
                for item in fixed_logos:
                    role = old.get("destinations", {}).get(item.id, item.suggested_slot)
                    if (old.get("automatic") and inspection is not None
                            and old.get("source_sha256") == inspection.sha256
                            and item.id in old.get("automatic_logo_skips", {}).get(role, ())
                            and item.id not in old.get("selected", ())):
                        # An unrelated review card cannot silently select a
                        # source logo already replaced by preferred artwork.
                        continue
                    plan["selected"].append(item.id)
                    plan["destinations"][item.id] = old.get("destinations", {}).get(item.id, item.suggested_slot)
                pictures = [i for i in pictures if i not in fixed_logos]
                if cover_photo_ids:
                    # The dedicated gallery already owns this same source's
                    # photo choice. A second gallery here used an independent
                    # native key and could reverse No cover photograph or a
                    # new selection while reviewing unrelated cover artwork.
                    chosen = old.get("cover_picture_id", "")
                    if (chosen in cover_photo_ids and chosen in old.get("selected", ())
                            and old.get("destinations", {}).get(chosen) == "cover_photo"):
                        plan["selected"].append(chosen)
                        plan["destinations"][chosen] = "cover_photo"
                    plan["cover_picture_id"] = chosen if chosen in cover_photo_ids else ""
                    plan["picture_choices"] = [chosen] if chosen in plan["selected"] else []
                    plan["picture_roles"] = {identity: "cover_photo" if identity in plan["picture_choices"] else ""
                                             for identity in cover_photo_ids}
            if not (section.key == "cover" and cover_photo_ids):
                review_pictures(pictures, section.key,
                                path, p, prefix, field, old, plan, blocking, allow_branding=False,
                                titles=titles, editing=action == actions[1])
                keep_titles(plan, titles, old.get("texts"))
            if section.key == "cover":
                from app.monthly_report_start_import import unresolved_cover_artwork
                from app.monthly_report_import import read_import_image
                unknown = tuple(item for item in unresolved_cover_artwork(section.items, native_furniture_ids=furniture_ids) if item.id not in kept_native)
                if unknown:
                    st.markdown("**Other imported cover artwork**")
                    for number, item in enumerate(unknown[:4], 1):
                        st.caption(f"Cover artwork {number} · {source_name}")
                        try:
                            preview = read_import_image(path, item, preview=True, source_view=source_view)
                            st.image(preview.data, width=min(preview.width, 650))
                        except (ValueError, OSError):
                            st.warning(f"Cover artwork {number} could not be displayed; it remains in the original Word file.")
                    if len(unknown) > 4:
                        st.caption(f"{len(unknown) - 4} more unassigned cover images remain in this original.")
                    if content_only:
                        # The saved design supplies the cover page; its logos come from the
                        # logo library. Only the identified cover photograph is copied.
                        plan["cover_art_left_behind"] = True
                        st.caption("Other cover artwork in this upload is left behind; it stays in the original. "
                                   "The cover design and logos come from this report.")
                    else:
                        blocking.append(
                            "Cover artwork 1" + (f" and {len(unknown) - 1} more images have" if len(unknown) > 1 else " has") +
                            " no confirmed photograph or logo role. Repair it in the original Word "
                            "file and upload it again. " + cover_recovery +
                            " These images will not be silently dropped or assigned a guessed role."
                        )
            if action == actions[1] and section.key != "other":
                _replacement_pictures(section, p, plan, profile=profile)
            elif plan["new_assets"]:
                from app.monthly_report_sections import readable_label
                for slot, image in plan["new_assets"]:
                    caption = "Your updated " + readable_label(slot).lower() + " is retained"
                    if section.key == "cover" and plan.get("cover_photo_omitted") and slot == "cover_photo":
                        caption += "; No cover photograph is selected, so it is not included"
                    st.image(image.data, width="stretch", caption=caption)
            if any(i.kind == "unsupported" for i in section.items):
                # Display drawing evidence only inside private unsupported source review.
                from app.monthly_report_shape_labels import source_review_lines
                for item in section.items:
                    if item.kind != "unsupported" or not item.drawing_labels:
                        continue
                    st.caption(f"Word drawing source labels · {item.id}")
                    st.caption(
                        "Exact text from this original Word object; region is approximate "
                        "(Word section is not a physical page). A rasterized preview "
                        "does not establish native editability. The original is retained."
                    )
                    for line in source_review_lines(item):
                        st.text(line)
                # Do not silently exclude a difficult SmartArt/VML/OLE frame
                # after removing the old generic "continue without" radio.
                # It must be rendered into the original section or have an
                # explicit clear replacement before this section is accepted.
                preserved = section.key != "cover" and bool(plan.get("page_layout") and plan.get("preserved_assets")
                                 or plan.get("auto_native_diagrams") and plan.get("preserved_assets")
                                 or plan.get("new_assets"))
                plan["unsupported_reviewed"] = preserved
                if not preserved:
                    if section.key == "cover" and content_only:
                        plan["cover_art_left_behind"] = True
                        plan["unsupported_reviewed"] = True
                        st.caption("Old cover wording and contents drawings are left behind; they stay in the original. "
                                   "The cover design comes from this report.")
                    elif section.key == "cover":
                        unread = tuple(i for i in section.items if i.kind == "unsupported")
                        if native_art_size_limited:
                            blocking.append(
                                "This file is too large for automatic artwork reading, so its cover "
                                "can't be checked. Choose a template, keep an existing cover, or "
                                "upload a smaller copy. " + cover_recovery
                            )
                        else:
                            for item in unread[:4]:
                                st.caption(f"{item.id} · {item.note}")
                            if len(unread) > 4:
                                st.caption(f"{len(unread) - 4} additional cover objects need review.")
                            blocking.append(
                                f"{len(unread)} specific cover object(s) could not be preserved. "
                                "A new cover photograph changes only the photograph; it cannot replace "
                                "these unread drawings. Repair that artwork in the original Word file "
                                "by exporting or replacing each identified object as PNG/JPEG, "
                                "then select the corrected DOCX in Starting report and analyze again. "
                                "When available, an existing saved cover or independent ENFRA "
                                "template is a separate fallback. " + cover_recovery
                            )
                    else:
                        if _monthly_unsupported_only(section):
                            # Monthly artwork starts fresh like every other
                            # monthly part; it is never carried over and
                            # never blocks the new report.
                            plan["unsupported_reviewed"] = True
                            for item in section.items:
                                if item.kind == "unsupported" and item.id not in plan.setdefault("monthly_not_carried", []):
                                    plan["monthly_not_carried"].append(item.id)
                            st.caption("This diagram is monthly work from the starting report. "
                                       "Monthly work starts fresh, so it is not carried into the new report.")
                        else:
                            blocking.append(
                                "A Word diagram in " + section.title + " could not be preserved. "
                                "Use its original-page preview or the clear replacement upload; "
                                "it will not be silently left out."
                            )
                else:
                    st.caption("Source drawings are retained in this section, "
                               "either as safe original-page images or named replacements.")
        if capital_captions and not plan["omit"]:
            for caption in section.items:
                owner = capital_captions.get(caption.id)
                if owner not in plan["selected"]:
                    continue
                # Standalone label is a native Capital occurrence, not prose
                # amalgamated into the standing geometry or an unrelated page.
                plan["selected"].append(caption.id)
                plan["texts"][caption.id] = caption.text
                plan["destinations"][caption.id] = "capital_renewal"
        if plan.get("standing_asset_list") and inspection is not None:
            # Each carried table follows its own title: keep source order (#1780).
            order = {item.id: index for index, item in enumerate(inspection.items)}
            plan["selected"] = sorted(plan["selected"], key=lambda identity: order.get(identity, len(order)))
        _approve_plan(plan, p, field, old, plans, blocking,
                      quote_price_risk=_explicit_quote_price_risk(section, inspection),
                      status_slot=status_slot)


def _approve_plan(plan, p, field, old, plans, blocking, *, quote_price_risk=False, status_slot=None):
    for message in blocking:
        st.error(message)
    stamp = plan_signature(plan)
    # The ordinary starting-report importer already strips known prices,
    # excludes unsafe text/pages and rejects a remaining price in its final
    # package gate. A blanket "this section is ready" checkbox adds no
    # protection. Reserve a specific acknowledgment for an explicitly named
    # vendor quotation whose content signals financial amounts; that checkbox
    # NEVER overrides an actual blocking content-safety error.
    reviewed = True
    # The quotation acknowledgment is owed only when quote content will
    # actually populate; proposals left out carry no pricing risk.
    if quote_price_risk and (plan.get("selected") or plan.get("new_assets")):
        reviewed = st.checkbox(
            "I reviewed this vendor quotation and excluded all pricing",
            key=field(p + "_price_quote_review_" + stamp,
                      old.get("approval_stamp") == stamp))
    # The reporting-month confirmation is owed only for work that will
    # actually populate; monthly items left out need no confirmation.
    selected = set(plan.get("selected", ()))
    combined = tuple(plan.get("combined_text_ids", ()))
    # A single selected anchor can contain several original paragraphs. A
    # month-review requirement on any included paragraph still applies.
    if combined and combined[0] in selected:
        selected.update(combined)
    # The carried covered-asset list is standing content, not this month's work.
    standing = set(plan.get("standing_asset_list", ()))
    period_selected = [i for i in plan.get("period_review_items", ()) if i in selected and i not in standing]
    if period_selected and not plan.get("omit"):
        period_reviewed = st.checkbox(
            "This work belongs in " + plan.get("period_review_label", "this month"),
            key=field(p + "_undated_period_review_" + stamp,
                      old.get("approval_stamp") == stamp))
        reviewed = reviewed and period_reviewed
    plan["approved"] = bool(reviewed and not blocking)
    plan["approval_stamp"] = stamp if plan["approved"] else ""
    if plan.get("monthly_not_carried"):
        # A card holding monthly work that starts fresh stays reachable
        # after approval so its choices can still be revisited.
        plan["review_required"] = True
    plans[plan["key"]] = plan
    if status_slot is not None:
        # This is the same current decision used by Continue, not last run's
        # approved flag. Keep the expander title and all native controls stable.
        status_slot.caption("Ready" if plan["approved"] else "Review")
    if blocking:
        st.caption("Resolve the message above before including this content.")


def render_cover_left_behind_notice():
    """Show a left-behind cover photo once, after the post-Continue rerun.

    The import's Continue handler ends in st.rerun(), which discards a
    transient st.info. The keep-saved default leaves the incoming cover photo
    in its original; the operator must see that the saved cover won.
    """
    notice = st.session_state.pop("report_cover_left_behind_notice", None)
    if notice:
        st.info(notice)


def render_pending_cover_selection(draft, assets, contract, period, state):
    """Preview the selected imported cover photograph before committing it.

    Images are read from this session's original staging file and carried
    only in the transient preview payload. Neither current report history nor
    approved standing artwork changes until Continue is explicitly saved.
    """
    from app.monthly_report_import import read_import_image
    from app.monthly_report_model import ResolvedBlock
    prefix = "report_setup_" + _signature((contract, state.profile.key if state else draft.profile.key,
                                          period.key))
    staged = st.session_state.get(prefix + "_stage")
    if not staged:
        return draft, assets
    _, path, inspection = staged
    active = st.session_state.get(prefix + "_active_section_review")
    # Only this render's exact source/view/membership scope may contribute a
    # pending photo. Never guess a legacy key or reuse a superseded review.
    if not active or active[0] != inspection.sha256:
        return draft, assets
    plans = st.session_state.get(active[1] + "_section_plans", {})
    plan = plans.get("cover", {})
    if plan.get("omit"):
        if plan.get("automatic_identical_cover_reuse") and plan.get("automatic_brand_identity_refs"):
            from app.monthly_report_branding import refresh_proven_prior_default_brand
            current = next((block for block in draft.blocks if block.key == "brand_logo"), None)
            preview_assets = dict(assets)
            refreshed = refresh_proven_prior_default_brand(current, plan["automatic_brand_identity_refs"], preview_assets)
            if refreshed is not None and refreshed != current:
                blocks = tuple(refreshed if block.key == "brand_logo" else block for block in draft.blocks)
                st.caption("Cover preview uses the approved shared logo. It is not saved until you continue.")
                return replace(draft, blocks=blocks), preview_assets
        return draft, assets
    if plan.get("cover_photo_omitted"):
        current = next((block for block in draft.blocks if block.key == "cover_photo"), None)
        if current and current.source != "Omit" and current.asset_hashes:
            st.caption("The imported cover photo is left out. Your current report photo is unchanged; remove it in this report first if you want no cover photograph.")
            return draft, assets
        omitted = replace(current, source="Omit") if current else ResolvedBlock("cover_photo", "Omit")
        return replace(draft, blocks=tuple(block for block in draft.blocks if block.key != "cover_photo") + (omitted,)), assets
    identity = next((item_id for item_id, slot in plan.get("destinations", {}).items()
                     if slot == "cover_photo" and item_id in plan.get("selected", ())), "")
    if not identity:
        return draft, assets
    item = next((candidate for candidate in inspection.items if candidate.id == identity
                 and candidate.kind == "image" and candidate.section in ("", "cover")), None)
    if item is None:
        return draft, assets
    try:
        photo = read_import_image(path, item, line_art=False)
        reference = library.asset_reference(photo.data, photo.extension)
    except (ValueError, OSError):
        st.caption("The selected cover photo is unavailable; the original report remains unchanged.")
        return draft, assets
    updated = dict(assets)
    updated[reference] = photo.data
    blocks = tuple(block for block in draft.blocks if block.key != "cover_photo") + (
        ResolvedBlock("cover_photo", "Replace once", asset_hashes=(reference,)),
    )
    st.caption("Cover preview includes the selected photo. It is not saved until you continue.")
    return replace(draft, blocks=blocks), updated


def _monthly_unsupported_only(section):
    """True when every unread drawing in the section is monthly artwork
    that starts fresh. Monthly artwork never blocks; artwork resolving to
    a standing slot (a divider, the org chart) keeps its preservation
    gate and recovery paths."""
    from app.monthly_report_sections import monthly_unsupported_item
    return all(monthly_unsupported_item(item, section.key)
               for item in section.items if item.kind == "unsupported")


def _starting_review_sections(sections, plans, diagram_failures):
    """Keep review cards reachable unless a dedicated recovery is shown.

    Cover/proposal drawings deliberately skip automatic preservation. Filtering
    every drawing question hid their only review controls. A card can also stay
    blocked after rebuilding its plan without the original seed questions.
    A section that needed review (or holds monthly work that starts fresh)
    keeps its card after approval: approving a section must not delete the
    only surface where its populate choices can be changed.
    """
    pending = []
    for section in sections:
        plan = plans.get(section.key, {})
        questions = plan.get("questions", ())
        if (plan.get("approved") and not questions
                and not plan.get("review_required")
                and not (section.key == "cover" and plan.get("omit")
                         and not plan.get("automatic_identical_cover_reuse"))
                and not (section.key == "other" and plan.get("source_site_relation") in ("same", "subset"))
                and not plan.get("period_review_items")):
            continue
        if (section.key != "organization" and section.key in diagram_failures and questions
                and all(q.startswith("A Word diagram or image") for q in questions)):
            continue
        pending.append(section)
    return tuple(pending)


def _native_art_preservation_review(path, source_view, profile, period, actor, prefix, field, *, saved=None, inventory=None):
    """One source-art preservation review, never a logo or Word-branch choice."""
    from app.monthly_report_native_art_review import (
        _native_art_inventory, make_native_art_review, _verify_native_art_review,
    )
    from app.monthly_report_import import _read_import_image
    from app.monthly_report_operational_source import _operation_from_verified_view
    if inventory is None:
        inventory = _native_art_inventory(path, source_view, profile, period)
    if not inventory.occurrences:
        return None
    if saved is not None:
        return _verify_native_art_review(path, source_view, profile, period, saved).receipt
    groups = {}
    for occurrence in inventory.occurrences:
        if any(values for representation in occurrence.rendition_representations
               for tag, values in representation.crop_orientation
               if tag not in ("{http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing}extent",
                              "{http://schemas.openxmlformats.org/drawingml/2006/main}ext")):
            st.error("This source artwork uses crop or orientation settings that require a rendered-location review. "
                     "The current preservation inspector cannot approve it from a full-image thumbnail.")
            return None
        groups.setdefault(occurrence.preview_group_key, []).append(occurrence)
    kept, reviewed = set(), set()
    shown_keys = []
    with st.expander("Preserve native page artwork", expanded=True):
        st.caption("Keep this artwork in its original position. Check that each picture belongs in this report, "
                   "with no visible pricing or inappropriate private information; the original file stays unchanged.")
        with _operation_from_verified_view(path, source_view) as operation:
            items = {item.id: item for item in operation.view.original_inspection.items}
            for number, (group, occurrences) in enumerate(groups.items(), 1):
                key = prefix + "_native_art_" + inventory.sha256[:20] + "_" + group[:16]
                st.markdown(f"**Native page artwork {number}**")
                locations = tuple(dict.fromkeys(
                    "Cover" if item.original_part == "word/document.xml" else
                    "Page header" if "/header" in item.original_part else "Page footer"
                    for item in occurrences))
                st.caption(" / ".join(locations) + f" · {len(occurrences)} location(s)")
                with st.popover("Source details"):
                    st.caption("Exact source targets: " + "; ".join(
                        f"{item.original_part} · {item.original_id}" for item in occurrences))
                    st.caption("Preservation does not assign logo ownership or certify hidden file contents.")
                try:
                    from io import BytesIO
                    from zipfile import ZipFile
                    from PIL import Image
                    from app.monthly_report_operational_source import lookup_original
                    _, rendered = lookup_original(operation.view, occurrences[0].original_id)
                    with ZipFile(operation.rendition_path) as package:
                        with open_image(BytesIO(package.read(rendered.image_part)), formats=("PNG",)) as source_image:
                            if (source_image.format != "PNG" or source_image.mode not in ("RGB", "RGBA")
                                    or source_image.info or source_image.getexif()):
                                raise ValueError("Rendered-location review is required for encoded display metadata.")
                    picture = _read_import_image(path, items[occurrences[0].original_id], preview=True,
                                                 source_view=operation.view, _operation=operation,
                                                 preserve_transparency=True)
                    st.image(picture.data, width=min(picture.width, 650))
                except (ValueError, OSError):
                    st.error("This verified artwork could not be displayed; preservation remains blocked.")
                    continue
                # One explicit action covers preservation AND the same visible
                # suitability review (stated once above, not under every
                # picture). Old separate/partial choices cannot seed it.
                review_key = field(key + "_preserve_review_v1", False)
                shown_keys.append(review_key)
                if st.checkbox("I reviewed this artwork and want to keep it unchanged", key=review_key):
                    kept.update(item.original_id for item in occurrences)
                    reviewed.update(item.original_id for item in occurrences)
        # Every group is shown above. One button may tick them all, but only
        # when each group actually displayed, so nothing is kept unseen.
        if len(groups) > 1 and len(shown_keys) == len(groups) and not all(
                st.session_state.get(review_key) for review_key in shown_keys):
            def keep_all(keys=tuple(shown_keys)):
                for review_key in keys:
                    st.session_state[review_key] = True
            st.button(f"I reviewed all {len(groups)} above. Keep them all unchanged",
                      key=prefix + "_native_art_keep_all_" + inventory.sha256[:20],
                      on_click=keep_all)
        ids = tuple(item.original_id for item in inventory.occurrences)
        if kept != set(ids) or reviewed != set(ids) or not actor.strip():
            st.info("Inspect and preserve every listed artwork group before this source design can be used.")
            return None
        return make_native_art_review(inventory, actor=actor, keep_native_ids=ids,
                                      visually_reviewed_ids=ids, suitable_ids=ids)


def _source_view_admission(function):
    """Finite automatic source preparation shares the existing monthly slot."""
    from functools import wraps
    from inspect import signature
    parameters = signature(function)
    @wraps(function)
    def admitted(*args, **kwargs):
        values = parameters.bind_partial(*args, **kwargs).arguments
        state, identity = values.get('state'), values.get('identity')
        prefix = ("report_setup_" + _signature((values['contract'], state.profile.key if state else identity.key if identity else "new", values['period'].key))
                  if 'contract' in values and 'period' in values else None)
        if prefix:
            st.session_state.pop(prefix + '_active_section_review', None)
        staged = values.get('entry_stage') or (st.session_state.get(prefix + '_stage') if prefix else None)
        from app.monthly_report_source_view_runtime import import_candidate
        needs_view = staged is not None and import_candidate(staged[2])
        from app import monthly_report_render_jobs as jobs
        try:
            if kwargs.get("source_view") is None and not needs_view:
                return function(*args, **kwargs)
            with jobs.work_slot(preview=True):
                return function(*args, **kwargs)
        except jobs.RenderBusy:
            from app.monthly_report_busy_ui import show_busy_retry
            show_busy_retry()
            return True
    return admitted


@_source_view_admission
def render_section_setup(contract, period, prepared, field, *, state=None, identity=None,
                         working_draft=None, working_assets=(), working_revision=None, source_view=None,
                         entry_upload=None, entry_stage=None, entry_active=False):
    prefix = "report_setup_" + _signature((contract, state.profile.key if state else identity.key if identity else "new", period.key))
    # An existing report is already editable. Keep its replacement uploader
    # optional, but always render the uploader in the same widget container
    # across staged/review reruns so Streamlit cannot discard its bytes.
    optional_import = working_draft is not None
    original_token_key = prefix + "_original_review_token"
    cleanup_notice_key = prefix + "_cleanup_notice_digest"
    upload_epoch_key = prefix + "_upload_epoch"
    upload_epoch = st.session_state.get(upload_epoch_key, 0)
    upload_key = prefix + "_upload" + (f"_v{upload_epoch}" if upload_epoch else "")

    uploader_changed_key = prefix + "_uploader_user_changed"

    def _mark_uploader_changed():
        # Streamlit fires this only for a user's choose/clear action. A
        # rerun that merely fails to mount the uploader (so its bytes are
        # discarded) does not, and must not cancel a pending review.
        st.session_state[uploader_changed_key] = True

    def _remove_loaded_file():
        # Streamlit file uploaders cannot be assigned an empty widget value.
        # Rotate only the unsaved picker identity; never touch saved reports.
        prior = st.session_state.pop(prefix + "_stage", None)
        from app.monthly_report_entry_upload import ENTRY_STAGE, remove_entry_upload
        if prior is not None and st.session_state.get(ENTRY_STAGE) is prior:
            # A file from the first-use upload: retire that picker and every
            # review sharing its stage before its bytes go, or the next run
            # would reinstall a review of a deleted original.
            try:
                remove_entry_upload()
            except OSError:
                st.session_state[prefix + "_removed_cleanup_warning"] = True
            prior = None
        st.session_state[upload_epoch_key] = st.session_state.get(upload_epoch_key, 0) + 1
        for suffix in ("_uploaded_filename", "_failed_digest", "_failed_notice",
                       "_committed_upload_digest", "_image_replacements"):
            st.session_state.pop(prefix + suffix, None)
        if prior and prior[0] is not None:
            try:
                prior[0].cleanup()
            except OSError:
                st.session_state[prefix + "_removed_cleanup_warning"] = True

    def _open_saved_original():
        if not state:
            return
        original = library.imported_original(contract, state.profile.key)
        if original and st.button("Open the saved original for section review",
                                  key=prefix + "_original", disabled=not prepared.strip()):
            from app.monthly_report_import import inspect_docx_recovering
            try:
                inspection = inspect_docx_recovering(original)
            except (ValueError, OSError) as exc:
                from app.monthly_report_starting_errors import starting_docx_failure_notice
                st.warning(starting_docx_failure_notice(exc))
                return
            from app.monthly_report_entry_upload import ENTRY_STAGE, remove_entry_upload
            if (st.session_state.get(ENTRY_STAGE) is not None
                    or entry_active and entry_upload is not None
                    and st.session_state.get("report_entry_failed_digest") is not None):
                # Opening the saved original deliberately replaces the pending
                # first-use file. Retire its picker and shared stage before the
                # next run can reinstall that temporary review over this one.
                try:
                    remove_entry_upload()
                except OSError:
                    st.session_state[prefix + "_removed_cleanup_warning"] = True
            st.session_state[prefix + "_stage"] = (None, original, inspection)
            st.session_state[original_token_key] = uuid4().hex
            st.session_state[prefix + "_image_conflict_incarnation"] = uuid4().hex
            st.session_state.pop(prefix + "_image_replacements", None)
            st.rerun()

    # A keyed slot keeps the setup below at fixed positions when the entry
    # upload stops applying between runs (see render_guided_workflow).
    # A site that already has saved work keeps its secondary import, unless a
    # file is waiting in the first-use upload above the site choices.
    entry_active = entry_active and (entry_upload is not None or entry_stage is not None
                                     or not state)
    with st.container(key=prefix + "_starting_upload_slot"):
        if entry_active:
            # The first-use drop zone is mounted above contract/site selection.
            # Consume its *same* validated bytes; never show a duplicate picker.
            if entry_stage is not None:
                st.session_state[prefix + "_stage"] = entry_stage
                # The loaded-file card names the pending source; the entry
                # picker recorded it when the file was staged or recovered.
                entry_filename = (getattr(entry_upload, "name", None)
                                  or st.session_state.get("report_entry_filename"))
                if entry_filename:
                    st.session_state[prefix + "_uploaded_filename"] = entry_filename
            upload = entry_upload
            loaded_card_slot = st.empty()
            if state:
                with st.sidebar.expander("Saved starting report"):
                    st.caption("Replace the pending file review with the unchanged saved original. "
                               "The pending file will be cleared; current work and saved reports stay unchanged.")
                    _open_saved_original()
        else:
            # The picker stays in the same native parent across every rerun. Before
            # selection it is open and needs no extra click; after inspection the
            # loaded file, preview and actions occupy this one bordered card.
            with st.container(border=True):
                if not optional_import:
                    st.subheader("Start with a report")
                loaded_card_slot = st.empty()
                with st.expander("Use a different starting report" if optional_import else
                                 "Choose or replace a Word report",
                                 expanded=(bool(st.session_state.get(prefix + "_failed_digest"))
                                           if optional_import else
                                           not bool(st.session_state.get(prefix + "_stage")))):
                    st.caption("Upload an earlier or unfinished Word report. Its original is unchanged.")
                    upload = st.file_uploader("Starting report", type=["docx"],
                                              key=upload_key, on_change=_mark_uploader_changed,
                                              **starting_upload_options())
                    if optional_import:
                        _open_saved_original()
    if (entry_active and upload is not None
            and st.session_state.get("report_entry_failed_digest") ==
            hashlib.sha256(upload.getvalue()).hexdigest()):
        # The first uploader has already reported its vetted parser failure.
        # Do not read the same bad source again or allow an old staged review
        # to masquerade as the file currently selected.
        return True
    # File selection is the Analyze action. The exact content hash, never
    # its reusable filename or a widget rerun, determines whether a new
    # source must be inspected. An error leaves the existing staged draft
    # intact and presents one explicit Retry, not repeated heavy parsing.
    if upload is not None:
        st.session_state.pop(uploader_changed_key, None)
        digest = hashlib.sha256(upload.getvalue()).hexdigest()
        staged = st.session_state.get(prefix + "_stage")
        loaded_hash = staged[2].sha256 if staged else ""
        committed_hash = st.session_state.get(prefix + "_committed_upload_digest", "")
        failed_hash = st.session_state.get(prefix + "_failed_digest")
        retry = False
        if failed_hash == digest:
            retry = st.button("Retry report analysis", key=prefix + "_retry_analysis")
        # A committed upload still mounted after saving must not reopen itself.
        # Once another source is staged, however, reselecting that committed
        # file is a new choice and must replace the superseded review.
        unchanged_committed_upload = not staged and digest == committed_hash
        if digest != loaded_hash and not unchanged_committed_upload and (digest != failed_hash or retry):
            try:
                with st.spinner("Stage 1 of 2 · Validating the Word file and reading sections…"):
                    incoming = _stage(upload)
            except (ValueError, OSError) as exc:
                # Retain only a vetted reason; parser strings can contain
                # private source fragments or paths. Neutral reruns preserve
                # this diagnosis until an explicit retry or different source.
                from app.monthly_report_starting_errors import starting_docx_failure_notice
                st.session_state[prefix + "_failed_digest"] = digest
                st.session_state[prefix + "_failed_notice"] = starting_docx_failure_notice(exc)
            else:
                previous = st.session_state.get(prefix + "_stage")
                st.session_state[prefix + "_stage"] = incoming
                st.session_state[prefix + "_uploaded_filename"] = getattr(upload, "name", "Uploaded Word report")
                st.session_state[prefix + "_image_conflict_incarnation"] = uuid4().hex
                st.session_state.pop(prefix + "_image_replacements", None)
                st.session_state.pop(original_token_key, None)
                st.session_state.pop(prefix + "_failed_digest", None)
                st.session_state.pop(prefix + "_failed_notice", None)
                st.session_state.pop(cleanup_notice_key, None)
                try:
                    if previous and previous[0]:
                        previous[0].cleanup()
                except OSError:
                    st.session_state[cleanup_notice_key] = digest
                # Admission above inspected the previous stage. Always rerun
                # before deriving a replacement's native artwork, including
                # when obsolete temporary cleanup failed after installation.
                st.rerun()
    else:
        st.session_state.pop(prefix + "_failed_digest", None)
        st.session_state.pop(prefix + "_failed_notice", None)
        st.session_state.pop(cleanup_notice_key, None)
        # Removing then selecting the same file is an explicit new import.
        # An unchanged native uploader after a successful save is not.
        st.session_state.pop(prefix + "_committed_upload_digest", None)
        previous = st.session_state.get(prefix + "_stage")
        user_cleared = bool(st.session_state.pop(uploader_changed_key, False))
        if previous and previous[0] and user_cleared:
            # Removing the uploader's file cancels its unsaved review too.
            # An explicitly opened saved original has no temporary handle and
            # remains available through its independent action below.
            previous[0].cleanup()
            st.session_state.pop(prefix + "_stage", None)
            st.session_state.pop(prefix + "_uploaded_filename", None)
    if upload is not None and st.session_state.get(prefix + "_failed_digest") == digest:
        prior = st.session_state.get(prefix + "_stage")
        if prior:
            # A rejected replacement does not discard the last valid loaded
            # source or make the newly selected, malformed bytes look approved.
            from app.monthly_report_start_file_card import render_loaded_file_card
            with loaded_card_slot.container():
                render_loaded_file_card(
                    prior, (st.session_state.get(prefix + "_uploaded_filename", "Uploaded Word report")
                            if prior[0] is not None else "Saved original report"),
                    None, identity or (state.profile if state else None), period,
                    remove_key=prefix + "_remove_loaded", on_remove=_remove_loaded_file)
        st.warning(st.session_state.get(prefix + "_failed_notice",
                  "This report could not be analyzed. Choose a valid DOCX or retry; your existing work was preserved."))
        if failed_hash != digest:
            # On the first rejected upload, the earlier Retry control did not
            # exist when the digest was checked. Show it now; on later renders
            # the same keyed button was already mounted above.
            st.button("Retry report analysis", key=prefix + "_retry_analysis")
        st.info("The newly selected file has not been analyzed. Retry or choose another file before continuing.")
        return True
    if not optional_import and not entry_active:
        _open_saved_original()
    staged = st.session_state.get(prefix + "_stage")
    if not staged:
        notice = st.session_state.pop(prefix + "_reference_defaults_notice", "")
        if notice:
            st.warning(notice)
        st.session_state.pop(original_token_key, None)
        return False
    _, path, inspection = staged
    if optional_import:
        st.warning(
            "Starting report review is pending. This review has not changed your report. "
            "The editors still show your current report; source previews may show the pending file. "
            + ("Finish this review to import it, or choose Cancel saved-original review below. "
               if staged[0] is None else
               "Finish this review to import it, or use Clear pending starting report in Starting report options. ")
            + "Your current work and saved versions are unchanged by this file.")
    from app.monthly_report_start_file_card import render_loaded_file_card

    def _show_loaded_card(analysis=None, target=None, *, source_month_unconfirmed=False):
        filename = (st.session_state.get(prefix + "_uploaded_filename", "Uploaded Word report")
                    if staged[0] is not None else "Saved original report")
        with loaded_card_slot.container():
            render_loaded_file_card(
                staged, filename, analysis, target, period,
                remove_key=prefix + "_remove_loaded", on_remove=_remove_loaded_file,
                source_month_unconfirmed=source_month_unconfirmed)

    if st.session_state.pop(prefix + "_removed_cleanup_warning", False):
        st.warning("The selected file was removed from review; its old temporary copy could not be cleaned up.")
    if st.session_state.pop(cleanup_notice_key, None) == inspection.sha256:
        st.warning("The new report is ready for review; the previous temporary review could not be removed.")
    automatic_view = source_view is None
    native_art_size_limited = False
    if source_view is None:
        from app.monthly_report_source_view_runtime import derive_import_view
        try:
            with st.spinner("Stage 2 of 2 · Inspecting Word artwork and source structure…"):
                source_view = derive_import_view(path, inspection)
        except (ValueError, OSError) as exc:
            # Original audit and existing blocking questions remain truthful.
            from app.monthly_report_compatibility_view import CompatibilityBudgetError, MAX_VIEW_SOURCE_BYTES
            # Keep the source-size recovery distinct from the other native
            # processing limits, including an overrun after the bounded read.
            source_byte_budget = (isinstance(exc, CompatibilityBudgetError)
                                  and exc.budget == "source byte budget"
                                  and exc.limit == MAX_VIEW_SOURCE_BYTES)
            if (source_byte_budget or
                    (not isinstance(exc, CompatibilityBudgetError)
                     and path.stat().st_size > MAX_VIEW_SOURCE_BYTES
                     and "source byte budget" in str(exc))):
                native_art_size_limited = True
                st.warning(
                    f"Automatic artwork reading is limited to {byte_limit_label(MAX_VIEW_SOURCE_BYTES)} "
                    f"(uploads can be up to {byte_limit_label(docx_import.MAX_DOCX_BYTES)}). "
                    "Your file isn't damaged and is kept. Choose a template below or upload a smaller copy.")
            elif isinstance(exc, CompatibilityBudgetError):
                native_art_size_limited = True
                st.warning(
                    "Automatic artwork reading stopped. " + str(exc) + " "
                    "Your file isn't damaged and is kept. Choose a template below or upload a smaller copy.")
            else:
                st.warning("Automatic native artwork interpretation is blocked: " + str(exc))
    content_only = False
    if (automatic_view and source_view is not None and state is not None
            and not state.profile.imported_from):
        # The saved design has no source pin. An uploaded report then
        # contributes content only: no source-view save, so the design
        # identity is never rebound to the uploaded file. A pinned design
        # keeps its source-view path: a content-only save would move the
        # saved original that its native rendering is verified against.
        source_view = None
        content_only = True
    if source_view is not None and not automatic_view:
        from app.monthly_report_operational_source import verify_inspection
        try:
            source_view = verify_inspection(path, inspection, source_view)
        except (ValueError, OSError) as exc:
            _show_loaded_card(target=identity or (state.profile if state else None))
            st.error(str(exc))
            return True
    p = prefix + "_" + inspection.sha256[:16]
    if source_view is not None:
        p += "_view_" + source_view.receipt_sha256[:16]
    cancel_original = False
    if staged[0] is None:
        # A later review of identical source bytes is a new action target.
        token = st.session_state.setdefault(original_token_key, uuid4().hex)
        cancel_original = st.button("Cancel saved-original review", key=p + "_cancel_original_" + token)
    if cancel_original:
        # This stage has no uploader to clear. Retire only its unsaved review
        # choices, never the saved original or the current report's work.
        st.session_state.pop(prefix + "_stage", None)
        st.session_state.pop(original_token_key, None)
        for key in list(st.session_state):
            if key.startswith(p + "_"):
                st.session_state.pop(key, None)
        st.rerun()
    if state and staged[0] is None and not prepared.strip():
        _show_loaded_card(target=state.profile)
        st.info("Enter Prepared by above to review the saved original.")
        return True
    if identity:
        candidate = identity
        actor = prepared.strip() or st.text_input(
            "Your name", key=field(p + "_actor", ""))
        missing = [] if actor.strip() else ["Enter your name."]
    else:
        candidate, actor, missing = _identity(contract, prepared, p, field, state, inspection)
    if not candidate:
        _show_loaded_card(target=identity or (state.profile if state else None))
        for message in missing:
            st.info(message)
        return True
    from app.monthly_report_start_import import (
        analyze_starting_report,
        automatic_section_plans,
        build_starting_import,
        merge_source_site_choices,
    )
    profiles = library.list_profiles(contract)
    known_sites = {f.key: f for f in merge_source_site_choices(
        _site_options(contract),
        (f for profile in profiles for f in profile.facilities),
        candidate.facilities)}
    analysis = analyze_starting_report(inspection, candidate, period, known_sites.values(), known_profiles=profiles)
    from app.monthly_report_source_sites_ui import correct_detected_sites
    confirmed_source = correct_detected_sites(
        inspection, candidate, period, analysis.source_sites, tuple(known_sites.values()),
        p, field, source_view=source_view)
    if confirmed_source is not None:
        analysis = analyze_starting_report(
            inspection, candidate, period, known_sites.values(),
            confirmed_sites=confirmed_source, known_profiles=profiles)
    if analysis.site_relation == "unknown":
        st.info("The starting report does not clearly name its sites. Confirm them once so another site's contacts and work are not copied into this report.")
        from app.monthly_report_start_import import source_sites
        inferred_source = {site.key for site in source_sites(inspection, known_sites.values())}
        target_keys = [site.key for site in candidate.facilities if site.key in known_sites]
        if target_keys:
            def _same_sites_as_report(keys=tuple(target_keys)):
                for site_key in keys:
                    st.session_state[field(p + "_source_site_" + site_key, True)] = True
            st.button("These are the same sites as this report", key=p + "_source_same_sites",
                      on_click=_same_sites_as_report,
                      help="One tap selects this report's own sites. Change the boxes if the starting report covered other sites.")
        source_keys = [
            site.key for site in known_sites.values()
            if st.checkbox(site.title, key=field(p + "_source_site_" + site.key,
                                                site.key in inferred_source))
        ]
        with st.expander("A source site is not listed"):
            source_names = st.text_input("Source site name", key=field(p + "_source_site_name", ""),
                                         help="For several source sites, separate the names with semicolons.")
        confirmed_sites = [known_sites[key] for key in source_keys]
        for name in (n.strip() for n in source_names.split(";")):
            if name:
                if not _key(name):
                    st.error("Enter the source site's name using letters or numbers.")
                    _show_loaded_card(analysis, candidate)
                    return True
                confirmed_sites.append(next((f for f in known_sites.values() if name.casefold() in
                                              {n.casefold() for n in (f.title, *f.aliases)}), Facility(_key(name), name)))
        if not confirmed_sites:
            _show_loaded_card(analysis, candidate)
            return True
        analysis = analyze_starting_report(inspection, candidate, period, known_sites.values(),
                                          confirmed_sites=tuple({f.key: f for f in confirmed_sites}.values()))
    from app.monthly_report_source_sites_ui import source_review_epoch, choose_source_report_month
    selected_source_period, period_undecided = choose_source_report_month(
        inspection, candidate, period, p, field, source_view=source_view)
    if period_undecided:
        _show_loaded_card(analysis, candidate, source_month_unconfirmed=True)
        return True  # One explicit decision, before any site/period data is mapped.
    if selected_source_period is not None:
        analysis = analyze_starting_report(
            inspection, candidate, period, known_sites.values(),
            confirmed_sites=analysis.source_sites, known_profiles=profiles,
            confirmed_period=selected_source_period)
    p += "_source_scope_" + source_review_epoch(
        inspection, candidate, period, analysis.source_sites,
        (analysis.site_relation, analysis.source_period), source_view)
    if analysis.source_sites:
        # A starting report that lands after site selection re-suggests the
        # site set from its own detected sites. Suggestions only: the guided
        # flow still lets the remembered profile win as the seed, and the
        # operator corrects before saving.
        st.session_state["monthly_suggested_sites_" + _signature(contract)] = tuple(
            s.key for s in analysis.source_sites)
        st.session_state["monthly_suggested_sites_digest_" + _signature(contract)] = inspection.sha256
    _show_loaded_card(analysis, candidate)
    if analysis.site_relation == "subset":
        covered = ", ".join(site.title for site in analysis.source_sites)
        uncovered = ", ".join(site.title for site in candidate.facilities
                              if site.key not in {s.key for s in analysis.source_sites})
        st.info(f"Source covers {covered} only; {uncovered} keeps its own contacts, photos and work.")
    elif analysis.site_relation == "other":
        st.info("This report covers different sites. Its layout and table headings will be reused; your selected sites keep their own contacts, photos and work.")
    elif analysis.older_items:
        st.info(f"Preparing {period.label}. Earlier monthly work stays in the original. Standing information and any work already updated for this month are carried across.")
    else:
        st.info(f"Preparing {period.label}. Existing work is carried across so you can finish the remaining sections.")
    from app.monthly_report_branding import find_logo, load_branding
    branding = load_branding()
    preferred_logos = tuple(key for key in ("brand_logo", "client_logo")
                            if (state and state.block(key) and state.block(key).asset_hashes)
                            or (branding and find_logo(contract, brand=key == "brand_logo", state=branding)))
    trusted_brand_refs = ()
    if branding is not None and state is not None and working_draft is not None and source_view is None:
        from app.monthly_report_branding import read_logo, LogoArtworkError
        try:
            shared_brand = find_logo(contract, brand=True, state=branding)
            if shared_brand is not None:
                raw_brand = read_logo(shared_brand)  # Revalidates the stored fingerprint.
                trusted_brand_refs = (library.asset_reference(raw_brand, "png"),)
        except LogoArtworkError:
            # A damaged catalog never grants automatic artwork classification.
            trusted_brand_refs = ()
    from app.monthly_report_designs import source_for
    # A content-only import leaves page art (section dividers) to the saved design.
    native_design = source_for(candidate) is not None or content_only
    native_art_review = None
    native_art_pending = False
    if (source_view is not None and state is not None
            and state.profile.imported_from not in ("", inspection.sha256)):
        # An incoming contribution is not permission to replace the saved
        # native design or rebind its source-view authority to different bytes.
        st.info("This is a different starting-report file. Its native artwork cannot yet be combined with this saved report. Your saved report is unchanged. "
                "Add the updated pages in their report sections, or start a separate report to use this design.")
        return True
    if source_view is not None:
        try:
            saved_art = (library.imported_native_art_review(contract, candidate.key, period, source_view=source_view)
                         if state and state.profile.imported_from == inspection.sha256
                         and library.source_view_replay_recorded(contract, candidate.key, period, inspection.sha256) else None)
            from app.monthly_report_native_art_review import _native_art_inventory
            art_inventory = _native_art_inventory(path, source_view, candidate, period)
            native_art_review = _native_art_preservation_review(
                path, source_view, candidate, period, actor, p, field, saved=saved_art,
                inventory=art_inventory)
            native_art_pending = bool(art_inventory.occurrences) and native_art_review is None
        except (ValueError, OSError) as exc:
            st.error(str(exc))
            return True
    seed = automatic_section_plans(inspection, analysis, preferred_logos=preferred_logos,
                                   native_design=native_design, source_view=source_view,
                                   native_art_review=native_art_review, source_path=path,
                                   profile=candidate, period=period)
    seed_signature = _signature((analysis, preferred_logos, native_design) if source_view is None else
                                (analysis, preferred_logos, native_design, native_art_review,
                                 source_view.receipt_sha256))
    if st.session_state.get(p + "_analysis_signature") != seed_signature:
        # A saved, open report may already contain the exact cover contribution.
        # In that narrow case retain its current design and the untouched source
        # rather than asking the operator to classify unrelated header artwork.
        if (state is not None and working_draft is not None and source_view is None
                and (working_draft.profile.contract, working_draft.profile.key, working_draft.period)
                    == (contract, candidate.key, period) and "cover" in seed):
            from app.monthly_report_start_import import reuse_identical_saved_cover
            cover_section = next((section for section in section_reviews(inspection)
                                  if section.key == "cover"), None)
            if cover_section is not None:
                original_cover_plan = seed["cover"]
                seed["cover"] = reuse_identical_saved_cover(
                    original_cover_plan, cover_section, inspection, path,
                    {block.key: block for block in working_draft.blocks}, trusted_brand_refs=trusted_brand_refs)
                if seed["cover"].get("automatic_identical_cover_reuse"):
                    st.session_state[p + "_cover_before_identical_reuse"] = original_cover_plan
                else:
                    st.session_state.pop(p + "_cover_before_identical_reuse", None)
        st.session_state[p + "_section_plans"] = seed
        st.session_state[p + "_analysis_signature"] = seed_signature
    intent = "Automatic starting report"
    sections = section_reviews(inspection, source_view=source_view)
    plans = st.session_state.setdefault(p + "_section_plans", {})
    cover_plan = plans.get("cover", {})
    required_brand_refs = set(cover_plan.get("automatic_brand_identity_refs", ()))
    if (cover_plan.get("automatic_identical_cover_reuse") and required_brand_refs
            and not required_brand_refs.issubset(trusted_brand_refs)):
        # Only the cover decision loses its proof. Keep all other staged choices.
        plans["cover"] = st.session_state.get(p + "_cover_before_identical_reuse", seed.get("cover", {}))
        st.warning("The shared logo changed while the starting report was open. Review its cover again; other section choices are preserved.")
    st.session_state[prefix + "_active_section_review"] = (inspection.sha256, p)
    # Preserve native diagrams at their evidenced Word/ENFRA section before
    # asking the operator about anything. Ordinary image parts already follow
    # suggested_slot; this path is only for complex native Word drawings.
    # Rendering uses the existing bounded, passive Word-page converter and is
    # cached per content hash/section. Failure does not equate to Leave out:
    # the section remains blocked, with its source retained for exact repair.
    from app.monthly_report_visual_preservation import (
        DiagramPreservationError, diagram_source_sections, preserve_section_diagrams,
    )
    diagram_failures = {}
    if analysis.site_relation == "same":
        from app.monthly_report_content_policy import contains_price
        from app.monthly_report_visual_preservation import VISUAL_SLOTS
        for section in sections:
            if section.key in ("cover", "other", "proposals", "accounts_receivable"):
                # Cover art can contain another site's logo and proposals can
                # show money only in image pixels; neither is auto-certified.
                continue
            if _monthly_unsupported_only(section):
                # Monthly artwork starts fresh and is never carried over;
                # an unpreserved monthly diagram never blocks Continue.
                # Artwork resolving to a standing slot keeps preservation.
                continue
            if not any(i.kind == "unsupported" for i in section.items):
                continue
            plan = plans.get(section.key, {})
            if (plan.get("auto_native_diagrams") or plan.get("new_assets")
                    or plan.get("page_layout") and plan.get("unsupported_reviewed")):
                continue
            if any(i.id in analysis.older_items for i in section.items
                   if i.kind == "unsupported"):
                diagram_failures[section.key] = (
                    "This drawing appears to belong to an earlier reporting "
                    "period. Its destination is retained, but it must be checked "
                    "before being carried into the current month."
                )
                continue
            cache_key = p + "_diagram_render_" + section.key
            result = st.session_state.get(cache_key)
            if result is None:
                try:
                    diagram_source_sections(inspection, section)
                    with st.spinner("Keeping the original diagrams in " + section.title + "…"):
                        result = preserve_section_diagrams(path, inspection, section)
                except DiagramPreservationError as exc:
                    result = str(exc)
                st.session_state[cache_key] = result
            if isinstance(result, str):
                diagram_failures[section.key] = result
                continue
            if result:
                plan.update(result)
                plan["unsupported_reviewed"] = True
                plan["questions"] = tuple(q for q in plan.get("questions", ())
                                         if not q.startswith("A Word diagram or image"))
                plan["approved"] = not plan["questions"]
                plans[section.key] = plan

    # A single optional cover photo belongs in a small thumbnail gallery, not
    # a repeated radio under every large photo/logo. The automatic suggestion
    # is already in the plan; clicking a replacement changes only this unsaved
    # draft and leaves the retained original/approved logos untouched.
    # A whole-template choice is explicit and remains staged until the normal
    # atomic Continue save. It never approves the uploaded cover artwork.
    template_choice_key = p + "_independent_template"
    template_choice = st.session_state.get(template_choice_key, {})
    template_scope = (inspection.sha256, candidate.contract, candidate.key, period.key)
    if template_choice and template_choice.get("scope") != template_scope:
        # A namespace key alone is not proof of the full source identity.
        # Retire only this stale opt-in, never another section's review.
        st.session_state.pop(template_choice_key, None)
        template_choice = {}
    fallback_template, fallback_error = "", ""
    cover_review = next((section for section in sections if section.key == "cover"), None)
    if state is None and source_view is None and cover_review is not None:
        from app.monthly_report_start_import import unresolved_cover_artwork
        from app.monthly_report_template_fallback import verified_master_template
        cover_needs_template = (any(item.kind == "unsupported" for item in cover_review.items)
                                or unresolved_cover_artwork(cover_review.items))
        has_source_attachments = any(item.kind == "source_attachment" for item in inspection.items)
        if cover_needs_template or has_source_attachments:
            if has_source_attachments:
                st.caption("The original report stays available as a reference. Use the verified ENFRA "
                           "template to create Word and PDF without carrying over the embedded objects.")
            try:
                available_template = verified_master_template(candidate, template_choice.get("template", ""))
                if template_choice:
                    fallback_template = available_template
            except (ValueError, OSError) as exc:
                available_template = ""
                if cover_needs_template or template_choice:
                    fallback_error = str(exc)
                    st.error(fallback_error)
                elif has_source_attachments:
                    st.caption("No verified ENFRA template is available yet. You can still save the "
                               "source files and review, but this upload’s design cannot be used to create the report.")
            if available_template:
                st.caption("Use the ENFRA template for the whole report, not just its cover. "
                           "The uploaded report’s original formatting will not be reproduced. "
                           "Your body review, edits and original file stay; imported cover artwork is left out. "
                           "Nothing is saved until Continue.")
                if not fallback_template:
                    if st.button("Use ENFRA template and keep this review", key=p + "_choose_template"):
                        from copy import deepcopy
                        st.session_state[template_choice_key] = {
                            "template": available_template, "scope": template_scope, "cover_plan": deepcopy(plans["cover"])}
                        plans["cover"] = dict(plans["cover"], action="Leave this section out", omit=True,
                                               approved=True, questions=[])
                        _replace_cover_action(p, "Leave this section out")
                        st.rerun()
                elif st.button("Keep uploaded report design instead", key=p + "_cancel_template"):
                    plans["cover"] = template_choice["cover_plan"]
                    _replace_cover_action(p, plans["cover"].get("action", "Keep and review"))
                    st.session_state.pop(template_choice_key, None)
                    st.rerun()
    cover_photo_ids = ()
    if plans.get("cover", {}).get("automatic_identical_cover_reuse"):
        st.caption("Your matching cover design is kept. The uploaded original stays available.")
        if st.button("Review uploaded cover instead", key=p + "_review_uploaded_cover"):
            previous = st.session_state.pop(p + "_cover_before_identical_reuse", None)
            if previous is not None:
                plans["cover"] = previous
                _replace_cover_action(p, previous.get("action", "Keep and review"))
                st.rerun()
    cover_section = next((section for section in sections if section.key == "cover"), None)
    if cover_section and analysis.site_relation == "same":
        from app.monthly_report_start_import import cover_photo_candidates, cover_photo_choice_pending
        from app.monthly_report_picture_cards import review_cover_gallery
        from app.monthly_report_native_art_review import native_cover_furniture_ids
        furniture_ids = native_cover_furniture_ids(inspection.items) if source_view is not None else ()
        candidates = cover_photo_candidates(cover_section.items, native_furniture_ids=furniture_ids)
        if candidates:
            cover_photo_ids = tuple(item.id for item in candidates)
            with st.expander("Cover photograph", expanded=True,
                             key=p + "_cover_gallery_expander", on_change="rerun") as gallery:
                if gallery.open:
                    existing = plans["cover"]
                    if existing.get("omit"):
                        st.caption("Imported cover photos are not selected while this upload’s cover content is left out. Change that choice in Cover and page design below.")
                    else:
                        updated = dict(existing)
                        updated["selected"] = list(existing.get("selected", ()))
                        updated["destinations"] = dict(existing.get("destinations", {}))
                        review_cover_gallery(candidates, path, p + "_cover_gallery",
                                             existing, updated)
                        # No blanket approval button: the selected source photo
                        # still flows through the image/package safety checks.
                        # A photograph selection cannot resolve unread Word art
                        # or a previous blocking review in this same cover.
                        updated["approved"] = bool(existing.get("approved")
                                                   and not updated.get("questions"))
                        plans["cover"] = updated
    questions = [section for section in sections if plans.get(section.key, {}).get("questions")]
    if diagram_failures:
        st.subheader("Diagrams needing a specific recovery")
        for section in sections:
            if section.key not in diagram_failures:
                continue
            with st.container(border=True):
                st.markdown("**" + section.title + "**")
                st.warning(diagram_failures[section.key])
                key = p + "_diagram_render_" + section.key
                if st.button("Retry safe diagram preservation for " + section.title,
                             key=key + "_retry"):
                    st.session_state.pop(key, None)
                    st.rerun()
                from app.monthly_report_visual_preservation import VISUAL_SLOTS
                slot = VISUAL_SLOTS.get(section.key)
                if slot:
                    upload = picture_uploader(
                        "Clear replacement diagram for " + section.title,
                        key=p + "_diagram_replacement_" + section.key,
                        max_upload_size=30,
                    )
                    if upload:
                        try:
                            picture = normalize_report_image(
                                upload.getvalue(), Path(upload.name).suffix,
                                line_art=section.key in ("organization", "subcontractors", "capital", "rfi"),
                            )
                        except (ValueError, OSError):
                            st.error("The replacement image could not be safely read. The original is unchanged.")
                        else:
                            plan = plans[section.key]
                            plan["new_assets"] = [(slot, picture)]
                            plan["unsupported_reviewed"] = True
                            plan["questions"] = tuple(q for q in plan.get("questions", ())
                                                      if not q.startswith("A Word diagram or image"))
                            plan["approved"] = not plan["questions"]
                            plans[section.key] = plan
                            st.caption("The replacement is selected for this section and "
                                       "will be saved only when you continue.")
    # A recoverable diagram has its own exact-section retry/upload directly
    # above. Do not show a second generic Keep/Edit/Leave-out radio for that
    # same unresolved object.
    questions = _starting_review_sections(sections, plans, diagram_failures)
    if questions:
        pending_review = any(not plans[s.key].get("approved") or plans[s.key].get("questions")
                             for s in questions)
        st.subheader("A few details need a check" if pending_review else "Imported content is ready")
        first_open = next((s.key for s in questions
                           if not plans[s.key].get("approved") or plans[s.key].get("questions")),
                          None)
        if first_open is None:
            # Nothing blocks Continue, but monthly work that starts fresh
            # should be visible rather than hidden in a collapsed card.
            first_open = next((s.key for s in questions
                               if any(i not in plans[s.key].get("selected", ())
                                      for i in plans[s.key].get("monthly_not_carried", ()))),
                              None)
        for index, section in enumerate(questions):
            # Keep month-confirmed content reachable for corrections. Reuse its
            # stable, collapsible card rather than removing its widgets (and
            # losing the only edit path) after acknowledgment. The first
            # section still needing attention opens; approved sections stay
            # present but collapsed.
            if not plans[section.key].get("approved") or plans[section.key].get("questions"):
                for message in seed[section.key]["questions"]:
                    st.caption(section.title + ": " + message)
            # Quiet "done for you" notes: the choice is already made.
            for note in plans[section.key].get("auto_notes", ()):
                st.caption(section.title + ": " + note)
            _section_card(section, path, inspection, period, p, field, plans,
                          index == 0 or section.key == first_open,
                          cover_photo_ids=cover_photo_ids if section.key == "cover" else (),
                          cover_design_available=state is not None or bool(fallback_template),
                          independent_template=bool(fallback_template),
                          native_art_size_limited=native_art_size_limited,
                          source_name=upload.name if upload is not None else "Saved original Word report",
                          source_view=source_view, profile=candidate, content_only=content_only)
    with st.expander("Review what will be carried across (optional)", key=p + "_check_import", on_change="rerun") as details:
        if details.open:
            from app.monthly_report_carryover_summary import render_carryover_summary
            render_carryover_summary(sections, plans)
    remaining = [s.title for s in sections if not plans.get(s.key, {}).get("approved")]
    todo = [*missing, *(["Review these sections: " + "; ".join(remaining) + "."] if remaining else [])]
    if (cover_section is not None and analysis.site_relation == "same"
            and cover_photo_choice_pending(cover_section.items, plans.get("cover", {}),
                                           native_furniture_ids=furniture_ids)):
        # An empty gallery selection is not the user's No-cover decision.
        # This also protects the secondary uploader when its card is closed.
        todo.append("Choose a cover photograph above or select No cover photograph "
                    "before continuing; this report's photo has not been decided.")
    if fallback_error:
        todo.append("The selected ENFRA template could not be verified; your review is unchanged.")
    if fallback_template and not plans.get("cover", {}).get("omit"):
        todo.append("Leave this upload’s cover contribution out to use the independent ENFRA template.")
    if native_art_pending:
        todo.append("Review the native page artwork above before continuing.")
    if state is None and not fallback_template and cover_section and plans["cover"].get("approved"):
        from app.monthly_report_start_import import unresolved_cover_artwork
        from app.monthly_report_native_art_review import native_cover_furniture_ids
        furniture_ids = native_cover_furniture_ids(inspection.items) if source_view is not None else ()
        kept_native = set()
        if native_art_review is not None:
            from app.monthly_report_native_art_review import verify_native_art_review
            context = verify_native_art_review(path, source_view, candidate, period, native_art_review)
            kept_native = {item.original_id for item in context.inventory.occurrences}
        if (any(item.kind == "unsupported" for item in cover_section.items)
                or any(item.id not in kept_native for item in unresolved_cover_artwork(cover_section.items, native_furniture_ids=furniture_ids))):
            # Even deliberately excluded foreign content would remain inside a
            # new profile's uploaded native design. A contribution omission or
            # an older staged approval cannot certify that design's artwork.
            unread = next((item for item in cover_section.items if item.kind == "unsupported"), None)
            detail = (f"{unread.id} · {unread.note} " if unread is not None else
                      "Cover image identity has no confirmed photograph or logo role. ")
            message = ("The cover artwork in " + (upload.name if upload is not None else "the saved original") +
                       " is unread or has no confirmed role. " + detail +
                       "Repair it in the original Word file by exporting or replacing the identified "
                       "object as PNG/JPEG, then choose the corrected DOCX in Starting report and analyze again. "
                       "An existing saved cover or verified ENFRA template may be available "
                       "as a separate explicit fallback. The original upload and already "
                       "edited body sections remain available.")
            if native_art_size_limited:
                message = ("This file's page design can't be used because it's too large to read. "
                           "Choose a template above or upload a smaller copy.")
            st.error(message)
            todo.append("Choose a template or upload a smaller copy to continue."
                        if native_art_size_limited else
                        "Repair the source cover artwork before using it as a new report design.")
    prepared_import = None
    def _prepare_merge():
        nonlocal prepared_import
        if prepared_import is None:
            # New eager preflight work shares the existing admission gate with
            # previews/exports. Keep one normalized import only in this rerun,
            # never a second decoded copy or a cross-rerun/session asset cache.
            from app.monthly_report_render_jobs import work_slot
            try:
                with work_slot(preview=True, review=comparison_retry) if recovery_preflight else nullcontext():
                    prepared_import = build_starting_import(
                        path, inspection, tuple(plans[s.key] for s in sections),
                        source_view=source_view, profile=candidate, period=period)
            except OSError as exc:
                import errno as _errno
                if exc.errno != _errno.ENOSPC:
                    raise
                # Served 2026-12-11: a full hosted disk stalled this
                # comparison indefinitely. Reclaim unreferenced stages and
                # scratch once, then retry the build a single time.
                from app.monthly_report_entry_pending import reclaim_disk_space
                reclaim_disk_space()
                with work_slot(preview=True, review=comparison_retry) if recovery_preflight else nullcontext():
                    prepared_import = build_starting_import(
                        path, inspection, tuple(plans[s.key] for s in sections),
                        source_view=source_view, profile=candidate, period=period)
        else:
            # Continue may reuse immutable normalized bytes from this exact
            # render, but source identity and mutable saved state are checked
            # again, then profile/snapshot CAS protects final publication.
            if path.stat().st_size > docx_import.MAX_DOCX_BYTES:
                raise ValueError(docx_size_error(docx_import.MAX_DOCX_BYTES))
            with path.open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != inspection.sha256:
                    raise ValueError("Original DOCX changed during review. Analyze it again.")
        mapped, mappings = prepared_import
        profile = candidate if state else design_profile(candidate, inspection, mappings, mapped.overrides)
        # A small partial source is not evidence that its missing master
        # sections were deliberately left out.  A near-complete report is:
        # when it names every standard section except one or more, retain only
        # those explicit report choices.  This avoids turning a recovered
        # partial upload into a permanently shortened report while preserving
        # a full reference's deliberate section omission.
        core_sections = {section.key for section in default_sections()
                         if not section.appendix}
        observed_sections = {item.section for item in inspection.items
                             if item.part == "word/document.xml" and item.section in core_sections}
        # Accepted mappings are evidence for their target sections, even
        # when the original heading was not recognized. Keep the separate
        # near-complete-source threshold based on observed headings.
        mapped_slots = {mapping.slot for mapping in mappings}
        mapped_sections = {section.key for section in default_sections()
                           if any(block.key in mapped_slots for block in section.blocks)}
        source_omissions = (tuple(section.key for section in default_sections()
                                  if not section.appendix and section.key not in observed_sections
                                  and section.key not in mapped_sections)
                            if state is None and len(observed_sections) >= len(core_sections) - 1
                            else ())
        # A starting report's section selection is evidence about this report,
        # not a design preference for every later report under the contract.
        # Keep the inspected omissions long enough to put them on this draft,
        # then clear the profile-level design exclusions before it is saved.
        profile = replace(profile, excluded_sections=())
        if fallback_template:
            from app.monthly_report_template_fallback import fallback_profile
            profile = fallback_profile(profile, fallback_template)
        draft = imported_draft(profile, period, actor, mapped)
        omitted = tuple(section.key for section in draft.sections
                        if section.key in source_omissions)
        # Preserve the historical complete starter skeleton for a partial
        # source, while a full reference can explicitly leave named sections
        # out of this one report.  ``omitted_sections`` owns that choice so a
        # later report may include the same section again.
        draft = replace(
            draft,
            sections=tuple(replace(section, included=section.key not in source_omissions)
                           for section in draft.sections),
            omitted_sections=omitted,
        )
        if fallback_template:
            from app.monthly_report_template_fallback import validate_fallback_sections
            validate_fallback_sections(draft)
        replay_existing = state and (source_view is None or library.source_view_replay_recorded(
            contract, profile.key, period, inspection.sha256))
        previous, verified = library.starting_contribution(
            contract, profile.key, period, inspection.sha256, source_view=source_view) if replay_existing else (None, False)
        from app.monthly_report_period_roll import read_cover_period
        previous, previous_source_period = read_cover_period(previous, inspection.sha256)
        from app.monthly_report_start_replay import (
            retain_automatic_divider_contributions, retain_automatic_logo_contributions,
        )
        incoming_keys = {block.key for block in draft.blocks}
        draft = retain_automatic_logo_contributions(
            draft, previous, verified=verified, inspection=inspection,
            plans=plans.values(), preferred_logos=preferred_logos)
        draft = retain_automatic_divider_contributions(
            draft, previous, verified=verified, inspection=inspection,
            plans=plans.values(), native_design=native_design)
        consumed_logo_slots = {block.key for block in draft.blocks
                               if block.key in ("brand_logo", "client_logo") and block.key not in incoming_keys}
        current = library.load_snapshot(contract, profile.key, period) if state else None
        prior_import = library.load_imported_draft(contract, profile.key) if state else None
        base = current.draft if current else None
        if working_draft is not None:
            if (working_draft.profile.contract, working_draft.profile.key, working_draft.period) != (contract, profile.key, period):
                raise ValueError("The open draft belongs to different sites or a different month. Reopen the intended report before importing.")
            if working_revision != (current.revision if current else 0):
                raise ValueError("Another version was saved while you were working. Compare and accept that version using Save progress before adding this report. Your open draft and upload are preserved.")
            base = working_draft
        elif prior_import and prior_import.period == period and (not current or library.imported_snapshot_revision(contract, profile.key) == current.revision):
            # Bootstrap already includes this exact snapshot plus the
            # last acknowledged import. Appending the snapshot again
            # can resurrect its older text or duplicate edited tables.
            base = prior_import
        return mapped, profile, draft, previous, verified, consumed_logo_slots, current, base, previous_source_period

    from app.monthly_report_start_conflicts import (
        LABELS, image_conflicts, apply_replacements, single_image_merge_refusals, snapshot_guard,
        cover_photo_left_behind,
    )
    replacement_key = prefix + "_image_replacements"
    incarnation_key = prefix + "_image_conflict_incarnation"
    incarnation = st.session_state.setdefault(incarnation_key, uuid4().hex)
    decisions = st.session_state.setdefault(replacement_key, {})
    review_scope = _signature((inspection.sha256, tuple(plan_signature(plan) for plan in plans.values()),
                               candidate, actor, working_draft, working_revision,
                               state.revision if state else 0))
    # A deliberate retry belongs only to this exact source/report review.
    # Consume it once; automatic reruns retain fail-fast preview admission.
    comparison_retry = st.session_state.pop(prefix + "_comparison_retry", None) == review_scope

    choice_admission = st.session_state.pop(prefix + "_comparison_choice", None)
    comparison_retry = comparison_retry or bool(decisions and choice_admission == (
        review_scope, incarnation, tuple(sorted(decisions.items()))))

    if st.session_state.get(prefix + "_image_review_scope") != review_scope:
        decisions.clear()
        incarnation = uuid4().hex
        st.session_state[incarnation_key] = incarnation
        st.session_state[prefix + "_image_review_scope"] = review_scope
    def _conflict_context(current):
        return dict(verified=verified, source_sha256=inspection.sha256,
                    profile_revision=state.revision if state else 0,
                    snapshot_revision=current.revision if current else 0,
                    incarnation=incarnation)

    has_page = any(slot in LABELS or slot == "cover_photo"
                   for plan in plans.values()
                   for slot in (*plan.get("destinations", {}).values(),
                                *(slot for slot, _ in plan.get("new_assets", ())),
                                *(slot for slot, _ in plan.get("preserved_assets", ()))))
    recovery_preflight = bool(state and not todo and has_page)
    if recovery_preflight:
        from app.monthly_report_render_jobs import RenderBusy
        try:
            mapped, profile, incoming_draft, previous, verified, _, current, base, _ = _prepare_merge()
            scope = _signature((base, incoming_draft, previous, verified, state.revision,
                                current.revision if current else 0))
            scope_key = prefix + "_image_conflict_scope"
            if st.session_state.get(scope_key) != scope:
                decisions.clear()
                incarnation = uuid4().hex
                st.session_state[incarnation_key] = incarnation
                st.session_state[scope_key] = scope
            conflicts = image_conflicts(base, incoming_draft, previous, **_conflict_context(current))
            valid = {conflict.slot: conflict.binding for conflict in conflicts}
            if any(valid.get(slot) != binding for slot, binding in decisions.items()):
                decisions.clear()
                st.warning("The report or incoming picture changed. Review both pictures again before replacing anything.")
            if conflicts:
                st.subheader("A report page already has an independent picture source")
                st.caption("Your current report is unchanged. These pages have independent source identities, even when they look the same. Compare both pages before explicitly choosing the incoming source. This does not approve its contents.")
                assets = dict((*working_assets, *mapped.assets))
                for conflict in conflicts:
                    with st.container(border=True):
                        st.markdown("**" + conflict.label + "**")
                        for label, block in (("Current report", conflict.current), ("Incoming report", conflict.incoming)):
                            reference = block.asset_hashes[0]
                            raw = assets.get(reference) or library.read_asset(contract, profile.key, reference)
                            if library.asset_reference(raw, reference.rsplit(".", 1)[-1]) != reference:
                                raise ValueError("A preview picture changed. Review the source again; your report is unchanged.")
                            st.image(raw, width="stretch", caption=label + " — " + conflict.label)
                            st.caption("Picture caption: " + (block.asset_captions[0] if block.asset_captions else "(none)"))
                        if decisions.get(conflict.slot) == conflict.binding:
                            st.caption("Incoming page selected. Nothing changes until you continue and the import saves successfully.")
                        def choose_incoming(slot, binding, expected_review, expected_incarnation, expected_scope):
                            if (st.session_state.get(prefix + "_image_review_scope") != expected_review
                                    or st.session_state.get(incarnation_key) != expected_incarnation
                                    or st.session_state.get(scope_key) != expected_scope):
                                return
                            decisions[slot] = binding
                            st.session_state[prefix + "_comparison_choice"] = (
                                expected_review, expected_incarnation, tuple(sorted(decisions.items())))
                        st.button("Use incoming " + conflict.label.lower(), key=p + "_replace_" + conflict.binding,
                                  on_click=choose_incoming,
                                  args=(conflict.slot, conflict.binding, review_scope, incarnation, scope))
                        if st.button("Keep current " + conflict.label.lower() + " and return to review", key=p + "_keep_" + conflict.binding):
                            decisions.clear()
                            st.session_state[incarnation_key] = uuid4().hex
                            st.rerun()
                if any(decisions.get(conflict.slot) != conflict.binding for conflict in conflicts):
                    todo.append("Compare the different report pages above. Keeping the current page leaves this incoming report unimported.")
            # A single-image collision this review has no control for (the cover
            # photo) refuses at save time otherwise, making Continue a dead click.
            # With no explicit gallery choice the cover defaults to keep-saved:
            # the import proceeds and the incoming photo is left behind with a
            # visible notice instead of blocking. An explicit choice still wins.
            cover_plan = plans.get("cover", {})
            # The same explicit-choice bool the Continue handler passes to
            # the save merge, so the preflight and the save evaluate one
            # policy (#1334).
            cover_explicit = bool(cover_plan.get("cover_choice_explicit")
                                  or cover_plan.get("cover_photo_omitted"))
            left_behind_notice = cover_photo_left_behind(
                base, incoming_draft, previous, verified=verified,
                explicit_choice=cover_explicit)
            if left_behind_notice:
                st.info(left_behind_notice)
            from app.monthly_report_start_conflicts import org_chart_left_behind
            org_notice = org_chart_left_behind(
                base, incoming_draft, previous, verified=verified)
            if org_notice:
                st.info(org_notice)
            for slot, refusal in single_image_merge_refusals(
                    base, incoming_draft, previous, verified=verified,
                    handled={conflict.slot for conflict in conflicts},
                    cover_choice_explicit=cover_explicit):
                if slot == "cover_photo" and left_behind_notice:
                    continue
                if slot == "org_chart" and org_notice:
                    continue
                todo.append(refusal)
        except (ValueError, OSError, RenderBusy) as exc:
            decisions.clear()
            st.session_state[incarnation_key] = uuid4().hex
            if isinstance(exc, RenderBusy):
                st.caption("Preparing the page comparison. Your report and upload are unchanged.")
            else:
                st.error(str(exc))
            if isinstance(exc, RenderBusy):
                st.button("Retry report page comparison",
                          key=p + "_retry_page_comparison_" + review_scope,
                          on_click=st.session_state.__setitem__,
                          args=(prefix + "_comparison_retry", review_scope))
                todo.append(_CALM + "Report page comparison is waiting for capacity. Your report and upload are unchanged.")
                from app.monthly_report_busy_ui import auto_retry_when_free
                auto_retry_when_free(prefix + "_comparison_retry", review_scope)
            else:
                import errno as _errno
                if isinstance(exc, OSError) and exc.errno == _errno.ENOSPC:
                    todo.append("Report storage is full, so the page comparison could not finish. Your report and upload are unchanged; retry in a few minutes.")
                else:
                    todo.append("Resolve the existing report conflict before continuing; your report and upload are unchanged.")
        else:
            from app.monthly_report_busy_ui import clear_auto_retry
            clear_auto_retry(prefix + "_comparison_retry")
    for message in todo:
        if message.startswith(_CALM):
            st.caption(message[len(_CALM):])
        else:
            st.info(message)
    if not todo:
        st.success("Your sites and sections are ready. Continue to add this month’s files and finish the report.")
    # Both private designs supply their own furniture. Review the same
    # content, but do not inherit artwork from the uploaded report's design.
    if not missing and staged[0] is not None and actor.strip():
        from app.monthly_report_private_build import builtin_plans, private_chart_candidate, starting_design_options
        private_plans = builtin_plans(sections, plans, inspection, analysis.site_relation, source_view=source_view)
        if private_plans is None:
            from app.monthly_report_staged_private_ui import retire_if_active
            retire_if_active(st)
        from app.monthly_report_testing import scope as testing_scope
        if private_plans is not None and testing_scope() is None:
            from app.monthly_report_staged_private_ui import active_on_this_render, render as render_private_copy
            chart_item = private_chart_candidate(sections, private_plans, inspection)
            def chart_preview():
                from app.monthly_report_import import read_import_image
                return read_import_image(path, chart_item, preview=True, source_view=source_view)

            def private_seed(chart_choice=None, design_choice='generic'):
                from app.monthly_report_branding import apply_defaults
                from app.monthly_report_private_build import (private_chart_assignment, starting_design_profile,
                                                              starting_draft)
                from app.monthly_report_private_starting_reference import starting_reference
                from app.monthly_report_render_jobs import work_slot
                source_period = ReportPeriod(*analysis.source_period) if analysis.source_period else None
                cover = next((plan for plan in private_plans if plan.get("key") == "cover"), {})
                reviewed = (private_chart_assignment(sections, private_plans, inspection, chart_choice)
                            if chart_choice else private_plans)
                with work_slot(preview=True):
                    draft, assets = starting_draft(path, inspection,
                        starting_design_profile(candidate, design_choice),
                        period, actor, reviewed, source_period=source_period, source_view=source_view,
                        proposal_analysis=analysis,
                        source_filename=st.session_state.get(prefix + "_uploaded_filename", Path(path).name),
                        cover_choice_explicit=bool(cover.get("cover_choice_explicit") or cover.get("cover_photo_omitted")))
                reviewed_assets = dict(assets)
                draft = apply_defaults(draft, reviewed_assets)
                return draft, tuple(reviewed_assets.items()), starting_reference(path, draft, inspection.sha256)
            render_private_copy(st, _signature((p, review_scope, incarnation,
                                tuple(plan_signature(plan) for plan in private_plans))), private_seed,
                                container_key=p + '_private_stage_expander',
                                design_options=starting_design_options(candidate),
                                chart_review=((inspection.sha256, chart_item.id), chart_preview) if chart_item else None)
            if active_on_this_render(st):
                return True  # Do not offer a shared save alongside the active private copy.
    st.caption("Saving remembers this design and its site information for next month. Saved content is shared in this public internal-testing app. Your entered name records the change; it is not a login.")
    if st.button("Continue to this month’s updates", key=p + "_save", type="primary", disabled=bool(todo) or not candidate):
        try:
            if todo:
                raise ValueError("Resolve the remaining starting-report messages before continuing. Your draft and upload are unchanged.")
            with st.spinner("Saving your report and its reusable design…"):
                (mapped, profile, draft, previous, verified, consumed_logo_slots,
                 current, base, previous_source_period) = _prepare_merge()
                source_draft = draft
                if decisions:
                    base = apply_replacements(base, draft, previous, decisions, **_conflict_context(current))
                # Keep-saved default (owner decision 2 Dec): with no explicit
                # gallery choice the saved cover wins and the incoming photo is
                # left behind, so the merge never sees it. The contribution
                # receipt must forget the cover too, or its replay guard reads
                # the stripped block as a deliberate leave-out. source_draft
                # keeps the untouched source record.
                cover_plan = plans.get("cover", {})
                cover_explicit = bool(cover_plan.get("cover_choice_explicit")
                                      or cover_plan.get("cover_photo_omitted"))
                left_behind_notice = cover_photo_left_behind(
                    base, draft, previous, verified=verified,
                    explicit_choice=cover_explicit)
                if left_behind_notice:
                    _without_cover = lambda d: (replace(d, blocks=tuple(b for b in d.blocks if b.key != "cover_photo"))
                                                if d is not None else None)
                    draft = _without_cover(draft)
                    previous = _without_cover(previous)
                from app.monthly_report_period_roll import merge_period_checked_import, record_cover_period
                from app.monthly_report_start_import import cover_report_periods
                source_period = ReportPeriod(*analysis.source_period) if analysis.source_period else None
                draft = merge_period_checked_import(
                    base, draft, previous, source_period=source_period, verified=verified,
                    cover_choice_explicit=cover_explicit, previous_source_period=previous_source_period,
                    cover_periods=(tuple(ReportPeriod(*p) for p in cover_report_periods(inspection))
                                   if selected_source_period is not None else ()))
                from app.monthly_report_start_proposals import carry_starting_proposals
                draft = carry_starting_proposals(
                    draft, inspection, analysis, tuple(plans.values()),
                    filename=st.session_state.get(prefix + "_uploaded_filename", Path(path).name))
                acknowledged = record_cover_period(
                    source_draft, inspection.sha256, source_period if selected_source_period is not None else None)
                # Existing reviewed logos belong to the selected sites/contract.
                # A starting report must not replace them with older artwork.
                assets = dict((*working_assets, *mapped.assets))
                blocks = {b.key: b for b in draft.blocks}
                # Three-way replay has already preserved report-only Clear or
                # removal of consumed source logos. Standing/default art cannot
                # silently refill those slots after that decision.
                for key in preferred_logos:
                    saved = state.block(key) if state else None
                    if saved and saved.asset_hashes and key not in blocks and key not in consumed_logo_slots:
                        blocks[key] = saved
                        for reference in saved.asset_hashes:
                            assets[reference] = library.read_asset(contract, profile.key, reference)
                # A source-proved current shared brand may replace only the
                # exact unedited prior shared default in this new report version.
                from app.monthly_report_branding import apply_defaults, refresh_proven_prior_default_brand
                cover_proof = plans.get("cover", {})
                brand_identity_refs = tuple(cover_proof.get("automatic_brand_identity_refs", ()))
                if cover_proof.get("automatic_identical_cover_reuse") and brand_identity_refs:
                    from app.monthly_report_start_import import reuse_identical_saved_cover
                    prior_cover = st.session_state.get(p + "_cover_before_identical_reuse")
                    cover_section = next((section for section in sections if section.key == "cover"), None)
                    rechecked = (reuse_identical_saved_cover(prior_cover, cover_section, inspection, path,
                                 {block.key: block for block in base.blocks}, trusted_brand_refs=trusted_brand_refs)
                                 if prior_cover and cover_section is not None and base is not None else {})
                    if (not rechecked.get("automatic_identical_cover_reuse") or
                            tuple(rechecked.get("automatic_brand_identity_refs", ())) != brand_identity_refs):
                        raise ValueError("The source or current cover changed. Review its artwork before continuing.")
                if cover_proof.get("automatic_identical_cover_reuse"):
                    blocks["brand_logo"] = refresh_proven_prior_default_brand(
                        blocks.get("brand_logo"), cover_proof.get("automatic_brand_identity_refs", ()), assets)
                    if blocks["brand_logo"] is None:
                        blocks.pop("brand_logo")
                # Preserve a complete reference report's explicit per-report
                # section omissions.  The capacity feed below consults its
                # own accepted-plan inclusion gate, so it does not need to
                # turn a deliberately omitted section back on.
                draft = apply_defaults(replace(draft, blocks=tuple(blocks.values())),
                                       assets, skip_slots=consumed_logo_slots)
                # Accepted thermal capacity tables also first-fill the reusable
                # store, so the next report starts from the reviewed values.
                # A rejected Continue must never leave standing capacity rows
                # behind: the draft block refreshes from an unsaved preview of
                # the fill here, and the durable publish runs only after
                # save_report_setup succeeds below.
                thermal_tables = accepted_thermal_capacity_tables(plans)
                from app import monthly_report_capacity as capacity
                feed_allowed = bool(thermal_tables) and capacity.import_feed_allowed(analysis, inspection, actor)
                capacity_entries, capacity_source = (), None
                capacity_feed_notice = None
                if feed_allowed:
                    try:
                        uploaded_filename = st.session_state.get(prefix + "_uploaded_filename", Path(path).name)
                        capacity_source = ReportSource(id="", filename=Path(str(uploaded_filename)).name,
                                                       sha256=inspection.sha256, suffix=Path(path).suffix.lower())
                        scopes = capacity.native_table_scopes(inspection)
                        if any(item_id not in scopes for item_id, _ in thermal_tables):
                            raise ValueError("The selected capacity table no longer matches its source. Review the report again.")
                        capacity_entries = tuple((scopes[item_id][1], table.columns, table.rows,
                                                  scopes[item_id][0]) for item_id, table in thermal_tables)
                        preview, _ = capacity.preview_first_fill(profile, capacity_entries, capacity_source)
                        if preview is not None:
                            refreshed = capacity.report_only_block(profile, preview)
                            present_capacity = next((b for b in draft.blocks if b.key == "thermal_capacity"), None)
                            if refreshed and (present_capacity is None
                                              or capacity.can_refresh_capacity(profile, present_capacity)):
                                content = tuple(refreshed if b.key == "thermal_capacity" else b
                                                for b in draft.blocks)
                                if not any(b.key == "thermal_capacity" for b in content):
                                    content += (refreshed,)
                                draft = replace(draft, blocks=content)
                    except (ValueError, OSError) as capacity_exc:
                        feed_allowed = False
                        capacity_feed_notice = "The reusable thermal capacity was not updated: " + str(capacity_exc)
                review = {"sha256": inspection.sha256, "intent": intent, "period": period.key, "image_review_scope": p,
                          "inferred_source": asdict(analysis),
                          "items": [asdict(i) for i in inspection.items],
                          "section_plans": [{k: v for k, v in plan.items() if k not in ("new_assets", "preserved_assets")} for plan in plans.values()]}
                if fallback_template:
                    review["independent_template_choice"] = {"template": fallback_template, "scope": "whole-report", "source_cover": "left-out"}
                if native_art_review is not None:
                    review["native_art_review"] = native_art_review
                # Normalize dataclass table values for the JSON audit record.
                review["section_plans"] = [dict(plan, tables={k: asdict(v) for k, v in plan.get("tables", {}).items()}) for plan in review["section_plans"]]
                if decisions:
                    review["single_image_replacements"] = dict(decisions)
                if left_behind_notice:
                    review["cover_photo_left_behind"] = True
                if capacity_feed_notice:
                    review["capacity_feed_notice"] = capacity_feed_notice
                # Persist a pending attempt with the import itself. If the
                # process stops after saving and before publication finishes,
                # the saved review never implies that capacity was published.
                capacity_attempt = uuid4().hex if feed_allowed else ""
                if capacity_attempt:
                    review["capacity_feed_attempt"] = capacity_attempt
                guard = snapshot_guard(profile, period, current.revision if current else 0,
                                       current.draft.fingerprint if current else "") if decisions else nullcontext()
                saved_setup = None
                def commit_import():
                    nonlocal saved_setup
                    saved_setup = library.save_report_setup(
                        profile, draft, path, review, assets=tuple(assets.items()),
                        expected_revision=state.revision if state else 0, actor=actor, confirmed=True,
                        snapshot_revision=current.revision if current else 0, source_draft=acknowledged, source_view=source_view)
                with guard:
                    if feed_allowed:
                        # Only a durable accepted save may publish standing capacity.
                        capacity_saved, unmatched, capacity_error = capacity.publish_first_fill_after_save(
                            profile, capacity_entries, capacity_source, actor=actor, save=commit_import,
                            source_path=lambda: library.imported_original(profile.contract, profile.key))
                        if capacity_error:
                            capacity_feed_notice = "The reusable thermal capacity was not updated: " + capacity_error
                        elif unmatched:
                            capacity_feed_notice = (f"{unmatched} capacity row(s) had no matched site; they were not copied "
                                                    "to the reusable store. Add them in Monthly Scorecards.")
                        from app.monthly_report_capacity_publication import record_capacity_feed_outcome
                        from app.monthly_report_render_jobs import RenderBusy
                        outcome = ("failed" if capacity_error else "unmatched" if unmatched else
                                   "updated" if capacity_saved is not None else "unchanged")
                        try:
                            record_capacity_feed_outcome(
                                profile, period, inspection.sha256, saved_setup.revision, capacity_attempt,
                                state=outcome, notice=capacity_feed_notice or "")
                        except (ValueError, OSError, RenderBusy):
                            capacity_feed_notice = ((capacity_feed_notice + " ") if capacity_feed_notice else "") + (
                                "The capacity outcome could not be recorded in the saved review; "
                                "its status may remain pending. Check the reusable capacity before continuing.")
                    else:
                        commit_import()
                # Capital defaults remain committed only after the report and
                # immutable original have a durable receipt.  Capacity uses
                # the first-fill flow above; invoking the older promotion in
                # addition to it would create a second competing source path.
                if analysis.site_relation in ("same", "subset"):
                    try:
                        from app.monthly_report_reference_visuals import remember_reference
                        remember_reference(source_draft, source_sha=inspection.sha256)
                    except (ValueError, OSError, library.RevisionConflict) as exc:
                        st.session_state[prefix + "_reference_defaults_notice"] = (
                            "The reference report was saved, but its contract artwork candidates were not recorded: "
                            + str(exc) + " The original and its picture reviews remain in this report.")
                    try:
                        from app.monthly_report_capital_master import load_capital_master
                        from app.monthly_report_capital_ui import persist_reference_capital
                        capital = load_capital_master(profile.contract)
                        persist_reference_capital(source_draft, source_sha=inspection.sha256,
                                                  expected_revision=capital.revision)
                    except (ValueError, OSError, library.RevisionConflict) as exc:
                        prior_notice = st.session_state.get(prefix + "_reference_defaults_notice", "")
                        st.session_state[prefix + "_reference_defaults_notice"] = (prior_notice + " " if prior_notice else "") + (
                            "The reference report was saved, but its Capital Renewal defaults were not changed: "
                            + str(exc) + " Reopen the saved original and retry after reviewing the current contract version.")
                    try:
                        from app.monthly_report_workflow_standards import persist_reference_workflows
                        from app.monthly_report_start_import import automatic_workflow_selection
                        automatic_slots, workflow_period = automatic_workflow_selection(
                            path, inspection, tuple(plans.values()), profile, period, source_view, verify=True)
                        persist_reference_workflows(source_draft, assets, source_sha=inspection.sha256,
                                                    source_period=workflow_period, automatic_slots=automatic_slots)
                    except (ValueError, OSError, library.RevisionConflict) as exc:
                        prior_notice = st.session_state.get(prefix + "_reference_defaults_notice", "")
                        st.session_state[prefix + "_reference_defaults_notice"] = (prior_notice + " " if prior_notice else "") + (
                            "The reference report was saved, but its outage procedure defaults were not changed: "
                            + str(exc) + " Reopen the saved original and retry after reviewing the current contract version.")
                if capacity_feed_notice:
                    # st.rerun() below discards a transient st.info, which would
                    # hide genuine capacity loss. Carry the notice to the
                    # post-save render, which shows it once as a warning.
                    st.session_state["report_capacity_feed_notice"] = capacity_feed_notice
                if left_behind_notice:
                    # Same one-shot carry as the capacity notice: the import's
                    # left-behind cover choice is part of the saved result and
                    # must survive the post-Continue rerun to stay visible.
                    st.session_state["report_cover_left_behind_notice"] = left_behind_notice
                decisions.clear()
                st.session_state[incarnation_key] = uuid4().hex
                st.session_state["report_resume_import"] = (contract, profile.key, period.key)
                st.session_state["report_setup_done"] = profile.key
                # Only durable success retires this exact source-review task.
                # Keep the receipt scoped to report/sites/month so its still
                # mounted uploader cannot immediately recreate unsaved review.
                # Failures retain the original staged source and every choice.
                if st.session_state.get(prefix + "_stage") is staged:
                    st.session_state.pop(prefix + "_stage", None)
                    if st.session_state.get("report_entry_stage") is staged:
                        st.session_state.pop("report_entry_stage", None)
                        st.session_state["report_entry_committed_digest"] = inspection.sha256
                        from app.monthly_report_entry_upload import retire_committed_pending
                        retire_committed_pending(inspection.sha256, staged[1])
                        # This one temporary original can have been reviewed
                        # against more than one proposed site selection. Never
                        # leave a second review pointing to cleaned-up bytes.
                        for review_key in tuple(st.session_state):
                            if (review_key.startswith("report_setup_")
                                    and review_key.endswith("_stage")
                                    and st.session_state[review_key] is staged):
                                st.session_state.pop(review_key, None)
                    st.session_state.pop(original_token_key, None)
                    if staged[0]:
                        st.session_state[prefix + "_committed_upload_digest"] = inspection.sha256
                        staged[0].cleanup()
            st.rerun()
        except (ValueError, OSError) as exc:
            decisions.clear()
            st.session_state[incarnation_key] = uuid4().hex
            st.error(str(exc))
    return True
