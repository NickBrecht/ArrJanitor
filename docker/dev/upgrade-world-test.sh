#!/bin/sh
# Upgrade test with real-looking state: the owner demo world (localhost mocks) on an OLD image, then the NEW image on
# the same /config volume while the mocks keep their state. Checks: pre-migration backup, new settings at their
# defaults, the documented reset-password while serving right after the migration, an intact database afterwards, the
# same results (torrents, candidates, statuses, reasons, actions) as the old version, history (runs, audit log) and
# decisions kept, nothing newly ready, nothing removed; then an approval given on OLD is executed as it was given.
#   docker/dev/upgrade-world-test.sh OLD_IMAGE NEW_IMAGE   (e.g. ghcr.io/nickbrecht/arrjanitor:2.0.0-rc.6 arrjanitor:2.1.0-rc.1)
# AJ_VIA=VIA_IMAGE upgrades OLD -> VIA -> NEW. If VIA and NEW have the same database revision, VIA is switched to
# report mode and NEW must start without a backup, a migration or any recovery.
#   AJ_VIA=arrjanitor:2.0.0-rc.4 docker/dev/upgrade-world-test.sh arrjanitor:rc1-6a5b552 arrjanitor:2.0.0-rc.5
# Own containers, network, volume and mocks image named aj-world-<pid>*, random ports on 127.0.0.1; the demo is not
# touched. The mocks come from HEAD (AJ_MOCKS_WORKTREE=1: from the working tree); the app images are used as given.
set -eu
OLD="${1:?old image}"
NEW="${2:?new image}"
repo="$(cd "$(dirname "$0")/../.." && pwd)"
"$repo/docker/dev/rootless-docker.sh" start >/dev/null
eval "$("$repo/docker/dev/rootless-docker.sh" env)"
PY="${AJ_PYTHON:-$repo/backend/.venv/bin/python}"
N="aj-world-$$"
W="$(mktemp -d "${TMPDIR:-/tmp}/aj-upgrade-world.XXXXXX")"
fail() {
	echo "FAIL: $*" >&2
	docker logs "$N" 2>&1 | grep -v httpx | tail -20 >&2 || true
	exit 1
}
cleanup() {
	docker rm -f -v "$N" "$N-mocks" >/dev/null 2>&1 || true
	docker volume rm "$N" >/dev/null 2>&1 || true
	docker network rm "$N" >/dev/null 2>&1 || true
	docker rmi "$N-mocks:tmp" >/dev/null 2>&1 || true
	rm -rf "$W"
}
trap cleanup EXIT
world() { "$PY" "$repo/docker/dev/upgrade_world.py" "$@"; }
port_of() { docker port "$1" "$2/tcp" | head -1 | sed 's/.*://'; }
run_app() { # IMAGE: the app container on the volume
	docker rm -f "$N" >/dev/null 2>&1 || true
	docker run -d --name "$N" --network "$N" -p 127.0.0.1::8484 -v "$N:/config" -e TZ=Etc/UTC \
		--health-interval=2s --health-start-period=60s --security-opt no-new-privileges "$1" >/dev/null
	i=0
	until [ "$(docker inspect -f '{{.State.Health.Status}}' "$N" 2>/dev/null)" = healthy ]; do
		i=$((i + 1))
		[ $i -lt 90 ] || fail "$1 not healthy after 90s"
		sleep 1
	done
	AJ_BASE="http://127.0.0.1:$(port_of "$N" 8484)/api/v1"
	export AJ_BASE
}
swap_to() {
	docker stop "$N" >/dev/null
	run_app "$1"
}
revision() { docker exec "$N" python -c 'import sqlite3; print(sqlite3.connect("file:/config/arrjanitor.db?mode=ro", uri=True).execute("select version_num from alembic_version").fetchone()[0])'; }
backups() { docker exec "$N" sh -c 'ls -l --time-style=+%s /config/backups 2>/dev/null | grep "\.db$"' | awk '{print $5, $6, $7}'; }
migrated() { # IMAGE: the start migrated, after a verified backup, without any recovery
	lg="$(docker logs "$N" 2>&1)"
	echo "$lg" | grep -q 'database backed up to /config/backups/' || fail "no pre-migration backup on $1"
	! echo "$lg" | grep -E 'restored|half-migrated|did not finish' || fail "$1 did more than migrate"
	echo "$lg" | grep -E 'database migrated' | sed 's/^.*INFO /ok   /'
}

ctx="$(mktemp -d "${TMPDIR:-/tmp}/aj-mocks-ctx.XXXXXX")"
mkdir -p "$ctx/backend"
if [ "${AJ_MOCKS_WORKTREE:-0}" = 1 ]; then
	cp -R "$repo/backend/mocks" "$ctx/backend/"
else
	git -C "$repo" archive HEAD backend/mocks | tar -x -C "$ctx"
