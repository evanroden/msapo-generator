"""Decide what to keep beside its picture, without disconnected image selectors."""

from dataclasses import replace

import streamlit as st

from app.monthly_report_content_policy import contains_price, page_status
from app.monthly_report_import import read_import_image
from app.monthly_report_sections import small_artwork
from app.monthly_report_content_kind import image_review_caption, image_replacement_guidance
from app.monthly_report_picture_accessibility import review_image


def _turn_page(key, delta, last):
    st.session_state[key] = min(last, max(0, st.session_state.get(key, 0) + delta))


def _choose_role(identity, key, choices, plan, prefix, single):
    """Selecting a single-use role replaces its previous choice in one action."""
    slot = st.session_state[key]
    if slot in single:
        for other, value in list(choices.items()):
            if other != identity and value == slot:
                choices[other] = ""
                other_key = prefix + "_role_" + other
                if other_key in st.session_state:
                    st.session_state[other_key] = ""
    choices[identity] = slot
    plan["picture_roles"] = dict(choices)


def picture_options(section, *, allow_branding=True):
    if section == "cover":
        return {"": "Leave out", "cover_photo": "Use as cover photo",
                **({"client_logo": "Use as client logo", "brand_logo": "Use as ENFRA logo"} if allow_branding else {})}
    choices = {"": "Leave out"}
    if section == "organization":
        choices.update(org_chart="Keep as organization chart",
                       business_hours_workflow="Keep as daytime outage procedure",
                       after_hours_workflow="Keep as after-hours outage procedure",
                       contact_matrix="Keep as contact list")
    else:
        choices["keep"] = "Keep in this section"
    if section != "other":
        choices["divider_" + section] = "Use behind this section’s title"
    return choices


def _cover_choice(key, omitted_key, identity):
    # Native callbacks run before the next render. Updating after the gallery
    # loop left its old Selected/Choose controls visible for one extra event.
    st.session_state[key] = identity
    st.session_state[omitted_key] = not bool(identity)
    # Only a deliberate click is an explicit cover choice; the preselected
    # guess is not. The keep-saved default reads this flag.
    st.session_state[key + "_explicit"] = True


