# Azure repository and deployment transition

This document records the transition without publishing private Azure resource
identifiers, addresses, tenant information, credentials or customer data. It
describes the state observed on 8 December 2026; check live settings again
before any release. `AZURE_CUTOVER_PLAN.md` retains the earlier cutover history.

## Current architecture and boundaries

- The application runs as an Azure Container App. It uses a private Azure
  Container Registry image by digest, single-revision mode, one minimum and
  maximum replica, port 8501, 1 CPU and 2 GiB memory, and a read-write Azure Files NFS mount. The app
  keeps SQLite and report data on that share; do not scale out or deliberately
  overlap writers without first changing and validating the storage design.
- A scheduled Container Apps job backs up to separate storage. On the review
  date the four latest job executions reported success. A successful job is
  not the same as a tested restore; keep restore verification separate.
- The app uses an existing managed identity to pull its image. Its configured
  AI integration uses Azure Foundry. Preserve the app's identity, sign-in,
  mounts, configuration and secret references when updating an image.
- The review found HTTPS redirect, liveness and readiness probes, and an
  enabled tenant-restricted Microsoft sign-in that redirects unauthenticated
  visitors. The configuration checker and offline in-container host check each
  returned zero failures and warnings; the offline check did not exercise an
  actual AI request or validate an end-to-end user workflow.
- GitHub remains public at the time of this review. A private Azure DevOps
  project has an imported repository, including branches and history. Its
  `main` was set as the default and matched GitHub's main at import. **Import
  is a point-in-time copy, not synchronization or a deployment pipeline.**
- The GitHub Azure deployment workflow is separate from Azure Pipelines and
  requires its own deployment identity and settings. Do not assume that an
  imported `.github/workflows` directory runs in Azure DevOps. The Azure
  DevOps project had no configured service connection at review time.
- The existing Render and Azure data copies are separate. Do not infer a data
  cutover or sync from a source-code move, copy one store over the other, or
  retire either service without an explicit data-authority decision.

## GitHub editing with Azure DevOps deployment

The requested direction is a company-controlled private GitHub repository
accessible to approved developers and agents, Azure Pipelines for validation,
and an Azure Repos copy used for the Azure deployment. Approvals, the company
GitHub location and the connector's access still need confirmation. A private
mirror does not make the existing public GitHub repository private.

Use one authoritative editing direction: after approved GitHub changes, sync
the exact commit to Azure Repos through a narrowly scoped identity. Do not
force-push, silently overwrite Azure-only edits, copy private changes to the
public repository, or claim that pull requests, issues and secrets are Git
history. Stop on divergent refs and report the mismatch. Gate a production
release on a passing test result tied to the **same** full commit and confirm
the served build after deployment. Do not enable two-way mirroring.

### Guarded synchronization preparation

`.github/workflows/azure-repos-sync.yml` is disabled unless the repository
variable `AZURE_REPOS_SYNC_ENABLED` is explicitly set to `true`. When enabled,
it runs only after the GitHub `Tests` workflow succeeds for a push to this
repository's `main`. It checks out that exact full commit, checks that GitHub
`main` still names it, and fast-forwards the Azure Repos `main` only if its
current commit is already a known ancestor in the GitHub checkout. An unknown,
newer or divergent Azure commit stops the operation; the job never fetches
Azure-only history into GitHub and never force-pushes. It rechecks both refs
afterwards. Since GitHub and Azure cannot be locked as one transaction, a GitHub
push during synchronization can leave the previously tested commit in Azure;
the job reports that race and waits for the next successful current-head run.

The workflow requires an approved, federated identity with write access only
to the intended Azure Repos repository, and the private repository secrets
`AZURE_REPOS_SYNC_CLIENT_ID`, `AZURE_REPOS_SYNC_TENANT_ID`,
`AZURE_REPOS_SYNC_SUBSCRIPTION_ID` and `AZURE_REPOS_SYNC_URL`. Use the
credential-free HTTPS `dev.azure.com` repository URL for the last secret. The
Azure access token is masked and sent only to that host. The current public
GitHub origin is read without that Azure token; a future private GitHub origin
needs separately scoped GitHub read authentication. Configure and validate
this identity and sync in a nonproduction setting before enabling the variable.
The sync does not deploy an image or change Azure storage, backup or app
configuration. Azure promotion remains manual under the procedure below.

## Pipeline and access checklist

1. Have an authorized Azure administrator configure a federated service
   connection scoped to the intended resources and authorize the deployment
   pipeline specifically. The prior automatic attempt failed on role-assignment
   permissions; check for an orphaned registration before creating another.
