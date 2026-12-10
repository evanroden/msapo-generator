# M7 data-authority rehearsal and operator acceptance — 8 December 2026

Refs #941 #270 #1083 #1357. **HOLD / preparation only.** This is a public-safe
supplement to [the current Container Apps cutover plan](../AZURE_CUTOVER_PLAN.md),
[the earlier runbook](CUTOVER_RUNBOOK.md), [acceptance checklist](CUTOVER_ACCEPTANCE_CHECKLIST.md)
and [8 December transition guide](../AZURE_REPOSITORY_TRANSITION.md).
The current Container Apps plan takes precedence over obsolete App Service steps.
No live cutover, private-data access, approval, retirement or role change is
authorized by this document. Only the named release operator may execute an
approved change with the data owner. Keep actual inventory, paths, endpoint
addresses, image digests, user/tenant identities, raw logs and authentic hashes
in approved restricted storage, not GitHub.

## Evidence ledger and go/hold

Starting main: 18f59551ade68889ba127807acf5becc764f3de2. 8 Dec Render
deployment metadata reported that exact commit live at 23:54 UTC; this was
not an independently viewed About or authenticated session. Exact starting
main Tests was queued at inspection. Render is the designated authoritative
writer by the 17 Nov [owner decision](https://github.com/evanroden/msapo-generator/pull/947)
and [M5 record](https://github.com/evanroden/msapo-generator/issues/941#issuecomment-6964402816).
The Azure copy was opened for company access, not synchronized. The 8 Dec
transition guide explicitly confirms separate stores. No subsequent writer
announcement was located in the retrieved tracker/transition record. Do not
mistake policy authority for proof of a technical write fence today.

| Gate | Dated evidence | Disposition / exact missing receipt |
| --- | --- | --- |
| M1 development containment | 17 Nov ingress off, settings/secrets removed, no active revision, old route 404 | Historical pass; current control-plane proof of no ingress, replicas, credentials or shared writable mount before any reactivation. No reactivation proposed. |
| M2/M5 initial copy | 17 Nov Render export 2,580 files / 56 DBs / 376 MB; checksum/manifest and SQLite checks; prior Azure retained; limited signed-in read | Historical restore only. Current backup + isolated restore, counts, original bytes and all three workflows required. |
| M6 backup | 17 Nov nightly setup, 14-day retention; 8 Dec guide records four latest job successes | HOLD current archive age/size/checksum, off-target restore coverage and independent access to a recovery copy. Job success is not restore. |
| Code and M9 manual | #1356 merged, 8 Dec guide records digest deployment, NFS-mounted share snapshot resolver, backup-job selector, 0 checker failures/warnings, authenticated landing pages | Current signed-in About on both hosts, matching app/job digest, single healthy revision, exact Tests and authenticated WebSocket and real workflow receipts still required. Use reviewed manual release script, not old SMB-only version. |
| M7 sole writer | Render designated; current actual writer/fence not proved; separate Azure writes possible | HOLD: named target/window, actual writer inventory, final both-store freeze, data-owner divergence/retention decision, verified restore, fresh session and no old-host write route. |
| M8 observation | Not started; no switch | After switch daily for seven days: revision, restarts, console errors, backup age, restore-readiness, incident/alert receipt; no retirement before review. |
| M9 automated | 8 Dec private Azure Repos point-in-time import; no service connection at review; #1357 separate | HOLD automation until exact approved commit sync, federated identity, equivalent gates, pinned app/job image and tested rollback. Manual code release is separate from data authority. |
| M10 private repository | 8 Dec public GitHub + private Azure import; #1357 governs approved company destination/direction | Owner approval for private GitHub target, approved agent access, fork/visibility/cost and exact fast-forward sync; no private material in public GitHub; no two-way mirroring. |
| M11 retirement | Owner decision 29 Nov #877 records patch unavailable; recovery omitted | Preserve both services, both current stores and rollback images/archives. Retirement only after M8 acceptance, final retained export and explicit owner/IT approval. |
| M12 access | Prior role-assignment denial; 17 Nov Foundry key fallback and tenant-restricted sign-in | Current scoped role/assignment/expiry and deploy-service authorization receipts; IT grants least privilege. Do not widen production secret or data access to deploy. |

## Disposable execution receipt

Exact migration helper blob 39d1108fccb4b00b860687534cea028ac6dd0c4b was
retrieved through GitHub connector and materialized locally; git hash-object
matched. Direct clone failed DNS; browser connector lacked originating
browser context; Azure CLI unavailable. No signed-in Azure session or approved
private restore target was available. No authentic data or secret values
retrieved or used. Render deployment status is read-only metadata.

Run from repository root:
```sh
python -m pytest --noconftest -q -s tests/test_cutover_rehearsal.py
```

Local Python 3.13.5 / pytest 9.0.2, disposable POSIX temp directories,
actual export/verify/restore CLI, 2 passed in 17.23 s. Test blob
38bca19c2b91b84423b9e3444e78ef649b1b46ee. Forward archive: 10 files,
3 SQLite databases, 3 directories, 1 hard link, 37,136 logical bytes.
Verified sidecar, manifest per-file hashes, counts and integrity, exact
restored bytes/hard links, nonempty refusal, truncated transfer refusal,
stale-but-internally-valid archive refusal using independently approved final
SHA, independent pre-switch Azure copy, post-write reverse transfer and
reopened synthetic records. 3.385 s measured local recovery from incident
to verified returned records plus independent retained-copy restore; zero
lost acknowledged synthetic saves in the single-writer scenario. A deliberately
injected dual-writer incident preserved and independently restored both
branches, refused partial reverse transfer; no automatic merge or reopen.
Recovery point in that case is unresolved until the owner reconciles both.
The test explicitly simulates the freeze; it does not exercise the actual
C1 guard, real app schemas, auth, user UI, web socket, external submission,
NFS, live latency or cost. These are transport checks, not M7 acceptance.
No actual app three-workflow smoke claimed: the local runtime lacks Streamlit
and a checkout/locked dependencies; run the following isolated served checks
with the approved image. Do not submit real external PO/Expense or use paid AI
during synthetic rehearsal without separate authority.

## Operator packet — restricted receipt fields

Fill in the approved private change record, not this file: named operator,
data owner and gate approvers; source and target identity; approval IDs;
window with UTC start/end; current authoritative writer and effective fence
state; exact tested commit/image digest/schema/renderer; backup IDs, created
times, retention and checksum; final export ID and independently recorded
SHA; per-store inventory, logical record counts, original hashes and
conflict resolution; phase elapsed times, RPO/RTO limits signed before window;
rollback target and retained copies; access/identity probe receipts;
operator and business signoff. Never publish private receipt contents.

### Pre-window gates (no live action until separately approved)

1. Confirm Render authority and communicate proposed window, rollback and
   expected outage. Name operator, business/data owner, QA for three
   workflows, IAM/security, and backup custodian. Approve actual RPO/RTO
   and stop time; target zero lost acknowledged saves. Check capacity for
   current, staging, prior and independently retained copies; prohibit
   cleanup/retention during the window. Confirm recent authentic backup
   restore on explicitly authorized isolated mount or equivalent.
2. Read actual app revision, replica, mount, image and backup-job image;
   compare signed-in About and exact passing CI for both target and known-good
   rollback; read current anonymous denial, allowed signed-in session and
   WebSocket; test wrong tenant/unassigned identity per approved access policy.
   Confirm one replica and no dev writer, data/backup location and restore
   access. Check background tasks, direct old endpoint, existing sessions,
   uploads/saves/submission claims. C1 banner or DNS alone cannot fence a
   session already holding a database; drain active work and disable writers,
   prevent redeploy/restart reopening. Confirm stale sessions cannot write.
3. Rehearse with synthetic archives on isolated storage. On approved image
   sign in, open Monthly existing project and original, save new version,
   reopen in new session, download DOCX/PDF; PO reopen saved draft, generate
   attachment and inspect status without external submit; Expense reopen
   edited receipt/coding, export and inspect workbook/PDF as applicable.
   Compare before/after version counts, source hashes, saved selections,
   output content, no external side effects. Repeat after rollback and
   restart; record failure/elapsed time and exact run links. An app landing
   page is insufficient.
4. Set abort criteria: unexpected write or in-flight external request,
   unapproved divergence, incomplete/too-old archive, mismatch checksum or
   counts, non-companion skipped records, integrity/hash failure, insufficient
   space, interrupted install, failed health/auth/WebSocket/workflow, unknown
   submission outcome, elapsed limit, or inability to verify both fences.
   Do not open either on an uncertain state. Review known old archive and
   schema compatibility. The migration helper does not supply a cross-store
   transaction or an application-wide fence.

### Proposed window checklist (relative phases, not an approved schedule)

- T-1 day: approve target/window, users notified, confirm current data backup
  independently restored and operator/access availability. Check Azure-only
  work against November common baseline via logical records and file hashes;
  timestamp-only scan is not sufficient, SQLite startup can touch timestamps.
- T0: suspend deployments, scheduled writers and acceptance runners as
  applicable; close Azure first, drain, verify existing session/direct write
  routes denied. Freeze Render and drain; verify both stores cannot accept
  work, including external claims. Preserve pending/uncertain submission
  IDs for reconciliation; never replay blindly.
- Frozen inventory: export both stores independently outside live data
  directory; pin outer SHA in restricted ledger and verify every archive.
  Compare logical DB rows, original/version/object counts and hashes,
  deleted/changed items and externally acknowledged submissions to common
  base. Obtain explicit owner decision on Azure-only work: integrate with
  supported app semantics, or retain separately with owner-approved access
  and retention. Preserve both complete verified backups and Azure snapshot.
  No overwrite based solely on file mtime. If no owner decision, abort.
- Transfer the final approved frozen export using authorized short-lived
  read/write transfer scope. Check expected outer SHA independently before
  verify and restore; stale valid archive must fail expected SHA check.
  Check manifest totals against independent inventory, skipped paths (only
  approved SQLite companions), no partial archive. Use isolated empty
  target first and compare all hashes/counts/integrity; then restore while
  target remains fenced, with explicit replacement approval. Old entries
  are moved aside, not deleted. Staging and retained directories may be
  included in later exports: inventory explicitly, keep archive outside
  active root and do not treat retained history as active records. Restore
  moves root entries sequentially after verification; an I/O interruption
  at that stage requires private inspection of target, staging and stash,
  restoration from preserved verified archive while closed, not blind retry.
- Restricted operator access only: restart against restored data, verify
  healthy pinned image and signed-in About, allowed/denied sessions, fresh
  WebSocket and three-workflow checks. Use isolated synthetic writable
  smoke; do not create untracked writes in restored authentic data. Record
  independent gate pass and owner authorization. Keep Render fenced.
- Open only Azure. Verify old-host writes remain impossible and first
  legitimate saves reopen; announce target, record UTC writer change.
  Maintain private incident/save inventory for rollback, preserve backups
  and transfer receipt until rollback window expires. Revoke transfer grants
  using approved method; verify backup job and access still work, do not
  rotate a key without confirming dependent mounts.
- T+1 through T+7 days: M8 checks daily; separate M9, M10, M11, M12 approvals
  as in matrix. Only then consider retirement.

### Rollback

Before any Azure acknowledgement: keep Azure closed, verify zero saves or
external claims after final frozen export, compare Render against its freeze
receipt, restore any needed verified copy if authorized, then reopen only
Render. After any Azure acknowledgement: fence both and preserve new complete
exports from both sides; capture all acknowledged rows/files/submissions and
compare against frozen baseline. If Render remained unchanged, reverse
transfer Azure latest with new expected checksum, verified manifest,
isolated restore, comparison and approved replacement on Render while
closed. Restart against compatible known-good image, verify fresh sessions
and reopened records/outputs, then open Render alone. If Render changed or
there is conflicting/deleted/uncertain work, keep both fenced; restore each
copy independently, obtain explicit data-owner record-by-record
reconciliation and acceptance, verify resulting archive and counts before
opening one. Do not implement a blind database union, drop conflicts or
replay external requests. Image rollback alone cannot recover data.
Record measured incident-to-reopen elapsed and latest acknowledged save
retained; if no actual recovery is complete, report RPO/RTO unproved.

## Audit delta and owner decisions

16–17 Nov observations are historical, not current Azure reads. Current
metadata receipts still needed: scoped managed identity (registry pull,
vault secret read; deploy identity scoped push and intended app/job update,
environment join only; Foundry inference separately); review actual
federated credentials, tenant and assignment requirement, sign-in expiry
(historical November 2027), rotation/expiry of transfer and backup keys
and Foundry fallback. M5 transfer key rotation was recorded; M6 backup
used separate key. No secret values or resource IDs in public receipts.
Verify backup key renewal does not disrupt share mounting.

M6 recorded TLS minimum 1.2 and vault purge protection enabled on 17 Nov;
confirm current values, soft-delete/retention, vault/registry public network
posture, registry tag immutability, vulnerability and retention findings.
The NFS data account's secure-transfer/shared-key compatibility must be
checked against actual mount/protocol and storage configuration; do not
blindly disable shared-key or enable incompatible secure transfer based
on an audit-only result. Test independent backup availability and restore
and preserve known-good images. Current dev isolation remains a blocker
for reactivation; actual writer/auth/restore/backup failures block cutover.

Historical workspace retention 30 days, resource diagnostics missing
(storage/vault/registry), no alert/action group; owner explicitly deferred
alerts 17 Nov. Verify current ingestion, retention and alert decision in
private record, including backup failure detection and responsible human
daily read/response if alerts remain deferred. Missing required operational
evidence is a hold; audit-only policy findings are not automatically
cutover blockers. Registry/vault private endpoints/firewall/network
redesign, storage private link, DDoS, increased retention and paid capacity
need compatibility/security/cost proposal and explicit owner approval;
do not silently implement or mark compliant. Preserve R-1 containment,
one active writer, and old service recovery until authorized retirement.

Residual live gate: authorized read/restore receipt plus explicit named
operator, target and window, authentic three-workflow acceptance and
owner divergence decision. Until those exist, hold M7 and preserve both stores.
