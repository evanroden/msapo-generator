#!/usr/bin/env bash
# One image for the two existing Docker acceptance jobs; synthetic data only.
set -euo pipefail
test "$(git rev-parse HEAD)" = "$VALIDATED_SHA"
image=msapo-azure-shadow-check
container=msapo-azure-shadow-smoke
resources=msapo-azure-shadow-resources
trap 'docker rm --force "$container" "$resources" >/dev/null 2>&1 || true' EXIT
time docker build --build-arg APP_GIT_COMMIT="$VALIDATED_SHA" --tag "$image" .
served="$(docker run --rm "$image" python -c 'from app.public_build import runtime_commit; print(runtime_commit())')"
test "$served" = "$VALIDATED_SHA"
docker run --rm --env EPC_DATA_DIR=/tmp/host-check-data \
  --env ANTHROPIC_API_KEY=test-key-not-used \
  --env SMARTSHEET_FORM_URL=https://example.invalid/form \
  --env EXPENSE_ACCOUNT_DIRECTORS_JSON='{}' \
  "$image" sh -c 'mkdir -p /tmp/host-check-data && python scripts/host_check.py --offline'
docker run --detach --name "$container" --env ANTHROPIC_API_KEY=test-key-not-used "$image"
healthy=false
for attempt in $(seq 1 36); do
    state=$(docker inspect --format='{{.State.Health.Status}}' "$container")
    if [ "$state" = healthy ]; then healthy=true; break; fi
    if [ "$state" = unhealthy ]; then break; fi
    sleep 5
done
if [ "$healthy" != true ]; then docker logs "$container"; exit 1; fi
docker rm --force "$container"
docker run --rm --memory=512m --memory-swap=512m --cpus=0.5 \
  --env ANTHROPIC_API_KEY=test-key-not-used \
  --entrypoint python "$image" scripts/qa_monthly_size_calibration.py
docker run --rm --memory=512m --memory-swap=512m --cpus=0.5 \
  --env MSAPO_OFFICE_PARALLEL=1 \
  --entrypoint python "$image" -c 'from app.office_conversion_admission import parallel_enabled; assert not parallel_enabled()'
docker run --name "$resources" --memory=512m --memory-swap=512m --cpus=0.5 \
  --env RESOURCE_REQUIRE_512_MB=1 --env MSAPO_OFFICE_PARALLEL=1 \
  --env ANTHROPIC_API_KEY=test-key-not-used \
  --entrypoint python "$image" scripts/qa_monthly_report_resources.py
test "$(docker inspect --format='{{.State.OOMKilled}}' "$resources")" = false
mkdir -p test-artifacts/monthly-native-master test-artifacts/a34-preview
docker cp "$resources":/tmp/monthly-synthetic-native-evidence/. test-artifacts/monthly-native-master/
docker run --rm --memory=512m --memory-swap=512m --cpus=0.5 \
  --env ANTHROPIC_API_KEY=test-key-not-used \
  --entrypoint python "$image" scripts/qa_a34_preview_tiers.py > test-artifacts/a34-preview/control.log
docker run --rm --memory=2048m --memory-swap=2048m --cpus=2 \
  --env MSAPO_PREVIEW_MEMORY_TIER=2 --env ANTHROPIC_API_KEY=test-key-not-used \
  --entrypoint python "$image" scripts/qa_a34_preview_tiers.py > test-artifacts/a34-preview/high.log
python scripts/qa_a34_compare_tiers.py test-artifacts/a34-preview/control.log test-artifacts/a34-preview/high.log
