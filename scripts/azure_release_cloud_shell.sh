#!/usr/bin/env bash
# Put a tested main commit on the Azure app, by hand, from Azure Cloud Shell.
#
# For when the GitHub deploy cannot sign in to Azure yet. Works from the
# Cloud Shell in the Azure mobile app or in a browser, signed in as you:
#
#   curl -fsSLo release.sh https://raw.githubusercontent.com/evanroden/msapo-generator/main/scripts/azure_release_cloud_shell.sh
#   bash release.sh            # main's newest commit
#   bash release.sh <commit>   # or one commit on main
#
# It refuses a commit whose Tests run did not pass, shows what it will do and
# changes nothing until you type yes. Then it snapshots the data share, builds
# the image in the registry the app already uses (Cloud Shell has no Docker,
# so the build runs in Azure), updates the app, waits until the new revision
# is healthy (putting the old image back if it is not) and moves the backup
# job to the same image. Last, it offers the storage check
# (scripts/host_check.py) inside the running app.
set -euo pipefail
REPO=evanroden/msapo-generator
APP=${AZURE_APP:-ca-msapo}
API=https://api.github.com/repos/$REPO

json() { python3 -c "import json,sys; d=json.load(sys.stdin); print($1)"; }

COMMIT=$(curl -fsSL "$API/commits/${1:-main}" | json "d['sha']")
STATUS=$(curl -fsSL "$API/compare/$COMMIT...main" | json "d['status']")
case "$STATUS" in ahead|identical) ;; *) echo "Stopped: $COMMIT is not on main."; exit 1 ;; esac
PASSED=$(curl -fsSL "$API/actions/workflows/tests.yml/runs?head_sha=$COMMIT&branch=main&event=push&status=success" | json "d['total_count']")
[ "$PASSED" -gt 0 ] || { echo "Stopped: Tests has not passed on $COMMIT yet. Nothing changed."; exit 1; }

RG=$(az containerapp list --query "[?name=='$APP'].resourceGroup | [0]" -o tsv)
[ -n "$RG" ] || { echo "Stopped: no app named $APP in this subscription."; exit 1; }
CURRENT=$(az containerapp show -n "$APP" -g "$RG" --query "properties.template.containers[0].image" -o tsv)
ENVID=$(az containerapp show -n "$APP" -g "$RG" --query "properties.managedEnvironmentId" -o tsv)
JOB=${AZURE_BACKUP_JOB:-}
if [ -z "$JOB" ]; then
  JOB_NAMES=$(az containerapp job list -g "$RG" --query "[].name" -o tsv)
  mapfile -t JOBS <<< "$JOB_NAMES"
  [ "${#JOBS[@]}" -eq 1 ] && [ -n "${JOBS[0]}" ] || { echo "Stopped: set AZURE_BACKUP_JOB to the backup job's name."; exit 1; }
  JOB=${JOBS[0]}
fi
az containerapp job show -n "$JOB" -g "$RG" --query name -o tsv >/dev/null

echo "App:          $APP (group $RG)"
echo "Running now:  $CURRENT"
echo "Will deploy:  main commit ${COMMIT:0:12} (Tests passed)"
echo "Backup job:   $JOB"
read -r -p 'Type yes to snapshot the data share, build and deploy: ' OK
[ "$OK" = "yes" ] || { echo "Stopped. Nothing changed."; exit 1; }

# 1. Snapshot only the app's mounted Azure file shares. This handles NFS and
# SMB through the management plane, without reading account keys. The helper
# comes from current main even when releasing an older tested commit.
WORK=$(mktemp -d)
git clone -q "https://github.com/$REPO.git" "$WORK/src"
SNAPSHOT_ARGS=(--resource-group "$RG" --app "$APP" --environment "${ENVID##*/}")
if [ -n "${AZURE_DATA_RESOURCE_GROUP:-}" ]; then
  SNAPSHOT_ARGS+=(--storage-resource-group "$AZURE_DATA_RESOURCE_GROUP")
fi
python3 "$WORK/src/scripts/azure_snapshot.py" "${SNAPSHOT_ARGS[@]}"

# 2. Build that exact commit in the registry.
REG=${CURRENT%%.azurecr.io*}
IMGREPO=${CURRENT#*.azurecr.io/}; IMGREPO=${IMGREPO%%@*}; IMGREPO=${IMGREPO%%:*}
ORIGIN=https://$(az containerapp show -n "$APP" -g "$RG" --query "properties.configuration.ingress.fqdn" -o tsv)
SHORT=${COMMIT:0:12}
git -C "$WORK/src" checkout -q "$COMMIT"
az acr build -r "$REG" -t "$IMGREPO:$SHORT" --timeout 3600 \
  --build-arg APP_GIT_COMMIT="$COMMIT" --build-arg PUBLIC_SITE_ORIGIN="$ORIGIN" "$WORK/src"
DIGEST=$(az acr repository show -n "$REG" --image "$IMGREPO:$SHORT" --query digest -o tsv)
IMAGE="$REG.azurecr.io/$IMGREPO@$DIGEST"

# 3. Deploy it (settings stay as they are); put the old image back if it never gets healthy.
SUFFIX="c$SHORT-$(date +%s)"
az containerapp update -n "$APP" -g "$RG" --image "$IMAGE" --revision-suffix "$SUFFIX" -o none
STATE=""
for i in $(seq 1 60); do
  STATE=$(az containerapp revision show -n "$APP" -g "$RG" --revision "$APP--$SUFFIX" \
    --query "properties.healthState" -o tsv 2>/dev/null || true)
  echo "health: ${STATE:-starting}"; [ "$STATE" = "Healthy" ] && break; sleep 15
done
if [ "$STATE" != "Healthy" ]; then
  echo "The new version did not become healthy; putting the previous image back."
  az containerapp update -n "$APP" -g "$RG" --image "$CURRENT" --revision-suffix "back-$(date +%s)" -o none
  echo "Stopped. The app runs the previous image again: $CURRENT"
  exit 1
fi

# 4. Keep the nightly backup on the same image.
az containerapp job update -n "$JOB" -g "$RG" --image "$IMAGE" -o none
echo "Done. Main commit $SHORT is live on Azure."
echo "Previous image (to go back): $CURRENT"

# 5. Optional: check storage, locks and settings inside the running app.
read -r -p 'Type check to run the storage check in the app now (anything else skips): ' CHECK
if [ "$CHECK" = "check" ]; then
  az containerapp exec -n "$APP" -g "$RG" --command "python scripts/host_check.py"
fi
