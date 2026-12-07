"""Optional, reviewed directory administration and report-scoped contact updates."""

from collections import Counter
from dataclasses import asdict, replace
import re

import streamlit as st

from app import contracts, monthly_report_directory as directory, monthly_report_library as library
from app.monthly_report_editor import _grid, _signature
from app.monthly_report_ui_text import literal
from app.monthly_report_upload_limits import uploader_limit_mib


def contract_choices():
    # The synthetic test workspace cannot select a live catalog contract.
    # Only explicitly installed QA directory identities are offered.
    from app.monthly_report_testing import scope
    unavailable = []
    saved = directory.directory_contracts(unavailable=unavailable)
    _directory_warning(unavailable)
    if scope() is not None:
        return list(saved)
    # The catalog's display spelling wins; case/spacing variants are one choice.
    # A legacy saved name must not create duplicate landing-page button IDs.
    choices = {}
    for name in (*contracts.contract_names(), *saved):
        identity = " ".join(name.casefold().split())
        choices.setdefault(identity, name)
    return list(choices.values())


def _directory_warning(unavailable, *, details=False):
    if not unavailable:
        return
    st.warning(f"{len(unavailable)} saved contact director{'y' if len(unavailable) == 1 else 'ies'} could not be read. "
               "Other saved directories remain available. Unreadable records and their history were kept unchanged.")
    if details:
        with st.expander("Unavailable directory records"):
            for problem in unavailable:
                st.text(problem.storage_key + ": " + problem.message)
    else:
        from app.monthly_report_admin_ui import admin_url
        st.link_button("Review contract directory", admin_url("directory"))


def _known_sites(contract, state):
    from app.monthly_report_section_ui import _site_options

    saved = {s.key: s for s in state.sites} if state else {}
    for facility in _site_options(contract):
        saved.setdefault(facility.key, directory.DirectorySite(facility.key, facility.title, facility.aliases))
    return tuple(saved.values())


def _norm(value):
    return " ".join(str(value).casefold().split())


def _same_field(field, value, other):
    return directory.same_contact_value(field, value, other)


def _person_matches(contact, other):
    if contact.name.strip() and other.name.strip():
        return _norm(contact.name) == _norm(other.name)
    return (_norm(contact.role) == _norm(other.role)
            and _same_field("phone", contact.phone, other.phone)
            and _same_field("email", contact.email, other.email))


def _match_people(base, current, proposed):
    """(base, current, proposed) triples for one person across three versions."""
    pools = [list(base), list(current)]

    def take(pool, contact):
        for index, candidate in enumerate(pool):
            if _person_matches(contact, candidate):
                return pool.pop(index)
        return None

    triples = []
    for contact in proposed:
        triples.append((take(pools[0], contact), take(pools[1], contact), contact))
    for contact in pools[1]:
        triples.append((take(pools[0], contact), contact, None))
    triples.extend((contact, None, None) for contact in pools[0])
    return triples


def _contact_changed(before, after):
    return any(not _same_field(f, getattr(before, f), getattr(after, f))
               for f in ("role", "name", "phone", "email"))


def _scope_differences(scope, base, current, proposed):
    """Field-level differences: saved since the review began, and proposed."""
    saved, mine, both = [], [], []
    for before, now, want in _match_people(base, current, proposed):
        person = want or now or before
        label = f"{scope} · {person.name or person.role}"
        if before is None:
            if now is not None and want is None:
                saved.append(f"{label} was added")
            elif want is not None and now is None:
                mine.append(f"your review adds {label}")
            elif now is not None and want is not None and _contact_changed(now, want):
                both.append(f"{label} was added with different details")
            continue
        if now is None:
            saved.append(f"{label} was removed")
            continue
        if want is None:
            mine.append(f"your review removes {label}")
            continue
        for field in ("role", "name", "phone", "email"):
            base_v, now_v, want_v = (getattr(c, field) for c in (before, now, want))
            now_changed = not _same_field(field, base_v, now_v)
            want_changed = not _same_field(field, base_v, want_v)
            if now_changed and want_changed and not _same_field(field, now_v, want_v):
                both.append(f"{label}: {field} is now {now_v or '(blank)'}; "
                            f"your review proposed {want_v or '(blank)'}")
            elif now_changed:
                saved.append(f"{label}: {field} is now {now_v or '(blank)'} (was {base_v or '(blank)'})")
            elif want_changed:
                mine.append(f"{label}: {field} would change from {base_v or '(blank)'} "
                            f"to {want_v or '(blank)'}")
    return saved, mine, both


