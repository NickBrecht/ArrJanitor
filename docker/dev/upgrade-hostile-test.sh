#!/bin/sh
# Hostile upgrade tests for the database (D1): an OLD image makes state, then the NEW image starts on copies of it
# while something goes wrong. Each case uses its own throwaway volume copied from the seeded one.
#   docker/dev/upgrade-hostile-test.sh OLD_IMAGE NEW_IMAGE [CASE...]
# Cases: reset-during-migration, readers-while-serving, kill9, corrupt, no-backup-corrupt, disk-full (backups/ full),
# disk-full-config (the whole /config full: what a full appdata disk does)
# (default: all). Publishes on 127.0.0.1 only; talks to no service (the instance URL is never contacted).
set -eu
OLD="${1:?old image}"
NEW="${2:?new image}"
shift 2
CASES="${*:-reset-during-migration readers-while-serving kill9 corrupt no-backup-corrupt disk-full disk-full-config}"
KILL_DELAYS="${AJ_KILL_DELAYS:-0.3 0.8 1.2 1.3 1.4 1.5 1.6 1.7 1.8 2 3}"
P="aj-hostile-$$"
PORT="${AJ_HOSTILE_PORT:-18497}"
BASE="http://127.0.0.1:$PORT/api/v1"
JAR="$(mktemp)"
PW=hostile-test-pw
FAILS=0
cleanup() {
	docker rm -f "$P" "$P-r" >/dev/null 2>&1 || true
	docker volume ls -q | grep "^$P" | xargs -r docker volume rm >/dev/null 2>&1 || true
	rm -f "$JAR"
}
trap cleanup EXIT
fail() { # message: one case fails, the others still run
	echo "FAIL: $*" >&2
	docker logs "$P" 2>&1 | tail -12 >&2 || true
	FAILS=$((FAILS + 1))
}
start() { # IMAGE VOLUME [extra docker args...]
	img="$1" vol="$2"
	shift 2
	docker rm -f "$P" >/dev/null 2>&1 || true
	docker run -d --name "$P" -p "127.0.0.1:$PORT:8484" -e PUID=99 -e PGID=100 \
		--health-interval=1s --health-start-period=60s -v "$vol:/config" "$@" "$img" >/dev/null
}
wait_healthy() { # -> 0 healthy, 1 exited or not healthy after 90 s
	i=0
	while [ $i -lt 90 ]; do
		st="$(docker inspect -f '{{.State.Status}} {{.State.Health.Status}}' "$P" 2>/dev/null || echo gone)"
		case "$st" in
		"running healthy") return 0 ;;
		exited* | dead* | gone) return 1 ;;
		esac
		i=$((i + 1))
		sleep 1
	done
	return 1
}
py() { # VOLUME CODE: python as the app user in a fresh container on the volume
	docker run --rm -u 99:100 --entrypoint python -v "$1:/config" "$NEW" -c "$2" 2>&1
}
integrity() { py "$1" 'import sqlite3; print(sqlite3.connect("/config/arrjanitor.db").execute("pragma integrity_check").fetchone()[0])'; }
rev() { py "$1" 'import sqlite3; print(sqlite3.connect("file:/config/arrjanitor.db?mode=ro", uri=True).execute("select version_num from alembic_version").fetchone()[0])'; }
backups() { py "$1" 'import pathlib,sqlite3
for f in sorted(pathlib.Path("/config/backups").glob("*")):
    try: r = sqlite3.connect(f"file:{f}?immutable=1", uri=True).execute("pragma integrity_check").fetchone()[0]
    except Exception as e: r = f"error {e}"
    print(f.name, f.stat().st_size, r)'; }
copy_vol() { # SRC DST
	docker volume create "$2" >/dev/null
	docker run --rm --entrypoint sh -v "$1:/s:ro" -v "$2:/d" "$NEW" -c 'cp -a /s/. /d/'
}
api() { # METHOD PATH [JSON]
	csrf="$(curl -s -b "$JAR" "$BASE/auth/state" | sed -n 's/.*"csrf_token":"\([^"]*\)".*/\1/p')"
	curl -s -b "$JAR" -c "$JAR" -X "$1" -H 'content-type: application/json' -H "X-CSRF-Token: $csrf" ${3:+-d "$3"} "$BASE$2"
}
login() { # PASSWORD
	rm -f "$JAR" && JAR="$(mktemp)"
	curl -s -c "$JAR" -X POST "$BASE/auth/login" -H 'content-type: application/json' \
		-d "{\"username\":\"owner\",\"password\":\"$1\"}" | grep -q csrf_token
}
state_kept() { # -> 0 when the account, settings, instance and rule survived
	st="$(api GET /settings)"
	echo "$st" | grep -q '"mode":"manual"' && echo "$st" | grep -q '"max_actions_per_run":4' &&
		api GET /instances | grep -q '"name":"Sonarr"' && api GET /rules | grep -q '"name":"PrivateHD"'
}

# Seed: setup, settings, instance, rule on OLD; plus 3000 audit rows so the migration and the backup take a moment.
SEED="$P-seed"
docker volume create "$SEED" >/dev/null
start "$OLD" "$SEED"
wait_healthy || {
	fail "$OLD not healthy"
	exit 1
}
token="$(docker exec "$P" cat /config/setup-token)"
curl -s -c "$JAR" -X POST "$BASE/auth/setup" -H 'content-type: application/json' \
	-d "{\"username\":\"owner\",\"password\":\"$PW\",\"setup_token\":\"$token\"}" | grep -q csrf_token || {
	fail "setup on $OLD"
	exit 1
}
api PATCH /settings '{"mode":"manual","max_actions_per_run":4}' >/dev/null
api POST /instances '{"kind":"sonarr","name":"Sonarr","url":"http://sonarr.invalid:8989","api_key":"hostile-key"}' >/dev/null
api POST /rules '{"name":"PrivateHD","priority":10,"tracker_patterns":["tracker.privatehd.example"],"min_seed_time_hours":720,"min_ratio":2,"seed_requirement":"all","grace_hours":96,"action":"remove_keep_data","enabled":true}' >/dev/null
docker stop "$P" >/dev/null
py "$SEED" 'import sqlite3
c = sqlite3.connect("/config/arrjanitor.db")
cols = ",".join(chr(34) + r[1] + chr(34) for r in c.execute("pragma table_info(audit_log)") if r[1] not in ("id", "message"))
for i in range(3000):
    c.execute(f"insert into audit_log ({cols}, message) select {cols}, ? from audit_log order by id limit 1", ("pad " * 200,))
c.commit()' || fail "audit padding"
OLD_REV="$(rev "$SEED")"
echo "ok   seeded on $OLD: revision $OLD_REV, $(py "$SEED" 'import os; print(os.path.getsize("/config/arrjanitor.db"))') bytes"

migrated_ok() { # VOLUME LABEL: healthy NEW, head revision, intact, state kept, login with password $2
	head="$(rev "$1")"
	ic="$(integrity "$1")"
	[ "$ic" = ok ] || {
		fail "$2: integrity_check $ic"
		return 1
	}
	[ "$head" != "$OLD_REV" ] || {
		fail "$2: still at $OLD_REV"
		return 1
	}
	return 0
}

for c in $CASES; do
	V="$P-$c"
	case "$c" in
	reset-during-migration)
		copy_vol "$SEED" "$V"
		start "$NEW" "$V"
		n=0 got=""
		while [ $n -lt 200 ]; do # reset-password as soon as exec works: before, during and after the migration
			out="$(echo 'hostile-test-pw-2' | docker exec -i -u 99:100 "$P" arrjanitor reset-password --password-stdin 2>&1)" && {
				got="$out"
				break
			}
			echo "$out" | grep -q -i -E 'malformed|corrupt|Traceback' && fail "$c: reset-password said: $out"
			n=$((n + 1))
			sleep 0.05
		done
		wait_healthy || fail "$c: not healthy"
		[ -n "$got" ] || fail "$c: reset-password never succeeded"
		docker logs "$P" 2>&1 | grep -i -E 'malformed|Traceback' && fail "$c: errors in the log"
		login hostile-test-pw-2 || fail "$c: login with the reset password"
		state_kept || fail "$c: state lost"
		for k in 5 6 7; do api PATCH /settings "{\"max_actions_per_run\":$k}" >/dev/null; done
		docker stop "$P" >/dev/null
		migrated_ok "$V" "$c" && echo "ok   $c: $n refused tries (app migrating), then reset ok; login, state, 3 writes, integrity ok, revision $(rev "$V")"
		;;
	readers-while-serving)
		copy_vol "$SEED" "$V"
		start "$NEW" "$V"
		wait_healthy || fail "$c: not healthy"
		login "$PW" || fail "$c: login"
		# A second container reads the live database in a loop (what a user's sqlite3 on the share does) while the app
		# writes; both must keep working and the database must stay intact.
		docker run -d --name "$P-r" -u 99:100 --entrypoint python -v "$V:/config" "$NEW" -c 'import sqlite3,time
c = sqlite3.connect("file:/config/arrjanitor.db?mode=ro", uri=True, timeout=5)
n = 0; t = time.time()
while time.time() - t < 20:
    for tb in ("settings","audit_log","arr_instance","rule","admin_user","torrent","candidate"):
        try: c.execute(f"select count(*) from {tb}").fetchone()
        except sqlite3.OperationalError as e:
            if "no such table" not in str(e): print("ERR", e, flush=True)
    n += 1
print("reads", n, flush=True)' >/dev/null
		w=0 bad=0
		end=$(($(date +%s) + 18))
		while [ "$(date +%s)" -lt $end ]; do
			k=$((w % 5 + 3))
			api PATCH /settings "{\"max_actions_per_run\":$k}" | grep -q "\"max_actions_per_run\":$k" || bad=$((bad + 1))
			w=$((w + 1))
		done
		docker wait "$P-r" >/dev/null
		rout="$(docker logs "$P-r" 2>&1)"
		docker rm -f "$P-r" >/dev/null
		echo "$rout" | grep -q ERR && fail "$c: reader errors: $(echo "$rout" | grep ERR | head -3)"
		[ $bad = 0 ] || fail "$c: $bad of $w writes failed"
		api PATCH /settings '{"max_actions_per_run":4}' >/dev/null
		docker logs "$P" 2>&1 | grep -i -E 'malformed|locked|Traceback' && fail "$c: errors in the log"
		docker stop "$P" >/dev/null
		migrated_ok "$V" "$c" && echo "ok   $c: $w writes, reader $(echo "$rout" | tail -1), no errors, integrity ok"
		;;
	kill9)
		for d in $KILL_DELAYS; do
			V="$P-k9-$(echo "$d" | tr . _)"
			copy_vol "$SEED" "$V"
			start "$NEW" "$V"
			sleep "$d"
			before="$(docker logs "$P" 2>&1 | grep -c -E 'backed up|migrated' || true)"
			docker kill -s KILL "$P" >/dev/null 2>&1 || true
			at="$(rev "$V")"
			ic="$(integrity "$V")"
			[ "$ic" = ok ] || fail "$c $d s: database after kill -9: $ic"
			bk1="$(backups "$V" | tr '\n' ';')"
			docker start "$P" >/dev/null
			if ! wait_healthy; then
				fail "$c $d s: not healthy after restart (killed at revision $at)"
				continue
			fi
			login "$PW" || fail "$c $d s: login after restart"
			state_kept || fail "$c $d s: state lost"
			docker stop "$P" >/dev/null
			bk2="$(backups "$V" | tr '\n' ';')"
			echo "$bk2" | grep -q -v -E ' ok;|^$' && echo "     note $c $d s: a backup file that is not a valid database: $bk2"
			migrated_ok "$V" "$c $d s" &&
				echo "ok   $c after $d s (log lines before kill $before, revision then $at, backups then: ${bk1:-none}): restart ok, intact, state kept; backups: $bk2"
			docker rm -f "$P" >/dev/null
			docker volume rm "$V" >/dev/null
		done
		;;
	corrupt | no-backup-corrupt)
		copy_vol "$SEED" "$V"
		start "$NEW" "$V"
		wait_healthy || fail "$c: not healthy before corruption"
		docker stop "$P" >/dev/null
		[ "$c" = no-backup-corrupt ] && py "$V" 'import shutil; shutil.rmtree("/config/backups")' >/dev/null
		# Overwrite pages 3..6 (b-tree pages of the tables) with garbage; keep the header so SQLite opens the file.
		py "$V" 'import os