fi
docker build -q -t "$N-mocks:tmp" --build-arg APP_IMAGE="$NEW" -f "$repo/docker/dev/mocks.Dockerfile" "$ctx" >/dev/null
rm -rf "$ctx"
docker network create "$N" >/dev/null
docker volume create "$N" >/dev/null
docker run -d --name "$N-mocks" --network "$N" -p 127.0.0.1::18112 -p 127.0.0.1::18080 "$N-mocks:tmp" \
	--scenario demo --host 0.0.0.0 --ports default --kinds sonarr,radarr,deluge,qbittorrent,plex >/dev/null
AJ_MOCKS="http://$N-mocks"
AJ_CTL="deluge=http://127.0.0.1:$(port_of "$N-mocks" 18112) qbittorrent=http://127.0.0.1:$(port_of "$N-mocks" 18080)"
export AJ_MOCKS AJ_CTL

run_app "$OLD"
token="$(docker exec "$N" cat /config/setup-token)"
world seed "$token" "$W" || fail "seeding $OLD"
world snap "$W" "$W/old.json" --scan || fail "scan on $OLD"
echo "ok   $OLD: owner world, 5 sources, rule, exclusion, manual; executed, skipped, excluded, returned, open approval"

if [ -n "${AJ_VIA:-}" ]; then
	swap_to "$AJ_VIA"
	migrated "$AJ_VIA"
	via_rev="$(revision)"
	new_rev="$(docker run --rm --entrypoint python "$NEW" -c 'import arrjanitor, glob, os
print(max(os.path.basename(f)[:4] for f in glob.glob(os.path.dirname(arrjanitor.__file__) + "/db/migrations/versions/0*.py")))')"
	[ "$via_rev" != "$new_rev" ] || world mode "$W" report || fail "report mode on $AJ_VIA"
	world snap "$W" "$W/old.json" --scan || fail "scan on $AJ_VIA"
	bk_before="$(backups)"
	echo "ok   $OLD -> $AJ_VIA, backups: $(echo "$bk_before" | tr '\n' ';')"
	swap_to "$NEW"
	if [ "$via_rev" = "$new_rev" ]; then
		lg="$(docker logs "$N" 2>&1)"
		! echo "$lg" | grep -E 'backed up|database migrated|restored|half-migrated|did not finish|marker' || fail "$NEW did more than start"
		[ "$(backups)" = "$bk_before" ] || fail "backups changed: $(backups | tr '\n' ';')"
		echo "ok   $AJ_VIA -> $NEW: no backup, no migration, no recovery; backups unchanged"
	else
		migrated "$NEW"
	fi
else
	swap_to "$NEW"
	migrated "$NEW"
fi
docker exec "$N" sh -c 'ls /config' | grep -q -E 'migrating|failed-' && fail "marker or aside copy in /config"
echo 'upgrade-world-pw' | docker exec -i -u 99:100 "$N" arrjanitor reset-password --password-stdin >/dev/null ||
	fail "reset-password while serving"
world snap "$W" "$W/new.json" --scan || fail "first scan on $NEW after reset-password"
world snap "$W" "$W/new2.json" --scan || fail "second scan on $NEW"
! docker logs "$N" 2>&1 | grep -q 'malformed' || fail "'database disk image is malformed' in the log"
docker stop "$N" >/dev/null
ic="$(docker run --rm -i -u 99:100 --entrypoint python -v "$N:/config" "$NEW" - 2>&1 <<'PY' | tail -1
import sqlite3
c = sqlite3.connect("/config/arrjanitor.db")
tabs = {r[0] for r in c.execute("select name from sqlite_master where type='table'")}
n = 0
if "unregistered_watch" in tabs:  # setting off: nothing about trackers is stored (SPEC 5.7)
    n = c.execute("select count(*) from unregistered_watch").fetchone()[0]
    n += c.execute("select count(*) from torrent where tracker_status <> '[]' or tracker_count is not null").fetchone()[0]
    n += c.execute("select count(*) from candidate where kind <> 'superseded' or unregistered is not null and unregistered <> 'null'").fetchone()[0]
print(c.execute("pragma integrity_check").fetchone()[0], n, "tracker rows")
PY
)"
[ "$ic" = "ok 0 tracker rows" ] || fail "database after the upgrade: $ic"
echo "ok   reset-password while serving the just-migrated database, two scans, integrity_check ok, no tracker data"
world cmp "$W/old.json" "$W/new.json" "$W" || fail "results of the first scan differ from ${AJ_VIA:-$OLD}"
world cmp "$W/old.json" "$W/new2.json" "$W" || fail "results of the second scan differ from ${AJ_VIA:-$OLD}"
run_app "$NEW"
if [ "$(world cmp "$W/old.json" "$W/new.json" "$W" | grep -c "'mode': 'manual'")" = 1 ]; then
	world finish "$W" "$W/old.json" || fail "the approval from before the upgrade"
fi
echo "PASS upgrade with state $OLD -> ${AJ_VIA:+$AJ_VIA -> }$NEW"