def _directory_differences(base_state, current_state, proposed_sites, proposed_contacts):
    """(saved, mine, both) difference lines between a pinned review and now."""
    base_sites = {s.key: s for s in base_state.sites} if base_state else {}
    current_sites = {s.key: s for s in current_state.sites} if current_state else {}
    proposed_by_key = {s.key: s for s in proposed_sites}
    saved, mine, both = [], [], []
    for key in dict.fromkeys((*current_sites, *proposed_by_key, *base_sites)):
        before, now, want = base_sites.get(key), current_sites.get(key), proposed_by_key.get(key)
        title = (want or now or before).title
        if before is None:
            if now is not None and want is None:
                saved.append(f"Site {title} was added")
                continue
            if want is not None and now is None:
                mine.append(f"your review adds site {title}")
                continue
            # Added on both sides: name where the two versions differ.
            for field, label in (("title", "name"), ("address", "address")):
                now_v, want_v = getattr(now, field), getattr(want, field)
                if _norm(now_v) != _norm(want_v):
                    both.append(f"{title}: {label} is now {now_v or '(blank)'}; "
                                f"your review proposed {want_v or '(blank)'}")
            if now.active != want.active:
                both.append(f"{title}: marked {'active' if now.active else 'inactive'}; "
                            f"your review proposed {'active' if want.active else 'inactive'}")
            lines = _scope_differences(title, (), now.contacts, want.contacts)
            saved.extend(lines[0]); mine.extend(lines[1]); both.extend(lines[2])
            continue
        if now is None:
            saved.append(f"Site {title} was removed")
            continue
        if want is None:
            mine.append(f"your review removes site {title}")
            continue
        for field, label in (("title", "name"), ("address", "address")):
            base_v, now_v, want_v = (getattr(s, field) for s in (before, now, want))
            now_changed, want_changed = _norm(base_v) != _norm(now_v), _norm(base_v) != _norm(want_v)
            if now_changed and want_changed and _norm(now_v) != _norm(want_v):
                both.append(f"{title}: {label} is now {now_v or '(blank)'}; "
                            f"your review proposed {want_v or '(blank)'}")
            elif now_changed:
                saved.append(f"{title}: {label} is now {now_v or '(blank)'} (was {base_v or '(blank)'})")
            elif want_changed:
                mine.append(f"{title}: {label} would change from {base_v or '(blank)'} "
                            f"to {want_v or '(blank)'}")
        if before.active != now.active and before.active == want.active:
            saved.append(f"{title}: marked {'active' if now.active else 'inactive'}")
        elif before.active != want.active and before.active == now.active:
            mine.append(f"{title}: would be marked {'active' if want.active else 'inactive'}")
        elif before.active != now.active and before.active != want.active and now.active != want.active:
            both.append(f"{title}: marked {'active' if now.active else 'inactive'}; "
                        f"your review proposed {'active' if want.active else 'inactive'}")
        lines = _scope_differences(title, before.contacts, now.contacts, want.contacts)
        saved.extend(lines[0]); mine.extend(lines[1]); both.extend(lines[2])
    lines = _scope_differences("Contract-wide contacts",
                               base_state.contract_contacts if base_state else (),
                               current_state.contract_contacts if current_state else (),
                               proposed_contacts)
    saved.extend(lines[0]); mine.extend(lines[1]); both.extend(lines[2])
    return saved, mine, both


def _rebase_contacts(base, current, proposed):
    """Three-way merge: reviewed edits win where made, newer saves elsewhere."""
    result = []
    for before, now, want in _match_people(base, current, proposed):
        if want is None:
            if now is not None and before is not None and _contact_changed(before, now):
                result.append(now)  # changed since the review began; do not silently drop it
            continue
        if now is None or before is None:
            result.append(want)
            continue
        merged = {field: getattr(want, field) if not _same_field(field, getattr(before, field), getattr(want, field))
                  else getattr(now, field)
                  for field in ("role", "name", "phone", "email")}
        if all(merged[f] == getattr(now, f) for f in merged):
            result.append(now)
        else:
            result.append(replace(now, **merged,
                                  source=directory.contact_source_union(now.source, want.source)))
    return tuple(result)


def _rebase_sites(base, current, proposed):
    base_by_key = {s.key: s for s in base}
    proposed_by_key = {s.key: s for s in proposed}
    result = []
    for now in current:
        before, want = base_by_key.get(now.key), proposed_by_key.get(now.key)
        if want is None:
            result.append(now)
            continue
        if before is None:
            result.append(want)
            continue
        merged = {field: getattr(want, field) if _norm(getattr(before, field)) != _norm(getattr(want, field))
                  else getattr(now, field) for field in ("title", "address")}
        merged["active"] = want.active if before.active != want.active else now.active
        merged["aliases"] = want.aliases if before.aliases != want.aliases else now.aliases
        result.append(replace(now, **merged,
                              contacts=_rebase_contacts(before.contacts, now.contacts, want.contacts)))
    result.extend(s for s in proposed if s.key not in {c.key for c in current})
    return tuple(result)


def _clear_editor_keys(prefix, keep=()):
    for key in [k for k in st.session_state
                if (k == prefix or k.startswith(prefix + "_")) and k not in keep]:
        del st.session_state[key]


