"""Plain-language contract cards, site checkboxes and first-report choices."""

from dataclasses import replace
import re

import streamlit as st

from app import monthly_report_library as library
from app.monthly_report_directory_ui import contract_choices
from app.monthly_report_editor import _key, _signature
from app.monthly_report_model import Facility, ReportProfile
from app.monthly_report_ui_text import literal
from app.monthly_report_section_ui import _site_options
from app.monthly_report_setup import native_index
from app.monthly_report_start import membership_key, matching_profiles, report_key, design_seed, save_design_start, recommended_designs


def _logo(contract, state, images, *, unavailable=None):
    from app.monthly_report_branding import find_logo, read_logo, card_image, LogoArtworkError
    logo = find_logo(contract, state=state) if state else None
    if logo:
        if logo.asset not in images:
            try:
                images[logo.asset] = card_image(read_logo(logo))
            except LogoArtworkError:
                # This is a screen-only fallback. Never replace the stored
                # image or suppress an error when it is needed for a report.
                images[logo.asset] = None
        if images[logo.asset] is None and unavailable is not None:
            unavailable.add(contract)
        return images[logo.asset]
    for profile in library.list_profiles(contract):
        state = library.load_profile(contract, profile.key)
        block = state.block("client_logo")
        if block and block.asset_hashes:
            from app.monthly_report_docx import normalize_report_image
            ref = block.asset_hashes[0]
            return card_image(normalize_report_image(library.read_asset(contract, profile.key, ref), "." + ref.rsplit(".", 1)[-1], line_art=True, frame=(2, .75), dpi=96).data)
    return None


def _contract_label(code, branding):
    """Use only the contract title from an approved, exact contract logo map."""
    title = (branding.title.strip() if branding else "") or code
    return title


def _fallback_initials(title):
    letters = [word[0].upper() for word in re.findall(r"[A-Za-z0-9]+", title)]
    return "".join(letters[:3]) or "—"


def _contract_tile(title):
    # UI-only placeholder. It never substitutes a fabricated image in DOCX.
    label = _fallback_initials(title)
    st.markdown(
        '<div aria-label="Contract initials" style="width:8.5rem;height:3.5rem;'
        'background:var(--enfra-stage-background,#e9efed);border:1px solid var(--enfra-stage-border,#c3d1cc);border-radius:.35rem;'
        'display:flex;align-items:center;justify-content:center;'
        'font-weight:700;letter-spacing:.08em;color:var(--enfra-stage-text,#174237)">' + label + '</div>',
        unsafe_allow_html=True,
    )


def _unavailable_logo_notice(unavailable):
    if unavailable:
        from app.monthly_report_admin_ui import admin_url
        st.warning("A saved contract logo could not be read. Contract selection is still available; saved logos and reports were not changed.")
        st.link_button("Review shared logos", admin_url("logos"), on_click="ignore")


def choose_contract(last_contract, field):
    from app.monthly_report_branding import find_logo, load_branding
    state, images = load_branding(), {}
    unavailable = set()
    names = contract_choices()
    current_key = field("report_contract", last_contract if last_contract in names else "")
    current = st.session_state[current_key]
    # One slot holds either the selected-contract header or the card grid.
    # A card click or Change click swaps the slot's contents in this same
    # pass, so opening a report no longer costs a second full script run
    # just to redraw this choice. Widgets render once: the swap only ever
    # replaces elements whose keys differ from the incoming ones.
    slot = st.empty()

    def render_selected(contract):
        selected_logo = find_logo(contract, state=state) if state else None
        selected_title = _contract_label(contract, selected_logo)
        logo = _logo(contract, state, images, unavailable=unavailable)
        if logo:
            picture, identity, action = st.columns((1, 5, 2), vertical_alignment="center")
            picture.image(logo, width=80)
        else:
            identity, action = st.columns((6, 2), vertical_alignment="center")
        with identity:
            st.subheader(literal(selected_title), anchor=False)
            if selected_title.casefold() != contract.casefold():
                st.caption("Account code: " + literal(contract))
        return action.button("Change contract", key="report_change_contract_button", width="stretch")

    def render_cards():
        st.subheader("Choose your contract")
        query = st.text_input("Find a contract", key=field("report_contract_search", ""), placeholder="Type part of the contract name")
        cards = [(name, _contract_label(name, find_logo(name, state=state) if state else None))
                 for name in names]
        visible = [(code, title) for code, title in cards
                   if query.casefold() in (code + " " + title).casefold()]
        if not visible:
            st.info("No matching contract. Try another name or add one through the contract directory.")
            from app.monthly_report_admin_ui import admin_url
            st.link_button("Open contract directory", admin_url("directory"))
        for offset in range(0, len(visible), 3):
            for column, (name, title) in zip(st.columns(3), visible[offset:offset+3]):
                with column, st.container(border=True):
                    logo = _logo(name, state, images, unavailable=unavailable)
                    if logo:
                        st.image(logo, width=160)
                    else:
                        _contract_tile(title)
                    if title.casefold() != name.casefold():
                        st.caption("Account code: " + literal(name))
                    # Exact source code is the selection identity. The approved
                    # full client title is the primary visual label and searchable.
                    if st.button(literal(title), key="report_contract_card_" + _signature(name), width="stretch"):
                        return name
        return None

    if current and not st.session_state.get("report_change_contract", False):
        with slot.container():
            change = render_selected(current)
        if not change:
            _unavailable_logo_notice(unavailable)
            return current
        st.session_state["report_change_contract"] = True
        slot.empty()
    with slot.container():
        chosen = render_cards()
    if chosen is None:
        _unavailable_logo_notice(unavailable)
        return None
    st.session_state[current_key] = chosen
    st.session_state["report_change_contract"] = False
    slot.empty()
    with slot.container():
        render_selected(chosen)
    _unavailable_logo_notice(unavailable)
    return chosen


