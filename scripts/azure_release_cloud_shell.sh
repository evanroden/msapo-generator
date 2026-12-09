#!/usr/bin/env bash
# Manual release from a clean, reviewed checkout. Never execute a downloaded
# standalone script or fetch a different revision of the snapshot helper.
set -Eeuo pipefail
ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
API=https://api.github.com/repos/evanroden/msapo-generator
REPO=https://github.com/evanroden/msapo-generator.git
STEP=selection
WORK=
trap 'rc=$?; if [ "$rc" -ne 0 ]; then printf "Release blocked at %s (exit %s). Inspect private state before retrying; do not blindly repeat mutations.\n" "$STEP" "$rc" >&2; fi; if [ -n "$WORK" ]; then rm -rf -- "$WORK"; fi' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
stop() { echo "Stopped: $*" >&2; exit 1; }
json() { python3 -c "import json,sys; d=json.load(sys.stdin); print($1)"; }
for setting in AZURE_SUBSCRIPTION AZURE_RESOURCE_GROUP AZURE_APP AZURE_BACKUP_JOB AZURE_RELEASE_SCRIPT_SHA; do
  [ -n "${!setting:-}" ] || stop "Set $setting explicitly."
done
SUB=$AZURE_SUBSCRIPTION
RG=$AZURE_RESOURCE_GROUP
APP=$AZURE_APP
JOB=$AZURE_BACKUP_JOB
CONTROL=$AZURE_RELEASE_SCRIPT_SHA
COMMIT=${1:-}
[ "$#" -eq 1 ] && [[ "$COMMIT" =~ ^[0-9a-f]{40}$ && "$CONTROL" =~ ^[0-9a-f]{40}$ ]] || stop 'Specify full approved release and reviewed script SHAs.'
[[ "$SUB" =~ ^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$ ]] || stop 'Set the exact subscription ID.'
[[ "$APP" =~ ^[a-z][a-z0-9-]+$ && "$JOB" =~ ^[a-z][a-z0-9-]+$ ]] || stop 'Invalid app or backup job selection.'
[ "$(git -C "$ROOT" rev-parse HEAD)" = "$CONTROL" ] || stop 'Checkout is not the reviewed script SHA.'
git -C "$ROOT" ls-files --error-unmatch scripts/azure_release_cloud_shell.sh scripts/azure_snapshot.py >/dev/null
git -C "$ROOT" diff --quiet HEAD -- scripts/azure_release_cloud_shell.sh scripts/azure_snapshot.py || stop 'Release scripts have local changes.'

check_commit() {
  local sha=$1 status passed
  status=$(curl -fsSL "$API/compare/$sha...main" | json "d['status']") || return 1
  case "$status" in ahead|identical) ;; *) return 1 ;; esac
  passed=$(curl -fsSL "$API/actions/workflows/tests.yml/runs?head_sha=$sha&branch=main&event=push&status=success" | json "d['total_count']") || return 1
  [[ "$passed" =~ ^[0-9]+$ ]] && [ "$passed" -gt 0 ]
}
STEP=approved-commits
check_commit "$CONTROL" && check_commit "$COMMIT" || stop 'Reviewed script and release commits must be on main with passing push Tests.'
azure() { az "$@" --subscription "$SUB" --only-show-errors; }
app_value() { azure containerapp show -n "$APP" -g "$RG" --query "$1" -o tsv; }
job_value() { azure containerapp job show -n "$JOB" -g "$RG" --query "$1" -o tsv; }
pinned() { [[ "$1" =~ ^[a-z0-9]+\.azurecr\.io/[a-z0-9._/-]+@sha256:[0-9a-f]{64}$ ]]; }