def _mapping_keys(prefix):
    return {prefix + suffix for suffix in
            ("_header", "_labels", "_address", "_mapping", "_mapping_data", "_mapping_data_seed")}


def _pin_review(prefix, state):
    """The revision this review is pinned to, set when the review first renders."""
    if prefix + "_pinned_revision" not in st.session_state:
        st.session_state[prefix + "_pinned_revision"] = state.revision if state else 0
        st.session_state[prefix + "_pinned_state"] = state
    return st.session_state[prefix + "_pinned_revision"], st.session_state[prefix + "_pinned_state"]


def _render_conflict_panel(prefix, pinned, pinned_state, state, proposed_sites, proposed_contacts):
    """Name the newer save and the field differences; require explicit re-review."""
    reviewing = f"revision {pinned}" if pinned else "a new directory"
    st.error(literal(
        f"Someone changed this directory. Revision {state.revision} was saved by {state.actor} "
        f"at {state.updated_at} while you were reviewing {reviewing}. Your changes were not saved."))
    saved, mine, both = _directory_differences(pinned_state, state, proposed_sites, proposed_contacts)
    if saved:
        st.write(f"Saved in revision {state.revision} since your review began:")
        for line in saved:
            st.write("- " + literal(line))
    if mine:
        st.write("Your reviewed changes (not saved):")
        for line in mine:
            st.write("- " + literal(line))
    if both:
        st.write("Changed on both sides:")
        for line in both:
            st.write("- " + literal(line))
    st.caption("Re-review keeps your reviewed values for fields you changed and takes the "
               "newer revision's values everywhere else. Nothing is saved until you confirm again.")
    return st.button(f"Re-review against revision {state.revision}", key=prefix + "_rereview")


def _render_identity_conflicts(conflicts):
    if not conflicts:
        return
    st.warning("Resolve these contact identity conflicts before saving:")
    for conflict in conflicts:
        st.write("- " + literal(conflict))


def _edit_contacts(site, prefix):
    rows = _grid(prefix + "_contacts_" + site.key, [
        {"Role": c.role, "Name": c.name, "Phone": c.phone, "Email": c.email, "Source": c.source}
        for c in site.contacts] or [{"Role": "", "Name": "", "Phone": "", "Email": "", "Source": ""}],
        num_rows="dynamic", hide_index=True, disabled=["Source"], column_config={"Source": None})
    return tuple(directory.DirectoryContact(*(str(r.get(k) or "").strip() for k in ("Role", "Name", "Phone", "Email", "Source")))
                 for r in rows if any(str(r.get(k) or "").strip() for k in ("Role", "Name", "Phone", "Email")))


def _edit_contract_contacts(contacts, prefix):
    st.write("Contract-wide contacts")
    st.caption("These people support the contract. They are kept separate from individual site contacts.")
    rows = _grid(prefix + "_contract_contacts", [
        {"Role": c.role, "Name": c.name, "Phone": c.phone, "Email": c.email, "Source": c.source}
        for c in contacts] or [{"Role": "", "Name": "", "Phone": "", "Email": "", "Source": ""}],
        num_rows="dynamic", hide_index=True, disabled=["Source"], column_config={"Source": None})
    return tuple(directory.DirectoryContact(*(str(row.get(key) or "").strip()
                 for key in ("Role", "Name", "Phone", "Email", "Source")))
                 for row in rows if any(str(row.get(key) or "").strip()
                                        for key in ("Role", "Name", "Phone", "Email")))


def selected_directory_sites(state, facilities):
    """Resolve only the report's explicit sites; never fall back to another site."""
    bindings = directory.suggest_contact_bindings(state, facilities) if state else {}
    saved = {site.key: site for site in state.sites} if state else {}
    result = []
    for facility in facilities:
        site = saved.get(bindings.get(facility.key))
        if site is None:
            # An unresolved existing identity must not silently replace or
            # reactivate a retired/ambiguous directory record.
            matches = [s for s in saved.values()
                       if s.key == facility.key or directory.facility_names(s) & directory.facility_names(facility)]
            if matches:
                raise ValueError("The saved contact identity for " + facility.title + " needs to be resolved before editing it.")
            site = directory.DirectorySite(facility.key, facility.title, facility.aliases)
        result.append(site)
    return tuple(result)


