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

## Pipeline and access checklist

1. Have an authorized Azure administrator configure a federated service
   connection scoped to the intended resources and authorize the deployment
   pipeline specifically. The prior automatic attempt failed on role-assignment
   permissions; check for an orphaned registration before creating another.
2. Give the deployment identity access to update the app and backup job, check
   their state, and push/pull images in the current registry. On registries
   using registry-level RBAC, Contributor alone is not an image-push grant;
   `AcrPush` is one applicable data-plane role. Retain the app identity's
   existing pull access. Do not broaden Key Vault or customer-data access
   merely to deploy an unchanged image configuration.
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

Use `scripts/azure_release_cloud_shell.sh` from the authorized Azure session.
It checks exact-commit GitHub Tests, resolves the app's mounted NFS/SMB shares,
creates management-plane snapshots without retrieving account keys, builds an
image stamped with the commit, updates the app and backup job, and checks
revision health. If more than one job exists, set `AZURE_BACKUP_JOB` explicitly;
if the data account is in another resource group, set
`AZURE_DATA_RESOURCE_GROUP`. Verify the share snapshots and backup status
before touching production. An image rollback does not undo writes made to the
data share. Recheck the main head and the live app's About build identifier.

The former script enumerated all environment SMB definitions and did not
resolve an NFS mount. It could therefore miss the application data share or
attempt an unrelated share. Do not use that older version for a release.
