# Unfinished-work recovery

Purchase and Expense have an experimental Save control gated on the verified
Azure SSO scope and `EPC_AZURE_SSO_MEMORY=1`. The explicit first Save
commits the working copy before activating recovery. Subsequent delivered
editor changes are coalesced and written in a bounded background queue. A later
session offers Resume before building the editor. Clear All requires
confirmation and clears only this account's unfinished copy for that workflow.
The Monthly workflow continues to use its existing report-and-period journal;
it does not yet have these corner controls.

The codecs save explicitly selected editable fields, source bytes, and
completed analysis. An unfinished quote or receipt can be reopened with its
original bytes; it requires an explicit retry instead of silently repeating an
external reader call. Restore validates the complete packet before updating
session state. The stored payload and file sizes are bounded; oversized work
is refused and the UI reports a failure, preserving the prior head. Original
files are content-addressed and verified on read.

A lock and expected revision prevent stale tabs from replacing a newer copy.
Clear writes a tombstone, preventing an older tab from resurrecting it. Old
content-addressed objects remain: cleanup and retention are not implemented.
The queue preserves the synthetic-test storage namespace and lease on worker
threads. The interface shows errors, not successful-save progress; a change
must reach the server and finish writing before it is durable.

This is not ready for production activation. Verify the SSO identity boundary
and real Easy Auth headers, all editable fields and uploads, restart and
multi-tab conflicts, pending operations, and the UI in a hosted browser. Also
review storage limits, retention, contract authorization, and the separate
Monthly controls before promising complete recovery. Do not use pickle or
blindly persist session state.