STEP=app-and-backup-selection
ENVID=$(app_value 'properties.environmentId || properties.managedEnvironmentId')
JOB_ENV=$(job_value 'properties.environmentId || properties.managedEnvironmentId')
[ -n "$ENVID" ] && [ "${ENVID,,}" = "${JOB_ENV,,}" ] || stop 'Backup job is not in the app environment.'
[ "$(job_value 'properties.configuration.triggerType')" = Schedule ] || stop 'Selected backup job is not scheduled.'
[ "$(app_value 'length(properties.template.containers)')" = 1 ] && [ "$(job_value 'length(properties.template.containers)')" = 1 ] || stop 'Expected one app and one backup job container.'
[ "$(app_value 'properties.template.scale.minReplicas')" = 1 ] && [ "$(app_value 'properties.template.scale.maxReplicas')" = 1 ] || stop 'Expected the single-writer replica configuration.'
CURRENT=$(app_value 'properties.template.containers[0].image')
JOB_CURRENT=$(job_value 'properties.template.containers[0].image')
OLD_READY=$(app_value 'properties.latestReadyRevisionName')
pinned "$CURRENT" && pinned "$JOB_CURRENT" && [ -n "$OLD_READY" ] || stop 'App and backup job must use immutable images with a ready revision.'
[ "$CURRENT" = "$JOB_CURRENT" ] || stop 'App and backup job images differ. Reconcile the previous partial release before retrying.'
FQDN=$(app_value 'properties.configuration.ingress.fqdn')
[[ "$FQDN" =~ ^[a-zA-Z0-9.-]+$ ]] || stop 'Missing or invalid HTTPS origin.'
REG=${CURRENT%%.azurecr.io*}
IMGREPO=${CURRENT#*.azurecr.io/}; IMGREPO=${IMGREPO%%@*}

# Read only probe and authentication flags, not secret references or values.
security_check() {
  local probes auth action aad status
  probes=$(app_value 'properties.template.containers[0].probes[].type') || return 1
  grep -qx Liveness <<< "$probes" && grep -qx Readiness <<< "$probes" || return 1
  auth=$(azure containerapp auth show -n "$APP" -g "$RG" --query 'properties.platform.enabled' -o tsv) || return 1
  aad=$(azure containerapp auth show -n "$APP" -g "$RG" --query 'properties.identityProviders.azureActiveDirectory.enabled' -o tsv) || return 1
  action=$(azure containerapp auth show -n "$APP" -g "$RG" --query 'properties.globalValidation.unauthenticatedClientAction' -o tsv) || return 1
  [ "${auth,,}" = true ] && [ "${aad,,}" = true ] || return 1
  case "$action" in Return401|Return403|RedirectToLoginPage) ;; *) return 1 ;; esac
  status=$(curl -sS -o /dev/null -w '%{http_code}' --max-time 30 "https://$FQDN/") || return 1
  case "$status" in 302|303|401|403) return 0 ;; *) return 1 ;; esac
}
selection_check() {
  local env_now job_env_now
  env_now=$(app_value 'properties.environmentId || properties.managedEnvironmentId') || return 1
  job_env_now=$(job_value 'properties.environmentId || properties.managedEnvironmentId') || return 1
  [ "${env_now,,}" = "${ENVID,,}" ] && [ "${job_env_now,,}" = "${ENVID,,}" ] &&
    [ "$(job_value 'properties.configuration.triggerType')" = Schedule ] &&
    [ "$(app_value 'properties.template.containers[0].image')" = "$CURRENT" ] &&
    [ "$(job_value 'properties.template.containers[0].image')" = "$JOB_CURRENT" ] &&
    [ "$(app_value 'properties.latestReadyRevisionName')" = "$OLD_READY" ] &&
    [ "$(app_value 'properties.template.scale.minReplicas')" = 1 ] &&
    [ "$(app_value 'properties.template.scale.maxReplicas')" = 1 ]
}
STEP=pre-release-security
security_check || stop 'Expected probes and protected signed-out ingress.'
SNAPSHOT_ARGS=(--subscription "$SUB" --resource-group "$RG" --app "$APP")
if [ -n "${AZURE_DATA_RESOURCE_GROUP:-}" ]; then SNAPSHOT_ARGS+=(--storage-resource-group "$AZURE_DATA_RESOURCE_GROUP"); fi
snapshot() { python3 "$ROOT/scripts/azure_snapshot.py" "${SNAPSHOT_ARGS[@]}" "$@"; }
STEP=mount-plan
PLAN=$(snapshot --plan-only)
[[ "$PLAN" =~ ^[0-9a-f]{64}$ ]] || stop 'Invalid mount plan.'
echo "Reviewed release script: $CONTROL"
echo "Approved release commit: $COMMIT (Tests passed)"
echo "App: $APP; resource group: $RG; backup job: $JOB; subscription: $SUB"
echo "Previous image: $CURRENT"
read -r -p 'Type yes to snapshot the mounted data, run a backup, build and deploy: ' OK
[ "$OK" = yes ] || stop 'Operator did not authorize the release.'

