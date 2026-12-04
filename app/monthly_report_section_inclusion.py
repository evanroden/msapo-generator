"""Reversible, report-owned whole-section inclusion choices."""
from dataclasses import replace


def set_section_included(draft, key, included):
    if type(included) is not bool or sum(s.key == key for s in draft.sections) != 1:
        raise ValueError("Choose one current report section.")
    omitted = set(draft.omitted_sections)
    if included:
        omitted.discard(key)
    else:
        omitted.add(key)
    return replace(draft,
        omitted_sections=tuple(s.key for s in draft.sections if s.key in omitted),
        sections=tuple(replace(s, included=included) if s.key == key else s for s in draft.sections))


def render_section_inclusion(draft, section, prefix, field):
    import streamlit as st
    included = st.checkbox(
        "Include " + section.title + " in this report", value=section.included,
        key=field(prefix + "_section_included_" + section.key, section.included),
        help="Uncheck to exclude this section from the report. Content is kept. Section and contents numbering update automatically.")
    # Render the old included section once more before applying a removal.
    # Native fields delivered with the checkbox click must reach their normal
    # collectors before those widgets disappear on the next rerun.
    return included


def render_section_summary(draft, prefix):
    """Summarize whole-section choices; each section carries its own control.

    The include checkbox renders at its section during editing, so the
    operator excludes or restores a section where they are reading it.
    This panel only reports the outcome and links to left-out sections.
    The caller applies choices only after all section editors collect
    same-event text and table changes.
    """
    import streamlit as st

    from app.monthly_report_section_help import editor_section_title

    left_out = [section for section in draft.sections if not section.included]
    with st.expander("Report sections (optional)", expanded=False,
                     key=prefix + "_section_options_open", on_change="rerun"):
        st.caption(
            f"{len(draft.sections) - len(left_out)} sections included"
            + (f" · {len(left_out)} deliberately left out" if left_out else "")
            + ". Each section below has its own Include checkbox; uncheck it "
              "there to leave that section out. Its content and saved "
              "history stay available; the report renumbers automatically."
        )
        if left_out:
            links = " · ".join(
                f"[{editor_section_title(section) or section.title}]"
                f"(#report-section-{section.key})"
                for section in left_out)
            st.markdown("Left out: " + links)