def site_choices(contract, profiles):
    # Existing explicit profile identities take priority over catalog spelling.
    # Alias overlap never silently merges membership: require unique matches.
    known = {}
    for profile in profiles:
        for f in profile.facilities:
            known.setdefault(f.key, f)
    for f in _site_options(contract):
        matches = [v for v in known.values() if {n.casefold() for n in (v.title, *v.aliases)} & {n.casefold() for n in (f.title, *f.aliases)}]
        if not matches:
            known.setdefault(f.key, f)
    return tuple(known.values())


def identity_summary(profile):
    """One literal site/scope caption for the stable contract/month strip."""
    facilities = profile.facilities
    label = "Site: " if len(facilities) == 1 else "Sites: "
    sites = label + "; ".join(literal(site.title) for site in facilities)
    ordinary_title = facilities[0].title if len(facilities) == 1 else " / ".join(site.title for site in facilities)
    name = literal(profile.title) + " · " if profile.title != ordinary_title else ""
    scope = {"individual": "", "multi_site": "Combined report · ", "regional": "Regional report · "}[profile.scope_type]
    return name + scope + sites


def derive_suggested_sites(*, previous_profile=None, entry_sites=(), stored_sites=(), selected_sites=None):
    """Site keys suggested from previous reports plus an uploaded reference report.

    Order-preserving union: the previous report's sites first, then the
    uploaded file's detected sites, then any already-staged upload's sites.
    Suggestions only: the operator still corrects before saving, and a
    remembered profile still wins as the seed inside select_sites.

    The previous report only completes a set the operator has started: when
    selected_sites is given, its sites are suggested only if the operator
    has already selected at least one of them. A previous report the
    operator has not touched never injects its sites into a new selection.
    Entry and stored sites come from the operator's own upload, so they are
    always suggested.
    """
    previous_sites = tuple(f.key for f in previous_profile.facilities) if previous_profile is not None else ()
    if selected_sites is not None and not set(previous_sites) & set(selected_sites):
        previous_sites = ()
    return tuple(dict.fromkeys((*previous_sites, *entry_sites, *stored_sites)))