# Gate before any app or registry mutation. Never reuse an old snapshot receipt.
STEP=snapshot
selection_check || stop 'App or backup job changed before snapshots.'
snapshot --expected-plan "$PLAN"
run_backup() {
  local execution state i
  execution=$(azure containerapp job start -n "$JOB" -g "$RG" --query name -o tsv) || return 1
  [[ "$execution" == "$JOB-"* && "$execution" =~ ^[a-z0-9-]+$ ]] || return 1
  for i in $(seq 1 60); do
    state=$(azure containerapp job execution show -n "$JOB" -g "$RG" --job-execution-name "$execution" --query properties.status -o tsv) || return 1
    case "$state" in Succeeded) echo 'Backup gate: execution succeeded.'; return 0 ;; Failed|Stopped|Degraded) return 1 ;; esac
    sleep 15
  done
  return 1
}
STEP=pre-release-backup
selection_check || stop 'App or backup job changed before backup.'
run_backup || stop 'Fresh backup did not succeed. No build or app update attempted.'
STEP=build
[ "$(snapshot --plan-only)" = "$PLAN" ] || stop 'Mount plan changed after protection.'
WORK=$(mktemp -d)
git clone -q "$REPO" "$WORK/src"
git -C "$WORK/src" checkout -q --detach "$COMMIT"
[ "$(git -C "$WORK/src" rev-parse HEAD)" = "$COMMIT" ] || stop 'Build checkout is not the approved commit.'
azure acr build -r "$REG" -t "$IMGREPO:$COMMIT" --timeout 3600 \
  --build-arg APP_GIT_COMMIT="$COMMIT" --build-arg PUBLIC_SITE_ORIGIN="https://$FQDN" "$WORK/src"
DIGEST=$(azure acr repository show -n "$REG" --image "$IMGREPO:$COMMIT" --query digest -o tsv)
IMAGE="$REG.azurecr.io/$IMGREPO@$DIGEST"
pinned "$IMAGE" || stop 'Registry did not return an immutable digest.'
STEP=pre-update-recheck
check_commit "$COMMIT" || stop 'Release SHA is no longer eligible.'
[ "$(snapshot --plan-only)" = "$PLAN" ] || stop 'Mount plan changed before deployment.'
selection_check || stop 'App or job changed during release.'

wait_revision() {
  local suffix=$1 image=$2 revision="$APP--$1" state i
  for i in $(seq 1 60); do
    state=$(azure containerapp revision show -n "$APP" -g "$RG" --revision "$revision" \
      --query '[properties.active,properties.provisioningState,properties.healthState,properties.runningState,properties.trafficWeight,properties.replicas]' -o json 2>/dev/null) || state='[]'
    if [ "$(printf '%s' "$state" | json "d == [True, 'Provisioned', 'Healthy', 'Running', 100, 1] or d == [True, 'Provisioned', 'Healthy', 'RunningAtMaxScale', 100, 1]")" = True ] &&
       [ "$(app_value 'properties.latestReadyRevisionName')" = "$revision" ] &&
       [ "$(app_value 'properties.template.containers[0].image')" = "$image" ]; then
      return 0
    fi
    sleep 15
  done
  return 1
}
update_app() { azure containerapp update -n "$APP" -g "$RG" --image "$1" --revision-suffix "$2" -o none; }
STEP=app-update
SUFFIX="c${COMMIT:0:12}-$(date +%s)"
if ! update_app "$IMAGE" "$SUFFIX" || ! wait_revision "$SUFFIX" "$IMAGE" || ! security_check; then
  STEP=app-rollback
  observed=$(app_value 'properties.template.containers[0].image') || stop 'App state is unknown. Operator recovery required.'
  if [ "$observed" = "$CURRENT" ] && [ "$(app_value 'properties.latestReadyRevisionName')" = "$OLD_READY" ]; then
    stop 'Update did not replace the previous image; verify its serving state before retrying.'
  fi
  [ "$observed" = "$IMAGE" ] || stop 'Unexpected image after update; operator recovery required.'
  BACK="back-$(date +%s)"
  update_app "$CURRENT" "$BACK" && wait_revision "$BACK" "$CURRENT" && security_check || stop 'Rollback not verified; operator recovery required.'
  stop 'New revision failed; previous image verified serving. Backup job was not changed.'
fi
STEP=backup-job-update
if ! azure containerapp job update -n "$JOB" -g "$RG" --image "$IMAGE" -o none ||
   [ "$(job_value 'properties.template.containers[0].image')" != "$IMAGE" ]; then
  stop 'App serves the new digest; backup job state is unverified. Inspect and reconcile its image; do not redeploy blindly.'
fi
STEP=post-release-backup
run_backup || stop 'App and job images updated, but the new backup execution did not succeed. Operator recovery required.'
STEP=operator-smoke
# The signed-out check is not an authenticated Entra session. The operator
# must verify actual sign-in and the About commit before calling it accepted.
echo 'Image, ready revision, signed-out protection and backup execution verified.'
echo 'Sign in with Entra; verify About shows the full approved SHA and an ordinary workflow opens.'
read -r -p 'Type verified only after completing the authenticated smoke check: ' CHECK
[ "$CHECK" = verified ] || stop 'Authenticated smoke check not attested; release not accepted.'
echo "Release accepted for commit $COMMIT. Previous image retained for operator rollback."
