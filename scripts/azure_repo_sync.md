# Private repository synchronization — #1357

Companion to docs/AZURE_REPOSITORY_TRANSITION.md. This is an inactive
integration contract, not an authorization to transfer, invite, change
visibility, register an identity, enable a pipeline, or deploy. The Azure
import is historical; its exact live ref and the import SHA are unverified.
The public repository was observed as user-owned with main unprotected in
the connector's branch summary, no returned rulesets, and a 403 from the
detailed protection endpoint. One connector installation was visible; no
company organization membership or private MSAPO destination was returned.
These are connector observations, not an organization-wide audit.

## Direction and operator contract

Company private GitHub main is the only editing authority once explicitly
approved. Azure Repos main is its downstream deployment input. No Azure
edits, feature refs, pull-request refs, notes, tags, or private commits are
pushed to the public repository. No automatic mirror, merge, rebase,
force-push, branch creation or deletion. Existing history and tags in each
repo are retained; normal main ancestry is transferred as part of the
approved commit. New tags and historical branches require a separate
allowlist, review and private-only migration; never overwrite an existing
tag. Git LFS objects, if present, need their own authorized transfer and
validation before the gate can be enabled.

The pipeline owner (lane 16) obtains the full approved GitHub main SHA from
a trusted merged event or verified private API, not PR-provided variables.
Check approval/status for that exact SHA, serialize sync and releases, run
this reviewed script from an independently trusted checkout, and make the
environment available only in the protected post-merge job. Configure:

| Protected input | Meaning |
|---|---|
| MSAPO_SYNC_GITHUB_URL | HTTPS github.com organization/repository.git, explicitly approved |
| MSAPO_SYNC_GITHUB_REPO_ID | Expected immutable GitHub repository ID |
| MSAPO_SYNC_GITHUB_TOKEN | Short-lived installation token, read-only Contents and Metadata |
| MSAPO_SYNC_AZURE_URL | Canonical HTTPS dev.azure.com organization/project/_git/repo |
| MSAPO_SYNC_AZURE_PROJECT_ID | Expected private Azure project GUID |
| MSAPO_SYNC_AZURE_REPO_ID | Expected Azure repository GUID |
| MSAPO_SYNC_AZURE_TOKEN | Short-lived Entra token for Azure DevOps, not ARM |

Never set these on the public repository or expose the values, command
tracing, logs, private commit IDs, or raw diagnostics in public artifacts.
Token acquisition is separate, via an approved broker or federated connection;
the script does not mint, persist, or print tokens. Metadata checks fail
closed for wrong IDs, visibility, or default branch. Azure project metadata
read is also required. Use an isolated, trusted runner, with no public remote
or other jobs holding its credentials. Disable public projects and prevent
branch deletion and ref rewrites at the server. No untrusted code on this
runner. The script rejects the known public GitHub source and any GitHub
destination and uses separate HTTPS headers, no redirects or inherited
Git config. Do not use fixture mode outside disposable local repositories.

Compare (no write), then apply with the same approved SHA:

    python scripts/azure_repo_sync.py --approved-sha "$APPROVED_SHA"
    python scripts/azure_repo_sync.py --approved-sha "$APPROVED_SHA" --apply

Compare returns equal or fast-forward-available. Apply returns equal or
fast-forward-verified (both refs reread). Other statuses exit nonzero; do
not build or release, including stale-after-push where a valid older
fast-forward already occurred. Do not auto-retry divergent or missing refs.
Retry once after fixing a transient/permission failure and rereading both
refs; equality is idempotent even when a push succeeded but its response
was lost. Ordinary server-side fast-forward checks protect concurrent
divergence. There is no cross-service atomic transaction: a source can
advance after the final check. Re-read both refs and the exact test gate
again immediately before any release; never use an older queued SHA.
Disable other Azure main writers and prohibit deletion so a racing privileged
administrator cannot recreate or change the destination outside this contract.
An equal comparison does not prove required tests or deployment.

## Reproducible evidence

    python -m pytest --noconftest -q tests/test_azure_repo_sync.py

Run in a local checkout with pytest, Python and Git. The fixture exercises
the ordinary CLI using two disposable bare remotes and a fake identity,
including exact SHA/parent, equality, compare-only, tag retention, divergence
and ahead, stale/missing commit, push rejection/retry, simultaneous destination
divergence and source advancement, fake private endpoint metadata and
credential separation. No hosted private smoke test has occurred.

## Private comparison and reversible reconciliation