def select_sites(contract, profiles, remembered, field, completed=None, *, render_details_action=None,
                 suggested_sites=(), source_digest=""):
    options = site_choices(contract, profiles)
    prefix = "report_sites_" + _key(contract)
    # The exact obsolete review identity never appears in site selection. This
    # only filters presentation; profiles, source identity, originals and
    # snapshot history stay intact.
    from app.contracts import RRH_CONTRACT
    options = tuple(site for site in options
                    if not (contract == RRH_CONTRACT
                            and site.key == "rrh-tester-ux-review-2026-10-09"))
    if completed:
        st.session_state[prefix + "_new_site"] = ""
    seed = next((p for p in profiles if p.key == (completed or remembered)), None)
    selected = []
    suggested = set(suggested_sites) if not seed else set()
    # A changed uploaded source must not inherit a prior file's site checkbox
    # choices. Users can still correct each suggestion before it is saved.
    source_suffix = "_source_" + source_digest[:16] if source_digest and not seed else ""
    # Native width="stretch" expands the Streamlit row, but NOT its associated
    # clickable <label> (observed 968px row vs 236px label in both engines).
    # Extend that SAME semantic label, not a second click handler or duplicated
    # checkbox. All pointer, touch, label and keyboard paths retain one input.
    # Scope styling to this specific container; no other report/PO toggles.
    with st.container(key="monthly_native_site_choices"):
        st.html("""
        <style>
        .st-key-monthly_native_site_choices [data-testid="stCheckbox"] label:has(input[type="checkbox"]) {
            box-sizing: border-box;
            width: 100% !important;
            min-height: 44px;
            display: flex;
            align-items: center;
            cursor: pointer;
        }
        .st-key-monthly_native_site_choices [data-testid="stCheckbox"] label:has(input[type="checkbox"]):focus-within {
            outline: 2px solid currentColor;
            outline-offset: 2px;
        }
        </style>
        """)
        for f in options:
            key = field(prefix + "_" + f.key + source_suffix,
                        bool((seed and f.key in membership_key(seed.facilities)) or f.key in suggested))
            if completed:
                st.session_state[key] = bool(seed and f.key in membership_key(seed.facilities))
            detail = "Include this site in the report." + (" Also known as: " + "; ".join(f.aliases) if f.aliases else "")
            if st.checkbox(literal(f.title), key=key, value=bool(st.session_state[key]), help=literal(detail), width="stretch"):
                selected.append(f)
    selection_notice = st.empty()
    with st.expander("More report details"):
        custom_key = field(prefix + "_new_site", "")
        custom = st.text_input("Site name", value=st.session_state[custom_key], key=custom_key, help="Use a semicolon between names when adding several actual sites.")
        for name in custom.split(";"):
            if name.strip():
                try:
                    selected.append(Facility(_key(name.strip()), name.strip()))
                except ValueError:
                    selection_notice.warning("Give each new site a name containing letters or numbers.")
                    return None, None
        facilities = tuple(selected)
        if not facilities:
            selection_notice.info("Select at least one site to continue.")
            return None, None
        # Reject duplicate actual sites before per-site alias widgets exist.
        try:
            ReportProfile(contract, "selection", "Selected sites", facilities,
                          "individual" if len(facilities) == 1 else "multi_site")
        except ValueError:
            selection_notice.warning("A site or alternate name was included more than once. Keep one checkbox/name per actual site. Remove any duplicate from Site name above to continue.")
            return None, None
        amended = []
        for f in facilities:
            alias_key = field(prefix + "_aliases_" + f.key, "; ".join(f.aliases))
            aliases = st.text_input("Other names for " + literal(f.title), value=st.session_state[alias_key], key=alias_key)
            amended.append(replace(f, aliases=tuple(v.strip() for v in aliases.split(";") if v.strip())))
        facilities = tuple(amended)
        matches = matching_profiles(profiles, facilities)
        existing = next((p for p in matches if p.key == remembered), matches[0] if matches else None)
        if len(matches) > 1:
            match_keys, match_key = [p.key for p in matches], prefix + "_matches_" + _signature(membership_key(facilities))
            selected_key = st.radio("Saved designs for these same sites", match_keys, format_func=lambda key: literal(next(p.title for p in matches if p.key == key)),
                                    index=native_index(match_keys, match_key), key=match_key)
            existing = next(p for p in matches if p.key == selected_key)
        identity = _signature(membership_key(facilities))
        title = (existing.title if existing else facilities[0].title) if len(facilities) == 1 else " / ".join(f.title for f in facilities)
        scope = "individual"
        if len(facilities) > 1:
            group_key = field(prefix + "_group_" + identity, existing.title if existing else "")
            label = st.text_input("Name for this group (optional)", value=st.session_state[group_key], key=group_key, placeholder="For example: Western Region")
            title = label.strip() or title
            region_key = field(prefix + "_region_" + identity, bool(existing and existing.scope_type == "regional"))
            regional = st.checkbox("This is a regional report", value=bool(st.session_state[region_key]), key=region_key)
            scope = "regional" if regional else "multi_site"
        try:
            candidate = replace(existing, title=title, facilities=facilities, scope_type=scope) if existing else ReportProfile(contract, report_key(facilities), title, facilities, scope)
        except ValueError:
            selection_notice.warning("A site or alternate name was included more than once. Keep one checkbox/name per actual site.")
            return None, None
        if render_details_action is not None:
            render_details_action(candidate, existing)
    return candidate, existing