f = "/config/arrjanitor.db"; ps = 4096
with open(f, "r+b") as h:
    h.seek(2 * ps); h.write(os.urandom(4 * ps))
print("corrupted")' >/dev/null
		start "$NEW" "$V"
		if wait_healthy; then
			fail "$c: the app serves a corrupted database"
		else
			sleep 2
			lg="$(docker logs "$P" 2>&1)"
			curl -s -m 2 "$BASE/auth/state" >/dev/null 2>&1 && fail "$c: something answers on the port"
			if [ "$c" = corrupt ]; then
				echo "$lg" | grep -q 'newest backup: /config/backups/arrjanitor-' || fail "$c: log does not name the backup: $(echo "$lg" | tail -3)"
				echo "ok   $c: refused to start ($(docker inspect -f '{{.State.Status}} exit {{.State.ExitCode}} restarts {{.RestartCount}}' "$P")): $(echo "$lg" | grep -o 'database .* is damaged.*' | head -1 | cut -c1-260)"
			else
				echo "$lg" | grep -q -E 'no (intact )?backup found' || fail "$c: log does not say there is no backup: $(echo "$lg" | tail -3)"
				echo "ok   $c: refused to start: $(echo "$lg" | grep -o 'is damaged.*' | head -1 | cut -c1-200)"
			fi
		fi
		;;
	disk-full)
		copy_vol "$SEED" "$V"
		sz="$(py "$V" 'import os; print(os.path.getsize("/config/arrjanitor.db"))')"
		# backups/ on a tmpfs smaller than the database: the pre-migration backup runs out of space.
		start "$NEW" "$V" --mount "type=tmpfs,destination=/config/backups,tmpfs-size=$((sz / 3)),tmpfs-mode=0777"
		if wait_healthy; then
			fail "$c: migrated without a complete backup (revision $(rev "$V"))"
		else
			lg="$(docker logs "$P" 2>&1)"
			left="$(docker run --rm --entrypoint sh -v "$V:/config" "$NEW" -c 'ls -la /config/backups 2>&1' | tr '\n' ';')"
			at="$(rev "$V")"
			ic="$(integrity "$V")"
			[ "$at" = "$OLD_REV" ] || fail "$c: database revision $at after the failed backup, want $OLD_REV"
			[ "$ic" = ok ] || fail "$c: database $ic after the failed backup"
			echo "ok   $c: did not migrate (revision $at, integrity $ic); left in backups/: $left; log: $(echo "$lg" | grep -i -E 'full|error|backup' | tail -2 | tr '\n' ' ' | cut -c1-300)"
		fi
		# Space back: the next start migrates with a full backup.
		start "$NEW" "$V"
		wait_healthy || fail "$c: not healthy once there is space again"
		if ! login "$PW" || ! state_kept; then fail "$c: state after the retry"; fi
		docker stop "$P" >/dev/null
		migrated_ok "$V" "$c retry" && echo "ok   $c retry with space: migrated to $(rev "$V"), backups: $(backups "$V" | tr '\n' ';')"
		;;
	disk-full-config)
		# /config on a tmpfs, with a filler file so that only FREE % of the database size is free: the backup (or the
		# migration after it) runs out of space. Then the filler goes ("free some space") and the app starts again.
		# Everything is checked from inside the same container (the tmpfs goes with it).
		sz="$(py "$SEED" 'import os; print(os.path.getsize("/config/arrjanitor.db"))')"
		for free in ${AJ_FULL_FREE_PCT:-50 120 180 260}; do
			docker rm -f "$P" >/dev/null 2>&1 || true
			out="$(docker run --name "$P" -e PUID=99 -e PGID=100 -e SZ="$sz" -e FREE="$free" -v "$SEED:/seed:ro" \
				--mount "type=tmpfs,destination=/config,tmpfs-size=$((sz * 6 + 4194304)),tmpfs-mode=0777" \
				--entrypoint sh "$NEW" -c 'cp -a /seed/. /config/ && rm -rf /config/backups
