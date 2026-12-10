# Azure Pipelines shadow validation — Refs #1357 #941

Do not register or enable this pipeline on the public repository. Configure the
approved private GitHub connection only after the separate access/sync decision.
No deployment or service connection is used by this definition. The existing
Actions workflows and required checks remain authoritative; this is not yet a
replacement gate. No production credentials, write tokens, customer evidence or
data mounts belong in a PR runner. Restrict the GitHub App and fork builds; use
a separate trusted release pipeline and exclusive deployment environment.

## Coverage and skips

| Existing Actions job | Azure shadow job | Condition |
| --- | --- | --- |
| Tests / select-pr-tests | Plan | All runs; compile exact head, use existing selector; force full on shared renderer/runtime/CI paths |
| Tests / pytest | Affected | Only successful affected plan |
| Tests / pytest-shards (0, 1, 2, 3, 4) | Shard0–Shard4 | Only successful full plan; existing duration partition; shard 4 exports Word/PDF |
| Tests / container | Container | Every successful plan; exact build stamp, offline host check and startup |
| Tests / monthly-report-resources | Container | Same image; 512 MiB calibration, parallel conversion refusal, resource journey, two A34 tiers |
| Monthly simplicity acceptance | Browser | Every successful plan; Chromium/WebKit and budgeted native browser test |
| Review U14 native and keyboard coverage | Browser | Every successful plan; synthetic PO/Expense keyboard and native output |
| Tests / Tests complete | Gate | All nine required plan/work results, exact expected successes and skips; partial success, failure or cancellation is not success |
| Deploy to Azure | Retained, not ported to live | Existing gate and reviewed manual release remain unchanged |

Main pushes, manual runs and weekly schedules use the full five-shard suite.
A narrow PR uses the existing direct-import selector and its documented
transitive limitation; the full main/scheduled backstop stays mandatory.
For GitHub PRs Azure checks out a synthetic merge ref. Plan validates the
queued merge SHA, resolves its two parents and cross-checks the source commit
variable when present. All work jobs detach to the exact source head. Retain
GitHub's merged-tree coverage; do not replace that check without comparing
merge-tree and source-head behavior. Non-PR validation tests its queued SHA.

GitHub's installed integration can publish overall and job Checks to the
associated PR. Registration and exact check-run SHA/context receipts have not
been demonstrated. Do not assume the merge ref and source head are
interchangeable. Before switching, verify both checks API association and
tested SHA on a synthetic PR; no custom PR script posts success. GitHub
branch-protection reads were denied by the connector, so the required vs
optional list has not been independently certified.

Other existing browser/native Actions remain active and are **not** replaced
by the two shadow browser harnesses: adaptive-workspaces, cover-photo-resources,
directory-retention-lifecycle, field-help, fixture-cleanup, mobile-sidebar,
monthly-a28-first-request, monthly-cover-template-fallback,
monthly-final-conversion, monthly-financial-pages, monthly-finished-pdf-viewer,
monthly-image-memory-a25, monthly-import-retention, monthly-issue-page-gallery,
monthly-live-qa, monthly-period-first-paint, monthly-preview-latency,
monthly-report-pricing-verify, monthly-review-direct, monthly-review-ticket,
monthly-scorecards-repeat, monthly-section-assembly, monthly-section-fingerprint,
monthly-warning-routes, monthly-workflow-upgrade, native-capital-row-cards,
pointer-controls, reviewed-work-orders, shared-archive-redeploy-readonly,
shared-fixture-redeploy-readonly, source-lazy-browser, source-verification-bundle,
training-source-review and training-two-browser. Preserve their existing
path/manual/main conditions; review each before migration. Never run hosted
private/readonly checks using an untrusted PR credential.

## Benchmarks

Historical GitHub control (one run per mode, not Azure results):

- Main full run 46326427906, f59b351199d0b55381a8d1bfd22bc309a84e05c5:
  183.03 min wall time. Five shard job times 25.10, 26.35, 24.45, 23.38,
  32.50 min (131.78 sum; 25.10 median; 1.39 max/min). Actual shard tests
  24.10, 25.37, 23.52, 22.33, 30.63 min. Renderer install 22–28 s and
  pip install 17–22 s per shard. First work job starts 57.32 min after
  run creation; gate starts 182.97 min after creation. Container/resource
  builds 90 and 69 s (separate runners).
- Affected PR run 46348559808, a772176bf197f8967db557ecc860c59d323a99e3:
  27.93 min wall time; selector 0.25 min, affected job 1.83 min, pytest
  4 s, renderer 33 s, pip 17 s. Container and resources 1.50 and 3.88 min;
  selector starts 20.65 min after run creation. Gate starts 27.85 min.
- Azure samples: zero hosted, zero cold/warm pairs. Timed steps and JUnit/
  synthetic artifacts are emitted by the definition. Compare like-for-like
  exact SHAs with at least three cold and three warm runs per selection;
  separately record queue time, runner minutes, cache hit, installs, shard
  counts/durations, browser and resource output, and final wall time.
- A single hosted slot serializes the five shards: the historical shard job
  sum alone is about 132 minutes before browser, container, plan and gate.
  The documented free private-project grant, when available, is one job,
  60 min/job and 1,800 min/month. No purchase is approved. Measure actual
  available slots and timeouts; 75/180-minute configured timeouts do not
  override the hosted grant. A failed/time-limited leg must fail the gate.
  Consider additional parallelism only after measured need and approval.

## Local/disposable proof

Run from the repository root:

    python -m unittest discover -s tests -p test_azure_pipeline_policy.py -v
    bash -n scripts/azure_pipeline_container.sh

The test matrix exercises conservative selection on a tiny real git fixture,
exact-head mismatch, strict job-result expectations, and a disposable release
adapter. The latter rejects wrong/stale SHA, divergence, failed or affected-only
validation, mutable tags and failed snapshot; verifies app/backup digest and
rollback after simulated health or backup failure. It is not an Azure deploy
implementation. The Container job builds the exact tested commit and checks
the runtime stamp, not a registry push or deployment receipt.

Release follow-up: use a separate pipeline sourced from synchronized Azure
Repos, not PR YAML. Authenticate the exact full validation run from the
approved pipeline identity (never trust a user-supplied receipt); compare both
main refs and checkout before building, acquire an exclusive environment lock,
protect actual mounted shares with the reviewed #1356 path, push and resolve
an immutable registry digest, recheck current tips before any mutation, retain
runtime identity/sign-in/mount/replica settings, prove authenticated health and
matching backup-job digest. Roll back both images on failure and verify the
restore; data rollback is a separate decision. No deploy target or federated
connection is authorized here. Keep all private identifiers and diagnostics
out of public artifacts.

Run links:
- https://github.com/evanroden/msapo-generator/actions/runs/46326427906
- https://github.com/evanroden/msapo-generator/actions/runs/46348559808
