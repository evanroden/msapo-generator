"""What the page says about the 30-day clean-up of unfinished report copies (#1642)."""
import streamlit as st

from app import monthly_report_active_work as active_work
from app import monthly_report_draft_expiry as draft_expiry
from app import monthly_report_library as library


def _day(moment):
    return f"{moment:%B} {moment.day}, {moment.year}"


def cleared_copy_settled(token, contract, key, period, prefix) -> bool:
    """False while a cleared copy of this report waits for its browser's choice.

    It is offered before the editor opens, because the page keeps a new
    unfinished copy as soon as it has been shown once.
    """
    declined = prefix + "_cleared_copy_declined"
    if st.session_state.get(declined):
        return True
    try:
        cleared = draft_expiry.set_aside_copy(token, contract, key, period)
    except (library.LibraryError, OSError):
        st.warning("An unfinished copy that was cleared could not be read. Your saved reports are unchanged.")
        return True
    if cleared is None:
        return True
    st.warning("This browser's unfinished copy of this report was cleared because it had not been used since "
               f"{_day(cleared.last_used)}. You can bring it back until {_day(cleared.until)}.")
    st.caption("Prepared by: " + (cleared.work.draft.prepared_by or "Not recorded") + ". Saved reports are unchanged.")
    if st.button("Bring back my unfinished copy", key=prefix + "_cleared_copy_bring_back"):
        try:
            draft_expiry.bring_back(token, contract, key, period)
        except active_work.ActiveWorkConflict:
            st.rerun()  # Another tab has kept something newer. Show that instead.
        except (library.LibraryError, OSError):
            st.error("Your unfinished copy could not be brought back. It has not been removed. Try again.")
        else:
            st.rerun()
    st.button("Start without it", key=prefix + "_cleared_copy_decline",
              on_click=st.session_state.__setitem__, args=(declined, True))
    return False


def storage_line() -> str:
    """What the clean-up would do now, for the administrator's storage check. Changes nothing."""
    days = draft_expiry.expiry_days()
    found = draft_expiry.dry_run(days=days or draft_expiry.POLICY_DAYS, seconds=10)
    unused, kept = len(found.candidates), sum(found.kept.values())
    line = (f"Unfinished report copies: {'' if found.complete else 'at least '}{unused + kept} · "
            f"Not used for {days or draft_expiry.POLICY_DAYS} days: {unused} · "
            f"Cleared, can still be brought back: {found.set_aside}. ")
    undated = found.kept["openings_not_recorded_long_enough"]
    if undated:
        since = f"since {_day(found.recorded_since)}" if found.recorded_since else "from the next opening"
        line += (f"{undated} more were last saved before that, but openings are only recorded {since}, "
                 "so they count as used. ")
    if not days:
        return line + "Automatic clean-up is off."
    last = draft_expiry.last_run()
    result = last.get("result")
    ran = draft_expiry._utc(last.get("last_run"))
    line += "Automatic clean-up is on"
    if ran is None or not isinstance(result, dict):
        return line + "."
    return line + (f"; on {_day(ran)} it cleared {result.get('cleared', 0)} and removed "
                   f"{result.get('removed', 0)} cleared earlier.")