def render_selected_directory(contract, facilities, actor, prefix, draft=None):
    """Return a replacement report block only after an explicit shared save."""
    with st.expander("Contract and site directory"):
        if not actor.strip():
            st.info("Enter your name above before viewing or changing saved contacts.")
            return
        try:
            state = directory.load_directory(contract, include_archived=True)
            if state and state.archived:
                st.info("This contract's saved contact directory is archived.")
                return
            key = prefix + "_selected_directory_" + _signature((contract, tuple(f.key for f in facilities)))
            pinned, pinned_state = _pin_review(key, state)
            rebased = st.session_state.get(key + "_rebased")
            if rebased:
                rebased_by_key = {s.key: s for s in rebased[0]}
                sites = tuple(rebased_by_key.get(s.key, s)
                              for s in selected_directory_sites(pinned_state, facilities))
                pinned_contacts = rebased[1]
            else:
                sites = selected_directory_sites(pinned_state, facilities)
                pinned_contacts = pinned_state.contract_contacts if pinned_state else ()
            st.write(literal(contract))
            message = st.session_state.pop(prefix + "_directory_saved_message", "")
            if message:
                st.success(message)
            st.caption("Contacts for the sites selected above. Saving updates this report’s contact table and the shared directory; other reports keep their saved contacts. Contacts typed into this report stay, listed after the directory’s contacts.")
            rows = _grid(key + "_sites", [{"Site": s.title, "Address": s.address} for s in sites],
                         hide_index=True, disabled=["Site"])
            addresses = {s.key: str(row.get("Address") or "").strip() for s, row in zip(sites, rows)}
            edited = []
            for site in sites:
                st.write(literal(site.title))
                contacts = _edit_contacts(site, key)
                edited.append(replace(site, address=addresses[site.key], contacts=contacts))
            contract_contacts = _edit_contract_contacts(pinned_contacts, key)
            merged = directory.merge_sites(pinned_state.sites if pinned_state else (), tuple(edited))
            diverged = (state.revision if state else 0) != pinned
            if diverged:
                if _render_conflict_panel(key, pinned, pinned_state, state, merged, contract_contacts):
                    rebased_sites = _rebase_sites(pinned_state.sites if pinned_state else (),
                                                  state.sites, merged)
                    rebased_contacts = _rebase_contacts(
                        pinned_state.contract_contacts if pinned_state else (),
                        state.contract_contacts, contract_contacts)
                    _clear_editor_keys(key)
                    st.session_state[key + "_pinned_revision"] = state.revision
                    st.session_state[key + "_pinned_state"] = state
                    st.session_state[key + "_rebased"] = (rebased_sites, rebased_contacts)
                    st.rerun()
            conflicts = directory.contact_identity_conflicts(merged, contract_contacts)
            _render_identity_conflicts(conflicts)
            if st.button("Save contacts to directory and report", key=key + "_save",
                         disabled=not sites or diverged or bool(conflicts)):
                proposed = replace(state, revision=pinned + 1, sites=merged, contract_contacts=contract_contacts) if state else directory.DirectoryState(
                    contract, 1, merged, actor, "", contract_contacts=contract_contacts)
                bindings = {facility.key: site.key for facility, site in zip(facilities, edited)}
                report_contacts, missing = directory.contact_block(proposed, facilities, bindings)
                if missing:
                    raise ValueError("Cannot save contacts for unmatched sites: " + "; ".join(missing))
                # Apply can still be refused (for example an omitted contact
                # section); check before committing the shared directory update.
                # Contacts typed into the report are kept after the directory rows.
                if draft is not None:
                    directory.apply_contacts(draft, report_contacts, keep_report_rows=True)
                try:
                    saved_state = directory.save_directory(
                        contract, merged,
                        expected_revision=pinned, actor=actor, confirmed=True,
                        source_sha256=state.source_sha256 if state else "",
                        source_sheet=state.source_sheet if state else "", contract_contacts=contract_contacts)
                except library.RevisionConflict:
                    st.rerun()  # the conflict panel renders against the newer revision
                # Reference the revision actually saved (an unchanged save is a no-op).
                report_contacts, missing = directory.contact_block(saved_state, facilities, bindings)
                if missing:
                    raise ValueError("Cannot save contacts for unmatched sites: " + "; ".join(missing))
                _clear_editor_keys(key)
                st.session_state[prefix + "_directory_saved_message"] = "Directory contacts and this report's contact table were updated. A completed report version is retained when generated."
                return report_contacts
        except (ValueError, OSError) as exc:
            st.error(literal(exc))
            st.caption("No contacts or shared directory changes were saved. Keep the report unchanged, or review its existing contact content and retry.")


def _suggested_site(site, existing, site_aliases=None, saved_keys=()):
    """The suggested name and listed match for one workbook site column.

    A reviewed alias suggests the same site name the batch import saves, and a
    saved site wins over a catalog entry, as in batch import.
    """
    title = (site_aliases or {}).get(" ".join(site.title.casefold().split()), site.title)
    names = directory.facility_names(site) | {" ".join(title.casefold().split())}
    matches = [s for s in existing if names & directory.facility_names(s)]
    matches = [s for s in matches if s.key in saved_keys] or matches
    return title, matches[0] if len(matches) == 1 else None


