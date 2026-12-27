#!/bin/sh
# Upgrade-path test: create state with an OLD image, then start a NEW image on the same /config volume.
# Checks: migrations run with a pre-migration backup in /config/backups, the account, settings, sources and rules
# survive, new settings get their defaults, files stay private and owned by the app user, and the old database is
# still a valid copy for a rollback.
#   docker/dev/upgrade-test.sh OLD_IMAGE NEW_IMAGE      (e.g. arrjanitor:rc1-round5 arrjanitor:2.0.0-rc.1)
# Publishes on 127.0.0.1 only; uses a throwaway volume; talks to no service (the instance URL is never contacted).
set -eu
OLD="${1:?old image}"
NEW="${2:?new image}"
NAME="aj-upgrade-$$"
VOL="aj-upgrade-$$"
PORT="${AJ_UPGRADE_PORT:-18498}"
BASE="http://127.0.0.1:$PORT/api/v1"
JAR="$(mktemp)"
fail() {
	echo "FAIL: $*" >&2
	docker logs "$NAME" 2>&1 | tail -20 >&2 || true
	exit 1
}
cleanup() {
	docker rm -f "$NAME" >/dev/null 2>&1 || true
	docker volume rm "$VOL" >/dev/null 2>&1 || true
	rm -f "$JAR"
}
trap cleanup EXIT
run() {
	docker run -d --name "$NAME" -p "127.0.0.1:$PORT:8484" -e PUID=99 -e PGID=100 \
		--health-interval=2s --health-start-period=60s -v "$VOL:/config" "$1" >/dev/null
	wait_healthy "$1"
}
wait_healthy() {
	i=0
	until [ "$(docker inspect -f '{{.State.Health.Status}}' "$NAME")" = healthy ]; do
		i=$((i + 1))
		[ $i -lt 90 ] || fail "$1 not healthy after 90s"
		sleep 1
	done
}
revision() { docker exec "$NAME" python -c 'import sqlite3; print(sqlite3.connect("file:/config/arrjanitor.db?mode=ro", uri=True).execute("select version_num from alembic_version").fetchone()[0])'; }
api() { # METHOD PATH [JSON]
	csrf="$(curl -s -b "$JAR" "$BASE/auth/state" | sed -n 's/.*"csrf_token":"\([^"]*\)".*/\1/p')"
	curl -s -b "$JAR" -c "$JAR" -X "$1" -H 'content-type: application/json' -H "X-CSRF-Token: $csrf" ${3:+-d "$3"} "$BASE$2"
}

run "$OLD"
token="$(docker exec "$NAME" cat /config/setup-token)"
curl -s -c "$JAR" -X POST "$BASE/auth/setup" -H 'content-type: application/json' \
	-d "{\"username\":\"owner\",\"password\":\"upgrade-test-pw\",\"setup_token\":\"$token\"}" | grep -q csrf_token ||
	fail "setup on $OLD"
api PATCH /settings '{"mode":"manual","max_actions_per_run":4}' | grep -q '"mode":"manual"' || fail "settings on $OLD"
api POST /instances '{"kind":"sonarr","name":"Sonarr","url":"http://sonarr.invalid:8989","api_key":"upgrade-test-key"}' |
	grep -q '"id"' || fail "instance on $OLD"
api POST /rules '{"name":"PrivateHD","priority":10,"tracker_patterns":["tracker.privatehd.example"],"min_seed_time_hours":720,"min_ratio":2,"seed_requirement":"all","grace_hours":96,"action":"remove_keep_data","enabled":true}' |
	grep -q '"id"' || fail "rule on $OLD"
old_rev="$(revision)"
echo "ok   $OLD: setup, manual mode, cap 4, one instance, one rule; database revision $old_rev"
docker rm -f "$NAME" >/dev/null

run "$NEW"
new_rev="$(revision)"
[ "$new_rev" != "$old_rev" ] || fail "no migration ran ($old_rev)"
docker logs "$NAME" 2>&1 | grep -q "database migrated $old_rev -> $new_rev" || fail "no 'database migrated' log line"
backup="$(docker exec "$NAME" sh -c "ls /config/backups/arrjanitor-$old_rev-*.db")" || fail "no backup of revision $old_rev"
bak_rev="$(docker exec "$NAME" python -c "import sqlite3; print(sqlite3.connect('file:$backup?mode=ro', uri=True).execute('select version_num from alembic_version').fetchone()[0])")"
[ "$bak_rev" = "$old_rev" ] || fail "backup has revision $bak_rev, want $old_rev"
echo "ok   $NEW: migrated $old_rev -> $new_rev, backup $backup (revision $bak_rev)"
modes="$(docker exec "$NAME" sh -c 'stat -c "%u:%g %a" /config/arrjanitor.db /config/backups /config/backups/*.db')"
echo "$modes" | grep -v -q -E '^99:100 (600|700)$' && fail "file owners/modes after upgrade: $modes"
echo "ok   db 600, backups/ 700, backup 600, all 99:100"
rm -f "$JAR" && JAR="$(mktemp)"
curl -s -c "$JAR" -X POST "$BASE/auth/login" -H 'content-type: application/json' \
	-d '{"username":"owner","password":"upgrade-test-pw"}' | grep -q csrf_token || fail "login after upgrade"
st="$(api GET /settings)"
echo "$st" | grep -q '"mode":"manual"' || fail "mode lost: $st"
echo "$st" | grep -q '"max_actions_per_run":4' || fail "cap lost: $st"
echo "$st" | grep -q '"cross_seeds_use_hardlinks":false' || fail "new setting not defaulted to false: $st"
api GET /instances | grep -q '"name":"Sonarr"' || fail "instance lost"
api GET /instances | grep -q 'upgrade-test-key' && fail "API key not masked after upgrade"
api GET /rules | grep -q '"name":"PrivateHD"' || fail "rule lost"
echo "ok   login, settings (manual, cap 4), instance (key masked), rule kept; cross_seeds_use_hardlinks=false"
docker restart "$NAME" >/dev/null
sleep 2
wait_healthy "$NEW"
[ "$(revision)" = "$new_rev" ] || fail "revision changed on restart"
baks="$(docker exec "$NAME" ls -la /config/backups)"
[ "$(echo "$baks" | grep -c "arrjanitor-.*\.db$")" = 1 ] || fail "restart without a migration made another backup: $baks"
echo "ok   restart: no second migration or backup"
echo "PASS upgrade $OLD -> $NEW"
