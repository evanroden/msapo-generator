# Unfinished-work storage boundary

The storage layer in `app/workspace_saved_work.py` is a building block for
Purchase and Expense recovery. It does not add a Save button, automatically
save session state, or authenticate users. It accepts only an already verified
32-hex identity scope and stores each workflow separately beneath the existing
durable data root. Monthly continues to use its own report-and-period journal.

The caller supplies an explicitly versioned JSON-compatible payload and named
original byte strings. The separate Purchase and Expense codecs can capture
their current mirrored fields, original files, and completed analysis, and
validate a whole saved packet before returning session state. They refuse
unfinished analysis instead of silently repeating an external reader call.
Payloads and files are bounded; originals are stored by
SHA-256 and verified on read. A lock and expected revision prevent stale tabs
from overwriting newer work. A failed write cannot replace the previous head.
Clear writes a new tombstone, so an older tab cannot resurrect the cleared
copy. It intentionally leaves old content-addressed objects in place; there is
no object cleanup or automatic retention policy in this change.

Before a user-facing button can promise recovery, verify that each codec covers
every user-editable field, original file, analysis and pending operation; wire
safe restoration before widgets initialize and add a conflict/failure path.
Test actual upload, edit, Save, continued
edits, restart, Clear, stale tabs and exact original bytes. Do not use pickle
or blindly persist all session state. A saving-enabled UI must use a verified
SSO scope, not a shared browser cookie, and must not hide write errors.
