#!/bin/sh
# Upgrade test with real-looking state: the owner demo world (localhost mocks) on an OLD image, then the NEW image on
# the same /config volume while the mocks keep their state. Checks: pre-migration backup, the new settings default
# off, the documented reset-password while serving right after the migration, an intact database afterwards, and the
# same results (torrents, candidates, statuses, reasons, actions) as the old version for the same world.
#   docker/dev/upgrade-world-test.sh OLD_IMAGE NEW_IMAGE   (e.g. arrjanitor:2.0.0-rc.1 arrjanitor:2.0.0-rc.2)
# No-migration mode: AJ_VIA=VIA_IMAGE first upgrades OLD -> VIA (with its migration and backup) and switches to report
# mode, then VIA -> NEW must start without a backup, a migration or any recovery, with the same results and settings.
#   AJ_VIA=arrjanitor:2.0.0-rc.2 docker/dev/upgrade-world-test.sh arrjanitor:rc1-6a5b552 arrjanitor:2.0.0-rc.3
# Uses the demo network and ports (127.0.0.1 only) and DELETES the demo's owner-world state (volume aj-demo-config).
# The mocks image is built from HEAD; the two app images are used as given.
set -eu
OLD="${1:?old image}"
NEW="${2:?new image}"
repo="$(cd "$(dirname "$0")/../.." && pwd)"
"$repo/docker/dev/rootless-docker.sh" start >/dev/null
eval "$("$repo/docker/dev/rootless-docker.sh" env)"
PY="${AJ_PYTHON:-$repo/backend/.venv/bin/python}"
W="$(mktemp -d "${TMPDIR:-/tmp}/aj-upgrade-world.XXXXXX")"
fail() {
	echo "FAIL: $*" >&2
	docker logs aj-demo 2>&1 | grep -v httpx | tail -20 >&2 || true
	exit 1
}
cleanup() {
	"$repo/docker/dev/demo.sh" stop >/dev/null 2>&1 || true
	rm -rf "$W"
}
trap cleanup EXIT
wait_healthy() {
	i=0
	until [ "$(docker inspect -f '{{.State.Health.Status}}' aj-demo 2>/dev/null)" = healthy ]; do
		i=$((i + 1))
		[ $i -lt 90 ] || fail "$1 not healthy after 90s"
		sleep 1
	done
}

ctx="$(mktemp -d "${TMPDIR:-/tmp}/aj-mocks-ctx.XXXXXX")"
git -C "$repo" archive HEAD | tar -x -C "$ctx"
docker build -q -t arrjanitor-mocks:dev --build-arg APP_IMAGE="$NEW" -f "$ctx/docker/dev/mocks.Dockerfile" "$ctx" >/dev/null
rm -rf "$ctx"
"$repo/docker/dev/demo.sh" reset >/dev/null
AJ_DEMO_IMAGE="$OLD" AJ_DEMO_NOBUILD=1 "$repo/docker/dev/demo.sh" start >/dev/null
token="$(docker logs aj-demo 2>&1 | sed -n 's/.*Setup token: \([^ ]*\).*/\1/p' | head -1)"
"$PY" "$repo/docker/dev/upgrade_world.py" seed "$token" "$W" || fail "seeding $OLD"
"$PY" "$repo/docker/dev/upgrade_world.py" snap "$W" "$W/old.json" --scan || fail "scan on $OLD"
echo "ok   $OLD: owner world, 5 sources, rule, exclusion, manual cap 4, one approved (executed), skipped, excluded"

swap_to() { # IMAGE: the app container on the same volume
	docker stop aj-demo >/dev/null
	docker rm aj-demo >/dev/null
	docker run -d --name aj-demo --label aj.world=owner --network aj-demo -p 127.0.0.1:18484:8484 -v aj-demo-config:/config \
		-e TZ=Etc/UTC --security-opt no-new-privileges "$1" >/dev/null
	wait_healthy "$1"
}
backups() { docker exec aj-demo sh -c 'ls -l --time-style=+%s /config/backups 2>/dev/null | grep "\.db$"' | awk '{print $5, $6, $7}'; }
if [ -n "${AJ_VIA:-}" ]; then
	swap_to "$AJ_VIA"
	docker logs aj-demo 2>&1 | grep -q 'database backed up to /config/backups/' || fail "no pre-migration backup on $AJ_VIA"
	docker logs aj-demo 2>&1 | grep -E 'database migrated' | sed 's/^.*INFO /ok   /'
	"$PY" "$repo/docker/dev/upgrade_world.py" mode "$W" report || fail "report mode on $AJ_VIA"
	"$PY" "$repo/docker/dev/upgrade_world.py" snap "$W" "$W/old.json" --scan || fail "scan on $AJ_VIA"
	bk_before="$(backups)"
	echo "ok   $OLD -> $AJ_VIA (report mode), backups: $(echo "$bk_before" | tr '\n' ';')"
	swap_to "$NEW"
	lg="$(docker logs aj-demo 2>&1)"
	! echo "$lg" | grep -E 'backed up|database migrated|restored|half-migrated|did not finish|marker' || fail "$NEW did more than start"
	[ "$(backups)" = "$bk_before" ] || fail "backups changed: $(backups | tr '\n' ';')"
	docker exec aj-demo sh -c 'ls /config' | grep -q -E 'migrating|failed-' && fail "marker or aside copy in /config"
	echo "ok   $AJ_VIA -> $NEW: no backup, no migration, no recovery; backups unchanged"
else
	swap_to "$NEW"
	docker logs aj-demo 2>&1 | grep -q 'database backed up to /config/backups/' || fail "no pre-migration backup"
	docker logs aj-demo 2>&1 | grep -E 'database migrated' | sed 's/^.*INFO /ok   /'
fi
echo 'upgrade-world-pw' | docker exec -i -u 99:100 aj-demo arrjanitor reset-password --password-stdin >/dev/null ||
	fail "reset-password while serving"
"$PY" "$repo/docker/dev/upgrade_world.py" snap "$W" "$W/new.json" --scan || fail "first scan on $NEW after reset-password"
"$PY" "$repo/docker/dev/upgrade_world.py" snap "$W" "$W/new2.json" --scan || fail "second scan on $NEW"
! docker logs aj-demo 2>&1 | grep -q 'malformed' || fail "'database disk image is malformed' in the log"
docker stop aj-demo >/dev/null
ic="$(docker run --rm -u 99:100 --entrypoint python -v aj-demo-config:/config "$NEW" -c \
	'import sqlite3; print(sqlite3.connect("/config/arrjanitor.db").execute("pragma integrity_check").fetchone()[0])' 2>&1 |
	tail -1)"
[ "$ic" = ok ] || fail "database damaged: $ic"
echo "ok   reset-password while serving the just-migrated database, two scans, integrity_check ok"
"$PY" "$repo/docker/dev/upgrade_world.py" cmp "$W/old.json" "$W/new2.json" || fail "results differ from $OLD"
echo "PASS upgrade with state $OLD -> ${AJ_VIA:+$AJ_VIA -> }$NEW"