def _site_labels(existing, saved_keys=()):
    """A unique choice label per listed site; same-titled sites stay distinct.

    A saved site and a catalog entry may share a display title, so the title
    alone cannot carry the chosen identity through the editor.
    """
    counts = Counter(s.title for s in existing)
    labels = {}
    for site in existing:
        base = site.title if counts[site.title] == 1 else (
            f"{site.title} (saved)" if site.key in saved_keys else f"{site.title} ({site.key})")
        label, number = base, 2
        while label in labels:  # a literal title can equal a generated label
            label, number = f"{base} [{number}]", number + 1
        labels[label] = site
    return labels


def _site_editor(sites, existing, prefix, *, importing=False, site_aliases=None, saved_keys=(),
                 contact_overrides=None, included_ids=None):
    by_id = {s.key: s for s in sites}
    existing_by_title = _site_labels(existing, saved_keys)
    label_of = {id(site): label for label, site in existing_by_title.items()}
    records = []
    for site in sites:
        title, matched = _suggested_site(site, existing, site_aliases, saved_keys)
        aliases = tuple(dict.fromkeys((*site.aliases, site.title, *((matched.title, *matched.aliases) if matched else ()))))
        aliases = tuple(n for n in aliases if n.casefold() != title.casefold())
        records.append({"Include": site.key in included_ids if included_ids is not None else True,
                        "Identity": site.key, "Site": title,
                        "Aliases": "; ".join(aliases),
                        "Address": site.address or (matched.address if matched else ""), "Active": matched.active if matched else site.active,
                        "Existing site": label_of[id(matched)] if matched else "New site",
                        "Source": site.source.split(":", 1)[-1]})
    edited = _grid(prefix + "_sites", records, hide_index=True,
                   disabled=["Identity", "Source"], column_config={"Identity": None,
                    "Existing site": st.column_config.SelectboxColumn("Match to a listed site", options=["New site", *existing_by_title], help="Choose a listed site when the worksheet uses a different name for the same place. This keeps its saved identity.") if importing else None,
                    "Include": st.column_config.CheckboxColumn() if importing else None,
                    "Aliases": st.column_config.TextColumn(help="Alternate names for this one site, separated by semicolons."),
                    "Active": st.column_config.CheckboxColumn(help="Inactive sites stay in history and existing reports but are not offered for new setup.")})
    st.caption("Match a different spelling to the same listed site. Keep alternate names in Aliases, not separate rows. Unselected existing sites are retained.")
    chosen = [r for r in edited if r.get("Include", True)]
    if not chosen:
        return ()
    contact_store = st.session_state.setdefault(prefix + "_reviewed_contacts", {})
    def contact_key(row):
        return row["Identity"] + "_" + _signature(row.get("Existing site", ""))
    def proposed(row):
        site = by_id[row["Identity"]]
        old = existing_by_title.get(row.get("Existing site")) if importing else None
        final_key = old.key if old else site.key
        if contact_overrides and final_key in contact_overrides:
            return replace(site, contacts=contact_overrides[final_key])
        return replace(site, contacts=directory.proposed_contacts(old.contacts, site.contacts)) if old else site
    with st.expander("Review and edit leadership / contact details", expanded=True):
        selection_key = prefix + "_contact_site"
        valid = [r["Identity"] for r in chosen]
        if st.session_state.get(selection_key) not in valid:
            st.session_state[selection_key] = valid[0]
        selected = st.selectbox("Site contacts to edit", [r["Identity"] for r in chosen],
                                format_func=lambda key: next(r["Site"] for r in chosen if r["Identity"] == key), key=selection_key)
        selected_row = next(r for r in chosen if r["Identity"] == selected)
        old = existing_by_title.get(selected_row.get("Existing site")) if importing else None
        if old:
            st.caption("Currently saved contacts (unchanged until confirmation)")
            st.dataframe([{"Role": c.role, "Name": c.name, "Phone": c.phone, "Email": c.email} for c in old.contacts], hide_index=True)
            st.caption("Proposed contacts below retain missing fields only for the same person and retain roles absent from this worksheet. Review or edit every proposed value.")
        contact_store[contact_key(selected_row)] = _edit_contacts(proposed(selected_row), prefix + "_" + _signature(selected_row.get("Existing site", "")))
    result = []
    for row in chosen:
        source = by_id[row["Identity"]]
        matched = existing_by_title.get(row.get("Existing site")) if importing else None
        aliases = tuple(v.strip() for v in str(row.get("Aliases") or "").split(";") if v.strip())
        # Every alias, including a matched record's prior name, was visible and
        # editable in the grid before this confirmed save.
        result.append(replace(source, key=matched.key if matched else source.key,
                              title=str(row.get("Site") or "").strip(), aliases=aliases,
                              address=str(row.get("Address") or "").strip(), active=bool(row.get("Active", True)),
                              contacts=contact_store.get(contact_key(row), proposed(row).contacts)))
    with st.expander("All included contacts before saving"):
        st.dataframe([{"Site": s.title, "Role": c.role, "Name": c.name, "Phone": c.phone, "Email": c.email}
                      for s in result for c in s.contacts], hide_index=True)
    return tuple(result)