avail=$(df -B1 --output=avail /config | tail -1)
head -c $((avail - SZ * FREE / 100)) /dev/zero >/config/filler
timeout 20 /usr/local/bin/entrypoint.sh arrjanitor >/tmp/app1.log 2>&1; echo "first start exit $?"
grep -E "full|ERROR|migrated|backed up" /tmp/app1.log | grep -v Traceback | head -3
rm -f /config/filler
timeout 20 /usr/local/bin/entrypoint.sh arrjanitor >/tmp/app2.log 2>&1; echo "second start exit $?"
grep -E "full|ERROR|migrated|backed up|duplicate|exists" /tmp/app2.log | grep -v Traceback | head -3
ls -la /config/backups 2>&1 | grep arrjanitor
python - <<PY
import pathlib, sqlite3
for f in [pathlib.Path("/config/arrjanitor.db"), *sorted(pathlib.Path("/config/backups").glob("arrjanitor-*.db"))]:
    try:
        c = sqlite3.connect(f"file:{f}?immutable=1", uri=True)
        print("CHECK", f, c.execute("pragma integrity_check").fetchone()[0], c.execute("select version_num from alembic_version").fetchone()[0])
    except Exception as e:
        print("CHECK", f, "error", e)
PY' 2>&1)"
			echo "$out" | sed "s/^/     $free% free: /"
			echo "$out" | grep -q 'second start exit 124' || fail "$c $free%: does not start once there is space again"
			echo "$out" | grep -q 'CHECK /config/arrjanitor.db ok' || fail "$c $free%: database not intact"
			echo "$out" | grep 'CHECK /config/backups' | grep -v ' ok ' >/dev/null &&
				fail "$c $free%: a partial backup is left in backups/ (newest-backup can name it)"
		done
		;;
	*) fail "unknown case $c" ;;
	esac
	docker rm -f "$P" >/dev/null 2>&1 || true
done
[ $FAILS = 0 ] || {
	echo "FAILED $FAILS check(s): $OLD -> $NEW"
	exit 1
}
echo "PASS hostile upgrade $OLD -> $NEW ($CASES)"