def starting_choice(profile, profiles, period, prepared, field, *,
                    entry_upload=None, entry_stage=None, entry_active=False, setup_nav=None, copilot_prompt=None):
    from app.monthly_report_paged_editor import render_setup_navigation
    from app.monthly_report_section_ui import render_section_setup
    if render_section_setup(profile.contract, period, prepared, field, identity=profile,
                            entry_upload=entry_upload, entry_stage=entry_stage,
                            entry_active=entry_active):
        render_setup_navigation(setup_nav, ready=False, help="Finish the starting report step below.")
        return
    if setup_nav is not None:
        # The one-page-per-section setup also takes supporting files and
        # Copilot's answer (monthly_report_setup_intake). Paging off keeps the
        # earlier setup screen unchanged.
        from app import monthly_report_setup_intake as setup_intake
        setup_intake.render(profile, period, copilot_prompt)
    available = recommended_designs(profile, profiles, period)
    choices = (["Use another report from this contract"] if available else []) + ["Use the general ENFRA monthly report template"]
    from app.monthly_report_designs import master_state
    master = master_state()
    if master.get("default"):
        selected = "Use the general ENFRA monthly report template"
        st.caption("No starting report is needed. ENFRA master design version " + str(master["revision"]) + " is applied automatically.")
    elif len(choices) == 1:
        # When no saved design exists, there is nothing to choose between.
        # Show attribution and Start immediately; retain real design choices.
        selected = choices[0]
        st.caption("ENFRA template selected. Enter your name to start.")
    else:
        choice_key = field("report_start_choice_" + profile.key, "")
        selected = st.session_state[choice_key]
        st.caption("No report file? Start from a saved contract design or the standard template.")
        for column, choice in zip(st.columns(len(choices)), choices):
            label = "Use a contract report" if choice.startswith("Use another") else "Use ENFRA template"
            if column.button(label, key="report_start_card_" + _key(choice) + "_" + profile.key,
                             type="primary" if selected == choice else "secondary", width="stretch"):
                st.session_state[choice_key] = choice
                st.rerun()
    if selected not in choices:
        render_setup_navigation(setup_nav, ready=False, help="Choose how to start this report.")
        return
    source = None
    if selected.startswith("Use another"):
        st.caption("Suggested order: shared sites first, then the same report scope, then the most recent saved month. This copies the design; it does not add sites to your report.")
        if len(available) == 1:
            st.write("Starting design: " + literal(available[0].title))
            source = library.load_profile(profile.contract, available[0].key)
        else:
            key = st.radio("Report design to reuse", [p.key for p in available], format_func=lambda k: literal(next(p.title for p in available if p.key == k)), key="report_start_from_" + profile.key)
            source = library.load_profile(profile.contract, key)
        st.caption("Reuses the section layout, table headings and saved contract logos. You’ll supply this site's org chart, contacts, photos and current work.")
    else:
        st.caption("The available ENFRA and client logos are filled in. Check your org chart, contacts and site information; the tool remembers the design for next time.")
    st.caption("All report sections are included. Add the information available now and continue unfinished sections later. "
               + ("Next step: check your name, then press Next to open the report." if setup_nav is not None
                  else "Next step: enter your name, then press Start this report."))
    actor = st.text_input("Your name", key=field("report_start_actor_" + profile.key, prepared))
    pending_key = "report_start_pending_" + profile.key
    ready = bool(actor.strip()) and not st.session_state.get(pending_key, False)
    if setup_nav is not None:
        # Setup is the editor's first page: Next (top or bottom) starts the
        # report and opens its Cover, so there is no separate Start step.
        top = render_setup_navigation(setup_nav, ready=ready,
                                      help="Start this report and open its Cover." if ready else "Enter your name.")
        bottom = st.button("Next", key="report_start_save_" + profile.key, disabled=not ready, type="primary",
                           help="Start this report and open its Cover.")
        start = top or bottom
    else:
        start = st.button("Start this report", key="report_start_save_" + profile.key,
                          disabled=not ready, type="primary")
    if start:
        st.session_state[pending_key] = True
        try:
            with st.spinner("Preparing this report for your selected sites…"):
                draft, assets = design_seed(profile, period, actor, source)
                save_design_start(draft, assets, actor=actor, confirmed=True)
            st.session_state["report_setup_done"] = profile.key
            st.session_state["report_start_at_site_information"] = profile.key
            st.session_state["report_resume_import"] = (profile.contract, profile.key, period.key)
            st.rerun()
        except (ValueError, OSError) as exc:
            st.error(literal(exc))
        finally:
            st.session_state.pop(pending_key, None)
