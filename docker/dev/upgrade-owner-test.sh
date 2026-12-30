#!/bin/sh
# Upgrade with the state of a real installation (counts only): manual mode, 3,608 torrents, 12 done, 6 pending approval,
# 38 waiting. Nothing may be approved or removed by the upgrade, nor by the first daily checks. See owner_state.py.
#   docker/dev/upgrade-owner-test.sh OLD_IMAGE NEW_IMAGE   (OLD: 2.0.0-rc.5 or later, e.g. the published image)
# AJ_OWNER_NO_DAILY=1 for a NEW image without the daily check (before 2.0.0-rc.6). Mocks from this checkout.
set -eu
OLD="${1:?old image}"
NEW="${2:?new image}"
repo="$(cd "$(dirname "$0")/../.." && pwd)"
"$repo/docker/dev/rootless-docker.sh" start >/dev/null
eval "$("$repo/docker/dev/rootless-docker.sh" env)"
PY="${AJ_PYTHON:-$repo/backend/.venv/bin/python}"
W="$(mktemp -d "${TMPDIR:-/tmp}/aj-owner.XXXXXX")"
M="aj-owner-mocks-$$:tmp"
trap 'docker rmi "$M" >/dev/null 2>&1 || true; rm -rf "$W"' EXIT
mkdir -p "$W/ctx/backend" && cp -R "$repo/backend/mocks" "$W/ctx/backend/"
docker build -q -t "$M" --build-arg APP_IMAGE="$NEW" -f "$repo/docker/dev/mocks.Dockerfile" "$W/ctx" >/dev/null
PYTHONPATH="$repo/backend/mocks" "$PY" "$repo/docker/dev/owner_state.py" world "$W/world.json"
chmod 755 "$W" && chmod 644 "$W/world.json"
clock="$repo/backend/tests/e2e/clock"
[ "${AJ_OWNER_NO_DAILY:-0}" = 0 ] || clock=""
PYTHONPATH="$repo/backend/mocks" "$PY" "$repo/docker/dev/owner_state.py" run "$OLD" "$NEW" "$M" "$W/world.json" ${clock:+"$clock"}
