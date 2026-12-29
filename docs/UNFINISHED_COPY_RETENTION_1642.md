# Unfinished report copies: the 30-day clean-up

Refs #1642. The policy (an unfinished Monthly report nobody has used for 30 days
is cleared) is agreed. **Clean-up is off** in every deployment until its
operator sets `EPC_DRAFT_EXPIRY_DAYS` to a number of days; not set, 0 or anything
else means off. All evidence below is synthetic, in isolated test storage.

## What it covers

Only the working copy each browser keeps of a report it has not finished
(`active_work`). Saved report versions, history, uploaded originals, company and
report designs, contact directories, contract defaults and the shared picture
pool are never opened for writing. A picture used by two copies or by a saved
report stays available to the others.

## The clock

A copy was last used at the later of

- its last save that changed something (`updated_at`). A copy from before save
  times were recorded uses its file's own time, because the file is only
  rewritten when its content changes; and
- the last time an editor had it open (`opened.json`, noted before the copy is
  read and then at most every 6 hours while it stays open).

It is unused when **now minus last used is 30 days or more**: exactly 30 days is
included, one second less is not.

Openings are recorded whether or not clean-up is on. The first one after this
release starts the record, and until it covers the whole 30 days every copy
counts as used. So nothing can be cleared for 30 days after this release, and
an old copy that somebody still opens is never taken for an abandoned one.

## What is always kept

A copy stays, and is counted under its reason, when its record cannot be read or
is of an unknown kind, its save or opening time is missing, damaged or in the
future, its content or pictures fail their checks, or it belongs to another
report than its folder says. Every save, opening, Discard and clean-up of a copy
takes the same lock. Clean-up reads the copy again under that lock and keeps it
if anything changed.

## Dry run

`monthly_report_draft_expiry.dry_run()` lists what a clean-up would clear now,
each under an anonymous identity with its last use, and counts everything that
stays by reason. It takes no lock and writes nothing. **Administration → Storage
maintenance → Check available storage** shows the totals.

## Getting a copy back

Clearing first sets the whole verified copy aside, pictures included, and then
writes the same boundary as Discard, so a tab from before the clean-up cannot
silently save over it. If the copy cannot be set aside, it is not cleared.

For 30 more days:

- the same browser is asked, before the editor opens, whether to bring the copy
  back or start without it. It comes back as new work after the boundary and
  never replaces a newer copy, a saved version or history. A saved version made
  in the meantime is compared first, as for any older unfinished copy;
- a new month still starts from the choices in it, as it does from any earlier
  unfinished report of that browser.

After that the clean-up removes it for good. A copy somebody discards on
purpose, or replaces with newer work, is not offered again.

Render's disk snapshots are not a way to get one copy back. They restore the
whole disk and would overwrite everything saved since.

## Turning it on

This is the operator's decision, separately for each deployment, because each has
its own data.

1. Wait until openings have been recorded for 30 days. The storage check says
   since when, and how many older copies are only waiting for that.
2. Read the totals there. They are what the first run would clear.
3. Set `EPC_DRAFT_EXPIRY_DAYS=30`.
4. The clean-up then runs at most once a day, started by somebody opening a
   report. The storage check shows what the last run cleared, and the service log
   has a `Draft expiry:` line with the counts, without names.
5. To stop, set it to `0`. Copies already set aside can still be brought back
   for their 30 days.

## Checks

- `tests/test_monthly_report_draft_expiry.py`: 29, 30 and 31 days, older copies
  without a save time, a copy in use, unknown clocks and kinds, a finished
  report with history, a profile and shared pictures; repeat runs; a save,
  opening, Discard or finished report between reading and clearing; bringing one
  copy back with its pictures; the end of the 30 days; a full disk.
- `tests/test_monthly_report_draft_expiry_ui.py`: the offer, both answers, the
  opening note and the storage check on the actual page.