def render_directory(field):
    try:
        _render_directory(field)
    except (ValueError, OSError) as exc:
        st.error(literal(exc))
        st.caption("Nothing was replaced. Correct the selection or reload the current version before trying again.")


def _render_directory(field):
    st.subheader("Contract and site directory")
    st.write("Save suggested sites and contacts once. Each report still confirms its own single-site, multi-site or regional membership.")
    st.caption("This directory does not authenticate a returning manager, send messages, change purchase-order/expense routing, or update existing reports automatically.")
    flash = st.session_state.pop("report_directory_message", "")
    if flash:
        st.success(flash)
    # Do this before listing, loading, or rendering any saved contact record.
    # This remains an attribution gate for the owner's no-login testing mode,
    # never a claim that the entered name authenticates a visitor.
    actor = st.text_input("Directory editor name", key=field("report_directory_actor", ""), max_chars=160)
    st.caption("Your name records directory changes. It is not a login or verified identity; this testing app has no sign-in protection.")
    if not actor.strip():
        st.info("Enter your name before viewing or changing saved contact lists.")
        return
    mode = st.radio("Directory task", ["Import a workbook", "Import all contract contacts", "Review saved directory"], key=field("report_directory_mode", "Import a workbook"), horizontal=True)
    unavailable = []
    names = directory.directory_contracts(include_archived=True, unavailable=unavailable)
    _directory_warning(unavailable, details=True)
    if unavailable:
        from app.monthly_report_directory_recovery_ui import render_recovery
        render_recovery(unavailable, actor)
    contract_contacts = None
    if mode == "Review saved directory":
        if not names:
            if not unavailable:
                st.info("No directory has been saved yet. Import a workbook to begin.")
            return
        contract = st.selectbox("Saved contract directory", names, key="report_directory_existing")
        state = directory.load_directory(contract, include_archived=True)
        prefix = "report_directory_saved_" + _signature((contract,))
        pinned, pinned_state = _pin_review(prefix, state)
        st.caption(literal(f"Revision {pinned} · entered editor: {pinned_state.actor} · {pinned_state.updated_at}"))
        if pinned_state.archived:
            st.info("This contact list is archived. It is no longer offered for new reports. Restore a saved version below to use it again.")
            _directory_history(contract, state, prefix, actor, pinned)
            return
        rebased = st.session_state.get(prefix + "_rebased")
        sites = _site_editor(rebased[0] if rebased else pinned_state.sites, (), prefix)
        contract_contacts = _edit_contract_contacts(rebased[1] if rebased else pinned_state.contract_contacts, prefix)
        raw, source_sha, sheet_name = None, pinned_state.source_sha256, pinned_state.source_sheet

        def rereview():
            return (_rebase_sites(pinned_state.sites, state.sites, sites),
                    _rebase_contacts(pinned_state.contract_contacts, state.contract_contacts, contract_contacts),
                    None)
    else:
        upload = st.file_uploader("Contract / site directory workbook", type=["xlsx"], max_upload_size=uploader_limit_mib(directory.MAX_UPLOAD_BYTES), key="report_directory_upload")
        st.caption("A confirmed import keeps the uploaded workbook file for 30 days for checking, then deletes it. "
                   "The reviewed contacts and directory history stay.")
        if st.button("Read workbook", disabled=upload is None, key="report_directory_read"):
            try:
                raw = upload.getvalue()
                inspection = directory.inspect_workbook(raw)
            except (ValueError, OSError) as exc:
                # Keep rendering the last successful review. Exiting this render
                # unmounts its native controls and discards mapping choices.
                st.error(literal(exc))
                if st.session_state.get("report_directory_workbook"):
                    st.info("The selected workbook could not be read. Your previous workbook review remains below. Retry Read workbook or choose another file.")
            else:
                st.session_state["report_directory_workbook"] = (raw, inspection)
                st.rerun()
        staged = st.session_state.get("report_directory_workbook")
        if not staged:
            return
        raw, inspection = staged
        st.caption("Reviewing the last successfully read workbook. Selecting another file does not replace this review until Read workbook succeeds.")
        if mode == "Import all contract contacts":
            from app.monthly_report_directory_batch_ui import render_batch
            render_batch(inspection, raw, actor, "report_directory_batch_" + inspection.sha256[:16])
            return
        for notice in inspection.notices:
            st.caption(literal(notice))
        sheets = {s.name: s for s in inspection.sheets}
        recommended = next((s.name for s in inspection.sheets if not s.summary and not s.hidden), next(iter(sheets)))
        p = "report_directory_import_" + inspection.sha256[:16]
        chosen_sheet = st.selectbox("Contract worksheet", list(sheets), key=field(p + "_sheet", recommended),
                                    format_func=lambda name: name + (" · summary/index" if sheets[name].summary else "") + (" · hidden" if sheets[name].hidden else ""))
        sheet = sheets[chosen_sheet]
        if sheet.summary:
            st.warning("This looks like an index or cross-contract summary. Select a site-detail tab; importing a summary as one contract could assign the wrong sites.")
            return
        for notice in directory.sheet_findings(inspection, sheet):
            st.warning(literal(notice))
        from app import monthly_report_directory_batch as batch
        contract_names = contract_choices()
        clean_title = re.sub(r"\s+Sites$", "", re.sub(r"^\d+\s*[-.]\s*", "", sheet.name), flags=re.I).strip()
        # The same exact name or reviewed alias the batch import would use.
        suggested = batch.worksheet_contract(sheet) or clean_title
        default = next((n for n in contract_names if n.casefold() == suggested.casefold()), "Add another contract")
        selected_contract = st.selectbox("Save under contract", [*contract_names, "Add another contract"], key=field(p + "_contract_" + sheet.name, default))
        contract = st.text_input("Contract name", key=field(p + "_name_" + sheet.name, suggested)) if selected_contract == "Add another contract" else selected_contract
        if not contract.strip():
            return
        state = directory.load_directory(contract, include_archived=True)
        prefix = p + "_" + _signature((contract, sheet.name))
        pinned, pinned_state = _pin_review(prefix, state)
        if pinned_state and pinned_state.archived:
            st.info("This contract’s contact list is archived. Open Review saved directory and restore it before importing changes.")
            return
        header, label, address, groups = directory.suggest_matrix(sheet)
        with st.expander("Check how the worksheet is read"):
            st.caption("Sites run across columns; contact roles run down rows. These are suggestions, not confirmed identities. Zero means that a field is absent.")
            header = int(st.number_input("Row containing site names", 1, 1048576, value=header, key=prefix + "_header"))
            label = int(st.number_input("Field-label column number", 1, 16384, value=label, key=prefix + "_labels"))
            address = int(st.number_input("Address row (0 if absent)", 0, 1048576, value=address, key=prefix + "_address"))
            groups = _grid(prefix + "_mapping", groups or [{"Use": True, "Role": "", "Name row": 0, "Phone row": 0, "Email row": 0}],
                           num_rows="dynamic", hide_index=True,
                           column_config={k: st.column_config.NumberColumn(min_value=0, max_value=1048576, step=1) for k in ("Name row", "Phone row", "Email row")})
        proposed = directory.matrix_sites(inspection, sheet, header, label, address, groups)
        edit_prefix = prefix + "_" + _signature([asdict(s) for s in proposed])
        st.subheader("Confirm sites, aliases and contacts")
        existing = _known_sites(contract, pinned_state)
        saved_keys = {s.key for s in pinned_state.sites} if pinned_state else set()
        aliases = batch.site_alias_targets(contract)
        rebased = st.session_state.get(prefix + "_rebased")
        incoming = _site_editor(proposed, existing, edit_prefix, importing=True,
                                site_aliases=aliases, saved_keys=saved_keys,
                                contact_overrides={s.key: s.contacts for s in rebased[0]} if rebased else None,
                                included_ids=rebased[2] if rebased else None)
        if not incoming:
            st.info("Select at least one site to save.")
            return
        sites = directory.merge_sites(pinned_state.sites if pinned_state else (), incoming)
        source_sha, sheet_name = inspection.sha256, sheet.name
        st.caption(f"Saving {len(incoming)} reviewed site records; {len(sites) - len(incoming)} other saved records remain unchanged. Other workbook tabs are not imported into this contract.")

        def rereview():
            included_keys = {s.key for s in incoming}
            included_ids = set()
            for site in proposed:
                _title, matched = _suggested_site(site, existing, aliases, saved_keys)
                if (matched.key if matched else site.key) in included_keys:
                    included_ids.add(site.key)
            return (_rebase_sites(pinned_state.sites if pinned_state else (),
                                  state.sites if state else (), sites),
                    _rebase_contacts(pinned_state.contract_contacts if pinned_state else (),
                                     state.contract_contacts if state else (),
                                     state.contract_contacts if state else ()),
                    included_ids)
    diverged = (state.revision if state else 0) != pinned
    effective_contacts = contract_contacts if contract_contacts is not None else (state.contract_contacts if state else ())
    if diverged:
        if _render_conflict_panel(prefix, pinned, pinned_state, state, sites, effective_contacts):
            rebased = rereview()
            _clear_editor_keys(prefix, keep=_mapping_keys(prefix))
            st.session_state[prefix + "_pinned_revision"] = state.revision
            st.session_state[prefix + "_pinned_state"] = state
            st.session_state[prefix + "_rebased"] = rebased
            st.rerun()
    conflicts = directory.contact_identity_conflicts(sites, effective_contacts)
    _render_identity_conflicts(conflicts)
    signature = _signature((contract, pinned, [asdict(s) for s in sites], contract_contacts, actor, source_sha, sheet_name))
    confirmed = st.checkbox("I reviewed all included sites and contacts and confirm this shared save", key=prefix + "_confirm_" + signature)
    if st.button("Save contract directory", key=prefix + "_save", type="primary",
                 disabled=not ((sites or contract_contacts) and actor.strip() and confirmed) or diverged or bool(conflicts)):
        try:
            saved = directory.save_directory(contract, sites, expected_revision=pinned, actor=actor, confirmed=confirmed,
                                             raw=raw, source_sha256=source_sha, source_sheet=sheet_name, contract_contacts=contract_contacts)
        except library.RevisionConflict:
            st.rerun()  # the conflict panel renders against the newer revision
        st.session_state["report_directory_message"] = (
            f"This directory already matches saved revision {saved.revision}. Nothing was changed."
            if saved.revision == pinned else
            "Directory saved. Existing reports and their selected sites were not changed. You can review another tab or return to report setup.")
        _clear_editor_keys(prefix, keep=_mapping_keys(prefix))
        st.rerun()
    if state:
        _directory_history(contract, state, prefix, actor, pinned)
        with st.expander("Remove this contact list from use"):
            st.write(f"Archive the shared contact list for **{literal(contract)}**. It will stop supplying site and contact suggestions. Saved reports and directory history stay available; uploaded workbook files are deleted 30 days after their latest import.")
            confirmed_archive = st.checkbox("Archive this contract’s contact list", key=prefix + "_archive_ok_" + _signature(actor))
            if st.button("Archive contact list", key=prefix + "_archive", disabled=not confirmed_archive):
                directory.archive_directory(contract, expected_revision=pinned, actor=actor, confirmed=confirmed_archive)
                st.session_state["report_directory_message"] = "Contact list archived. You can restore it from Review saved directory. Saved reports were not changed."
                _clear_editor_keys(prefix, keep=_mapping_keys(prefix))
                st.rerun()