2. Give the deployment identity access to update the app and backup job, check
   their state, and push/pull images in the current registry. For a registry
   using RBAC Registry Permissions, an effective Contributor grant at a scope
   covering the registry includes image push and pull; `AcrPush` is a narrower
   option when that access is otherwise absent. Registries using repository
   ABAC have different data-plane role requirements. Check the registry mode,
   effective role assignments and deny assignments before adding a role; see
   [Azure Container Registry built-in roles](https://learn.microsoft.com/en-us/azure/container-registry/container-registry-rbac-built-in-roles-directory-reference).
   Retain the app identity's existing pull access. Do not broaden Key Vault or
   customer-data access merely to deploy an unchanged image configuration.
3. Authorize the GitHub app and the sync identity for only the required
   repository. Keep production credentials away from untrusted pull requests.
4. Port the required checks to Azure Pipelines and publish results back to
   GitHub. Preserve risk-based tests, renderer and container checks, and a
   full-suite backstop; record skipped coverage. Use targeted pull-request
   checks, broader scheduled runs and appropriate full checks for shared or
   high-impact changes. Confirm the chosen gate before changing required checks.
5. Benchmark real workloads and job limits. One hosted job serializes test
   shards; simply moving all GitHub Actions jobs to Azure may be slower or
   exceed the hosted quota. Additional parallel jobs and self-hosted capacity
   require separate resource, security and cost decisions.
6. Test the full path on a synthetic change: GitHub PR and checks; merge and
   exact-SHA sync; Azure validation; image build; digest deployment; revision
   health; backup-job image; authenticated application smoke test; rollback.
   Confirm behavior on sync failure, stale runs and deployment failure.

## Manual release until automation is ready

Only the designated release operator may run the manual release from an
authorized Azure Cloud Shell. Use a clean checkout of a reviewed full SHA on
main with passing push Tests; do not download a standalone script or fetch a
helper from moving main. The release commit can be different but must also
have passing exact-SHA push Tests. This example contains placeholders only;
replace them privately, not in GitHub:

```bash
export AZURE_RELEASE_SCRIPT_SHA='<reviewed-full-sha>'
export AZURE_SUBSCRIPTION='<subscription-id>'
export AZURE_RESOURCE_GROUP='<app-resource-group>'
export AZURE_APP='<app-name>'
export AZURE_BACKUP_JOB='<confirmed-backup-job-name>'
export AZURE_DATA_RESOURCE_GROUP='<data-resource-group>' # omit if same as app
git checkout --detach "$AZURE_RELEASE_SCRIPT_SHA"
bash scripts/azure_release_cloud_shell.sh '<approved-release-full-sha>'
```

Before authorizing, check the app and the explicitly selected scheduled backup
job, their environment, immutable images and data/backup destinations in the
private operator session. Do not infer the intended job from list ordering.
The read-only mount plan resolves the serving revision's NFS/SMB volume mounts
through the actual environment ID, validates each share's resource identity
and protocol in the selected subscription and storage resource group, ignores
unmounted definitions and known ephemeral volumes, and refuses conflicting,
ambiguous or stale metadata. This version supports one explicitly selected
storage resource group for all mounted data shares; if the metadata does not
fit, stop rather than substituting another account or share. The resolver
requires management-plane metadata read and share snapshot permissions, not
storage account key access. Confirm the real CLI response shape and rights
privately with the read-only plan before using it for production.

The script rechecks the approved plan before snapshots and deployment, creates
and reads back a fresh snapshot receipt for every distinct mounted share, then
requires a successful fresh execution of the selected backup job before
building. It stamps the exact verified build checkout, deploys by registry
digest, checks the active ready revision and probes, checks protected signed-out
ingress, reconciles the backup job to the same digest, and requires a successful
backup with the new image. A signed-out HTTP check is not an authenticated Entra
session: sign in and verify About's full release SHA and an ordinary workflow
before attesting completion. Keep all operational identifiers, digests,
snapshot receipts and raw output in the approved private records.

If a snapshot or pre-release backup fails or is interrupted, no registry build
or app update may proceed. Inspect completed/uncertain operations privately;
never delete a successful snapshot or automatically replay an uncertain
mutation. Only after inspection may the operator authorize a fresh attempt,
which revalidates the current plan and takes new snapshots. If an app update
fails after changing the image, the script attempts one rollback to the
previous immutable image and verifies serving state. If the app updated but the
job update failed, inspect both images and reconcile the job to the verified
serving digest or perform an approved rollback; do not blindly rerun the
release. A post-release backup failure or unverified sign-in is not acceptance.
An image rollback does not undo writes to the data share. Use a quiet window
with a single release operator, avoiding concurrent storage/configuration or
deployment changes; a metadata recheck is not a distributed lock.

The former script enumerated all environment SMB definitions and did not
resolve an NFS mount. Do not use it for a release. The manual release is not
proof of the GitHub-to-Azure Repos synchronization, pipeline validation or
federated identity acceptance tracked separately in #1357. Keep those paths
disabled until independently authorized and validated.