def review_cover_gallery(images, path, prefix, old, plan):
    """One clickable photo gallery; no per-image radio or mandatory selection.

    A largest, plausible source cover photograph is preselected, but the
    operator can choose any other candidate or leave the cover photograph
    blank. Shared ENFRA/client logos do not belong in this decision.
    """
    from app.monthly_report_start_import import cover_photo_candidates, suggested_cover_photo
    candidates = cover_photo_candidates(images)
    if not candidates:
        return
    from app.monthly_report_content_policy import contains_price
    ids = {item.id for item in candidates}
    key = prefix + "_cover_photo_choice"
    omitted_key = prefix + "_cover_photo_action"
    previous = old.get("cover_picture_id", None)
    prior = next((i for i, slot in old.get("destinations", {}).items()
                  if slot == "cover_photo" and i in ids), None)
    guess = suggested_cover_photo(candidates)
    default = (previous if previous in ids or previous == "" else
               prior if prior else guess.id if guess else "")
    omitted = st.session_state.pop(omitted_key, bool(old.get("cover_photo_omitted")))
    if omitted:
        default = ""
    if key not in st.session_state or st.session_state[key] not in (ids | {""}):
        st.session_state[key] = default
        st.session_state.pop(key + "_explicit", None)
    selected = st.session_state[key]
    if omitted:
        selected = ""
    st.markdown("**Cover photograph**")
    st.caption("The most likely cover photo is selected when its placement and size identify it. Choose another picture or leave it blank.")
    visible = set()
    columns = st.columns(2, gap="medium")
    for index, item in enumerate(candidates, 1):
        with columns[(index - 1) % 2]:
            with st.container(border=True):
                st.caption(f"Picture {index}")
                try:
                    preview = read_import_image(path, item, preview=True)
                    review_image(preview.data, width="stretch",
                                 caption=image_review_caption(item, index, "cover"),
                                 key=prefix + "_cover_" + item.id)
                    visible.add(item.id)
                except (ValueError, OSError):
                    st.caption("This preview could not be displayed. Your selected photo is unchanged; "
                               "its original will still be checked before import." if item.id == selected else
                               "This preview could not be displayed. Retry before choosing this picture.")
                if contains_price(item.text):
                    st.warning("This picture's caption mentions pricing and cannot be used as a cover photo.")
                    continue
                if item.id not in visible:
                    continue
                if item.id == selected:
                    st.success("This is the cover photo")
                else:
                    st.button(f"Use picture {index} as the cover photo", key=prefix + "_choose_cover_" + item.id,
                              width="stretch", on_click=_cover_choice,
                              args=(key, omitted_key, item.id))
    st.button("No cover photograph", key=prefix + "_omit_cover",
              type="secondary", width="stretch", on_click=_cover_choice,
              args=(key, omitted_key, ""))
    # A failed thumbnail is not an omission decision. Keep an existing valid
    # source identity; the import builder still reads and validates its original.
    # Priced and stale selections remain excluded. Unpreviewed alternatives
    # have no Choose button, so this does not authorize a new unseen selection.
    chosen = next((item for item in candidates if item.id == selected
                   and not contains_price(item.text)), None)
    destinations = {identity: slot for identity, slot in plan.get("destinations", {}).items()
                    if identity not in ids}
    selected_ids = [identity for identity in plan.get("selected", ()) if identity not in ids]
    if chosen:
        selected_ids.append(chosen.id)
        destinations[chosen.id] = "cover_photo"
    plan["selected"] = selected_ids
    plan["destinations"] = destinations
    plan["cover_picture_id"] = chosen.id if chosen else ""
    plan["cover_photo_omitted"] = bool(omitted and not chosen)
    plan["cover_photo_source_ids"] = tuple(item.id for item in candidates)
    plan["picture_roles"] = {identity: "cover_photo" if chosen and identity == chosen.id else ""
                             for identity in ids}
    plan["picture_choices"] = [chosen.id] if chosen else []
    plan["cover_choice_explicit"] = bool(st.session_state.get(key + "_explicit"))


def review_title(title, owner, prefix, field, old, plan, blocking, *, editing):
    """The title prints with its picture or table, so it is corrected there."""
    if title is None:
        return
    text = old.get("texts", {}).get(title.id, title.text)
    if editing:
        text = st.text_input(f"Title printed with this {owner}", key=field(prefix + "_title_" + title.id, text))
        if contains_price(text):
            blocking.append(f"Remove the pricing from this {owner}'s title before including it.")
    elif owner == "table":
        st.text(text)
    plan["texts"][title.id] = text