Before activation, an authorized operator on an isolated private runner
records both immutable repository/project identities, exact import SHA
(from the private import audit), current main SHAs, default branches, time,
branch and tag inventory, and merge-base/ancestry. Keep all values and
raw diagnostics in the approved private evidence store, not in this PR.
Use a fresh bare repository with two explicitly named private fetch-only
remotes; fetch only main without tags, run git rev-parse, git merge-base,
git rev-list --left-right --count SOURCE...DEST and inspect the private
path-level diff. Verify the historical import commit exists in both and
is an ancestor of the compared branches; do not infer equality from import.
Archive a private bundle of both heads and any approved historical refs;
verify bundle integrity and restore in another disposable repo. If equal,
no change. If destination is behind, compare and use ordinary fast-forward.
If Azure is ahead or divergent, freeze both writers, preserve both heads
in private storage and have authorized reviewers decide whether each Azure-only
change is wanted. To retain it, review a private GitHub reconciliation PR
whose merge preserves the actual Azure tip in ancestry (not a squash or
cherry-pick alone), then test and sync the approved merge SHA. If it must
be discarded, preserve it in the approved private archive and explicitly
approve a new private downstream repo/import; do not reset or force-push.
Rollback code via a new reviewed revert commit on private GitHub and sync
forward. Rollback of an image is separate and does not restore customer data.

## Proposed permission matrix (not granted)

| Identity | Minimum scope | Exclusions |
|---|---|---|
| Company repo admins | Private repo ownership, selected-app installation, rulesets | No routine sync/deploy role |
| Developers and authorized editing agent | Contents write to feature branches, PR write, checks read, metadata; issue access only if approved | No main bypass, secret/admin access or public write from private runner |
| GitHub sync installation | Selected private repo only; Contents read, Metadata read; separate check/status publisher if needed | No source writes, issues, secrets, org admin |
| Azure sync identity | Intended private project read and repo read; Contribute on downstream main only | No force push/deletion, tag/branch creation, policy/permission edits, other repos, ARM or data roles |
| Azure validation identity | Read exact private source and publish scoped status for that repo, isolated non-deploy pool | No sync token, deploy connection, secrets, mounted customer files |
| Federated deployment identity | Resource-specific app and backup-job read/update; image push/pull on intended ACR repository | No broad subscription role, role assignment, customer storage/data, secrets or runtime identity changes |
| Existing runtime identity | Existing image pull and previously approved runtime grants | No repository write or deployment privileges |

Configure GitHub required PR reviews and validated required checks, no force
or delete, restrict bypass. For the downstream branch allow ordinary sync
push from only the scoped sync identity; prefer no separate conflicting
PR policy because approval occurs upstream. Never grant broad bypass. Verify
effective inherited Azure permissions and negative tests. For ACR RBAC use
AcrPush if applicable; for ABAC mode use repository-scoped Repository Writer
and only any necessary metadata/control-plane actions. If build is via ACR
Tasks, verify the distinct task permissions, not just push/pull.

Use a distinct Entra workload identity for deployment, scoped to the existing
app, backup job and registry. Check the prior denied setup for service
connections/drafts, app registrations, enterprise applications or managed
identities, federated credentials and role assignments by privately comparing
IDs, owner, issuer, subject and audience; do not delete orphan candidates or
create a duplicate without explicit approval. Reuse only a verified matching
grant. Set federation to the generated connection issuer/subject/audience,
authorize the intended pipeline alone and protect the environment with branch
control, approvals and an exclusive lock. Keep production tokens and customer
data away from PR jobs (including same-repository PRs); deployment and sync
identities are distinct from runtime and validation identities.

## Consolidated owner decision / resume gate

1. Approve company GitHub organization, destination repo ID and whether to
   create a private repo or transfer after authorized history review; preserve
   public visibility until separate explicit action. Review history for secrets
   and sensitive files; no automatic backflow to public GitHub.
2. Company admin approves selected-repository agent app installation, exact
   developer team access, read-only sync app and short-lived token exchange.
   No blanket installation or invitation based on this assignment.
3. Approve required GitHub checks/reviews, downstream main write policy,
   no deletion/force, and private project/repo IDs, verify the historical
   import by exact SHA and reconcile any Azure-only changes privately.
4. Authorized Azure admin inventories partial registrations, approves the
   scoped federated identities/service connections and grants, and verifies
   effective access and denied cross-repo/PR access.
5. After these gates, run a synthetic private feature edit/PR by an approved
   agent; verify approved main SHA, compare, apply, equality on retry, exact
   Azure validation gate and private evidence. Stop before production until
   the separate deployment and data authority decisions are approved.

Migrating issues/PRs/comments/check history and migrating secrets/settings are
distinct admin tasks; a Git mirror does neither. Do not copy real records into
this public repository. The original three application workflows remain intact.

References:
- https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/authenticating-as-a-github-app-installation
- https://learn.microsoft.com/en-us/azure/devops/repos/git/auth-overview
- https://learn.microsoft.com/en-us/azure/devops/repos/git/branch-permissions
- https://learn.microsoft.com/azure/devops/pipelines/release/configure-workload-identity
- https://learn.microsoft.com/en-us/azure/devops/pipelines/library/service-endpoints
- https://learn.microsoft.com/en-us/azure/container-registry/container-registry-rbac-abac-repository-permissions