def _directory_history(contract, state, prefix, actor, pinned):
    with st.expander("History and restoration", expanded=state.archived):
        number = int(st.number_input("Directory version to inspect", 1, state.revision, value=state.revision, key=prefix + "_history"))
        prior = directory.load_directory(contract, number)
        st.caption(literal(f"Version {number} · {prior.actor} · {prior.updated_at} · {prior.action}"))
        st.dataframe([{"Site": s.title, "Aliases": "; ".join(s.aliases), "Active": s.active, "Contacts": len(s.contacts)} for s in prior.sites], hide_index=True)
        if prior.contract_contacts:
            st.caption(f"{len(prior.contract_contacts)} contract-wide contacts in this version.")
            st.dataframe([{"Role": c.role, "Name": c.name, "Phone": c.phone, "Email": c.email}
                          for c in prior.contract_contacts], hide_index=True)
        restore = st.checkbox("Restore this directory version as a new revision", key=prefix + f"_restore_ok_{number}_" + _signature(actor))
        if st.button("Restore directory", key=prefix + "_restore", disabled=not (restore and actor.strip() and (state.archived or number != state.revision))):
            directory.restore_directory(contract, number, expected_revision=pinned, actor=actor, confirmed=restore)
            st.session_state["report_directory_message"] = "Directory restored as a new revision. Report snapshots were not changed."
            _clear_editor_keys(prefix, keep=_mapping_keys(prefix))
            st.rerun()