def review_pictures(images, section, path, prefix, scope, field, old, plan, blocking, *, allow_branding=True,
                    titles=None, editing=False):
    if not images:
        return
    if section == "cover":
        review_cover_gallery(images, path, prefix, old, plan)
        return
    options = picture_options(section, allow_branding=allow_branding)
    # Placeholder radio value for a picture whose default role was already
    # taken: it must be deliberately resolved, and it blocks approval below.
    PENDING = "pending_review"
    from app.monthly_report_model import known_sections
    from app.monthly_report_sections import default_slot
    from app.monthly_report_setup import MONTHLY_CARRYOVER_BLOCKS
    from app.monthly_report_visual_preservation import VISUAL_SLOTS
    known_blocks = {b.key for s in known_sections() for b in s.blocks}

    def monthly_picture(item):
        if item.suggested_slot.startswith("divider_"):
            return False
        if item.suggested_slot in known_blocks:
            resolved = item.suggested_slot
        elif section in {s.key for s in known_sections()}:
            resolved = VISUAL_SLOTS.get(section) or default_slot(section)
        else:
            return False
        return resolved in MONTHLY_CARRYOVER_BLOCKS

    # A full-page picture slot (org chart, each workflow, contact matrix)
    # holds one picture; two choices there would print on the same page.
    single = {"cover_photo", "client_logo", "brand_logo", "divider_" + section} | {
        block.key for spec in known_sections() if spec.key == section
        for block in spec.blocks if block.type == "image_page"}
    # Choices are copied into the section plan before widgets disappear on a
    # page change. A new widget is restored from this durable session plan.
    choices = {}
    restored = {}
    for item in images:
        previous = old.get("destinations", {}).get(item.id)
        is_restored = False
        if "picture_roles" in old:
            selected = old["picture_roles"].get(item.id, "")
            is_restored = True
        elif item.id in old.get("ambiguous_workflow_pictures", ()):
            # An ambiguous outage caption is not an unlabeled org chart.
            # Require a deliberate role or omission before approval.
            selected = PENDING
        elif "picture_choices" in old and item.id not in old["picture_choices"]:
            selected = ""
        elif previous and item.id in old.get("selected", ()):
            # A seeded destination alone is not a human choice; only a
            # picture the plan actually selected restores its role.
            selected = previous
            is_restored = True
        elif small_artwork(item):
            selected = ""
        elif monthly_picture(item):
            # Monthly pictures (progress photos, vendor report pages) start
            # fresh and are never carried into the new report.
            selected = ""
        elif item.suggested_slot in options and (item.suggested_slot not in single or
                sum(i.suggested_slot == item.suggested_slot for i in images) == 1):
            selected = item.suggested_slot
        else:
            selected = "" if section == "cover" else "org_chart" if section == "organization" else "keep"
        if monthly_picture(item):
            # Hard rule: no restored role can make monthly content populate.
            selected = ""
            is_restored = False
            if item.id not in plan.setdefault("monthly_not_carried", []):
                plan["monthly_not_carried"].append(item.id)
        restored[item.id] = is_restored
        choices[item.id] = selected if (selected in options or selected == PENDING) else ""
    # Defaults never violate the one-picture-per-page rule: the best picture
    # keeps each single-use role. A displaced picture starts as an explicit
    # not-reviewed-yet placeholder, never as a silent "Leave out": the section
    # stays blocked below until every picture gets a deliberate role or a
    # deliberate exclusion. A duplicate that comes from a saved version keeps
    # both saved choices visible instead; the blocking validation then asks
    # the reviewer to choose just one picture.
    used_single = {}
    for item in images:
        chosen = choices[item.id]
        if chosen not in single:
            continue
        keeper = used_single.get(chosen)
        if keeper is None:
            used_single[chosen] = item.id
        elif restored.get(item.id) and restored.get(keeper):
            continue
        elif restored.get(item.id):
            choices[keeper] = PENDING
            used_single[chosen] = item.id
        else:
            choices[item.id] = PENDING
    st.write("Pictures found in your report")
    st.caption(image_replacement_guidance(section))
    if any(monthly_picture(item) for item in images):
        st.caption("Monthly pictures start fresh and are not carried into the new report; add this month's pictures in This month’s work after setup.")
    if section == "cover":
        st.caption("Choose one cover photo. Choosing another replaces your earlier choice." if not allow_branding else
                   "Choose one cover photo and the logos you want. Choosing another picture for the same role replaces your earlier choice.")
    page_key = prefix + "_picture_page"
    last = (len(images) - 1) // 4
    page = min(st.session_state.get(page_key, 0), last)
    if last:
        left, middle, right = st.columns([1, 2, 1])
        left.button("Previous pictures", key=page_key + "_prev", disabled=page == 0,
                    on_click=_turn_page, args=(page_key, -1, last))
        right.button("Next pictures", key=page_key + "_next", disabled=page == last,
                     on_click=_turn_page, args=(page_key, 1, last))
        middle.caption(f"Pictures {page * 4 + 1}–{min(page * 4 + 4, len(images))} of {len(images)}")
    st.session_state[page_key] = page
    for index, item in enumerate(images[page * 4:page * 4 + 4], page * 4 + 1):
        with st.container(border=True):
            st.caption(f"Picture {index}")
            title = titles.captions.get(item.id, (None,))[0] if titles else None
            named = (item if title is None or item.text.strip() else
                     replace(item, text=old.get("texts", {}).get(title.id, title.text)))
            try:
                preview = read_import_image(path, item, preview=True)
                review_image(preview.data, width=min(preview.width, 650),
                             caption=image_review_caption(named, index, section),
                             key=prefix + "_" + item.id)
            except (ValueError, OSError):
                st.warning("This picture could not be displayed. Check it in the original report before including it.")
                if choices[item.id]:
                    blocking.append(f"Picture {index} could not be displayed. Leave it out or supply a clear replacement.")
            if monthly_picture(item):
                # No populate choice exists for monthly pictures; the
                # preview above is reference only.
                choices[item.id] = ""
                st.caption("Monthly picture — starts fresh, not carried into the new report.")
                continue
            role_key = field(prefix + "_role_" + item.id, choices[item.id])
            radio_options = list(options)
            if st.session_state[role_key] == PENDING:
                radio_options.append(PENDING)
            choices[item.id] = st.radio("Use this picture", radio_options,
                format_func=lambda value: options.get(value, "Not reviewed yet"),
                key=role_key, horizontal=True, on_change=_choose_role,
                args=(item.id, role_key, choices, plan, prefix, single))
            if titles:
                review_title(titles.caption(item.id, choices[item.id]), "picture", prefix, field, old, plan, blocking,
                             editing=editing)
            with st.expander("Help me check the date or read small text"):
                st.caption("Use this only when you need help reading a scanned page. Compare the result with the picture; automatic reading can miss details.")
                from app.monthly_report_setup_ui import _image_review
                notes = _image_review(path, item, prefix + "_" + item.id, field, scope, compact=True)
                if notes:
                    plan["image_notes"][item.image_part] = notes
    plan["picture_roles"] = choices
    plan["picture_choices"] = [identity for identity, slot in choices.items() if slot]
    for index, item in enumerate(images, 1):
        slot = choices[item.id]
        if slot == PENDING:
            blocking.append(f"Choose where picture {index} belongs, or leave it out.")
            continue
        if not slot:
            continue
        plan["selected"].append(item.id)
        if slot != "keep":
            plan["destinations"][item.id] = slot
        notes = plan["image_notes"].get(item.image_part, "")
        kind, reason = page_status(notes, unreadable=not notes.strip())
        if kind in ("pricing", "legal", "blank", "signature"):
            blocking.append(f"Leave out picture {index}: {reason}")
    for slot in single:
        if list(choices.values()).count(slot) > 1:
            blocking.append("Choose just one picture for: " + options.get(slot, slot) + ".")


def caption_thumbnail(raw):
    """Bounded, white-backed contain preview matching progress-photo output.

    Use the existing print-image decoder and EXIF orientation rules. The
    original bytes remain untouched; this is only a low-resolution UI view.
    """
    from io import BytesIO

    from PIL import Image, ImageOps

    from app.image_open import open_image
    from app.ocr import _MAX_PIXELS_PER_FRAME

    if not isinstance(raw, bytes) or not raw:
        raise ValueError("Photo preview has no image bytes.")
    with open_image(BytesIO(raw), formats=("JPEG", "PNG")) as source:
        if not 0 < source.width * source.height <= _MAX_PIXELS_PER_FRAME:
            raise ValueError("Photo exceeds the safe preview pixel limit.")
        image = ImageOps.exif_transpose(source)
        image.thumbnail((288, 192), Image.Resampling.LANCZOS)
        rgba = image.convert("RGBA")
        frame = Image.new("RGB", (288, 192), "white")
        frame.paste(rgba, ((288 - rgba.width) // 2, (192 - rgba.height) // 2), rgba)
        output = BytesIO()
        frame.save(output, format="PNG")
        return output.getvalue()