def choose_facilities(contract, prefix, field):
    state = directory.load_directory(contract)
    if not state:
        return ()
    active = {s.key: s for s in state.sites if s.active}
    if not active:
        return ()
    key = field(prefix + "_directory_sites", [])
    if any(k not in active for k in st.session_state[key]):
        st.warning("The directory changed. Reconfirm the report’s site selection.")
        st.session_state[key] = [k for k in st.session_state[key] if k in active]
    selected = st.multiselect("Choose this report’s sites from the saved directory", list(active),
                              format_func=lambda key: active[key].title, key=key)
    st.caption(f"Directory revision {state.revision}. No sites are selected automatically; regional membership must be confirmed below.")
    return tuple(active[k].facility for k in selected)


def _resume_contacts(draft, prefix):
    # Applying directory contacts resets only that contact editor's ephemeral
    # delta; otherwise an old data_editor value could overwrite the new table.
    changed = (prefix + "_edit_contact_matrix_", prefix + "_contacts_contact_matrix_")
    st.session_state["report_draft_mirror"] = {k:v for k,v in st.session_state.get("report_draft_mirror", {}).items() if not k.startswith(changed)}
    for key in list(st.session_state):
        if key.startswith(changed):
            del st.session_state[key]
    st.session_state[prefix + "_draft"] = draft
    st.rerun()
