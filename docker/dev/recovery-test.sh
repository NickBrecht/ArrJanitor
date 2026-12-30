#!/bin/sh
# Interrupted-migration recovery (2.0.0-rc.3 and later): stops a migration part way EVERY time, then checks what the
# NEW image does with the result, and tries to make it restore a backup over a healthy database.
#   docker/dev/recovery-test.sh OLD_IMAGE NEW_IMAGE [CASE...]
# OLD is a 0006 release (rc.1); AJ_RC2_IMAGE (default arrjanitor:2.0.0-rc.2) makes the half-migrated /config that rc.2 left
# on a full disk. The interruption is an injected exit (sitecustomize, os._exit like a kill -9) right before the
# 0008 migration's create_index, so 0007 has committed and 0008 is half done.
# Rules tested (r3-fixes and later): a database with integrity ok and no object of a later revision is consistent
# whatever the marker says (marker set aside, nothing restored, migration goes on); only a database holding later
# objects (rc.2's half migration, or 0008's objects added by hand after the injected exit: make_half) is restored.
# Cases: interrupted, twice, rc2-half, half-restore, changed-settings, changed-history, backup-missing, backup-corrupt,
#   kill-retry, restart-loop, guard-loop, restore-cli, stale-marker, fresh, user-objects, hand-restored,
#   marker-variants, rollback-forgot-marker, foreign-marker, rc2-clean-stop, last-release (default: all).
# last-release: the upgrade from the last published release (AJ_LAST_IMAGE, default the published 2.0.0-rc.6) stopped at
#   several points of the newest migration, the last one right before its version stamp.
#   Publishes on 127.0.0.1 only; throwaway volumes named aj-rec-<pid>-*; talks to no service.
set -eu
OLD="${1:?old image}"
NEW="${2:?new image}"
RC2="${AJ_RC2_IMAGE:-arrjanitor:2.0.0-rc.2}"
LAST="${AJ_LAST_IMAGE:-ghcr.io/nickbrecht/arrjanitor:2.0.0-rc.6}"
shift 2
CASES="${*:-interrupted twice rc2-half half-restore changed-settings changed-history backup-missing backup-corrupt kill-retry restart-loop guard-loop restore-cli stale-marker fresh user-objects hand-restored marker-variants rollback-forgot-marker foreign-marker rc2-clean-stop last-release}"
P="aj-rec-$$"
PORT="${AJ_REC_PORT:-18495}"
BASE="http://127.0.0.1:$PORT/api/v1"
JAR="$(mktemp)"
INJ="$(mktemp -d)"
PW=recovery-test-pw
FAILS=0
cleanup() {
	docker ps -a -q --filter "name=^$P" | xargs -r docker rm -f >/dev/null 2>&1 || true
	docker volume ls -q | grep "^$P" | xargs -r docker volume rm >/dev/null 2>&1 || true
	rm -rf "$JAR" "$INJ"
}
trap cleanup EXIT
cat >"$INJ/sitecustomize.py" <<'PY'
import os
# "<Operations method>:<first argument>", e.g. create_index:ix_audit_group, or "stamp:<revision>" (all of a revision's
# statements done, its version number not written yet)
_at = os.environ.get("AJ_INJECT_DIE_AT")
if _at and _at.startswith("stamp:"):
    from alembic.runtime.migration import HeadMaintainer
    _upd = HeadMaintainer.update_to_step
    def _die_stamp(self, step):
        db = self.context.connection.engine.url.database
        if db not in (None, "", ":memory:") and _at[6:] in str(getattr(step, "to_revisions", "")):
            import sys
            print(f"INJECTED EXIT at {_at}", file=sys.stderr, flush=True)
            os._exit(137)
        return _upd(self, step)
    HeadMaintainer.update_to_step = _die_stamp
elif _at:
    from alembic.operations import Operations
    _name, _, _arg = _at.partition(":")
    _orig = getattr(Operations, _name)
    def _die(self, *a, **k):
        db = self.get_bind().engine.url.database  # never the in-memory schema check, only the real migration
        if db not in (None, "", ":memory:") and (not _arg or (a and a[0] == _arg)):
            import sys
            print(f"INJECTED EXIT at {_at}", file=sys.stderr, flush=True)
            os._exit(137)  # like kill -9: no finally blocks, no rollback, no marker removal
        return _orig(self, *a, **k)
    setattr(Operations, _name, _die)
PY
chmod -R a+rX "$INJ"
fail() {
	echo "FAIL: $*" >&2
	FAILS=$((FAILS + 1))
}
start() { # IMAGE VOLUME [docker args...]: detached app container "$P"
	img="$1" vol="$2"
	shift 2
	docker rm -f "$P" >/dev/null 2>&1 || true
	docker run -d --name "$P" -p "127.0.0.1:$PORT:8484" -e PUID=99 -e PGID=100 --health-interval=1s \
		--health-start-period=60s -v "$vol:/config" "$@" "$img" >/dev/null
}
outcome() { # -> "healthy" or "exit N" (waits up to 90 s)
	i=0
	while [ $i -lt 90 ]; do
		st="$(docker inspect -f '{{.State.Status}} {{.State.Health.Status}} {{.State.ExitCode}}' "$P" 2>/dev/null || echo gone)"
		case "$st" in
		"running healthy"*) echo healthy && return ;;
		exited* | dead*) echo "exit ${st##* }" && return ;;
		gone) echo gone && return ;;
		esac
		i=$((i + 1))
		sleep 1
	done
	echo timeout
}
inject_start() { start "$1" "$2" -v "$INJ:/inject:ro" -e PYTHONPATH=/inject -e "AJ_INJECT_DIE_AT=${3:-create_index:ix_audit_group}"; }
logs() { docker logs --since "$(docker inspect -f '{{.State.StartedAt}}' "$P")" "$P" 2>&1; } # this start only
py() { docker run --rm -u 99:100 --entrypoint python -v "$1:/config" "$NEW" -c "$2" 2>&1; }
copy_vol() {
	docker volume create "$2" >/dev/null
	docker run --rm --entrypoint sh -v "$1:/s:ro" -v "$2:/d" "$NEW" -c 'cp -a /s/. /d/'
}
# Content digest of the database (every table's rows, sorted) plus the revision; independent of WAL/checkpoints.
digest() { py "$1" 'import hashlib, sqlite3
c = sqlite3.connect("file:/config/arrjanitor.db?mode=ro", uri=True)
h = hashlib.sha256()
for (t,) in c.execute("select name from sqlite_master where type=\"table\" and name not like \"sqlite_%\" order by name"):
    rows = sorted(repr(r) for r in c.execute(f"select * from \"{t}\""))
    h.update(t.encode()); h.update("\n".join(rows).encode())
print(c.execute("select version_num from alembic_version").fetchone()[0], h.hexdigest()[:16])'; }
# Per-table digests for comparing two upgrades of the same seed (updated_at and job_state.last_due_at hold the time of the start: left out).
digest_tables() { py "$1" "import hashlib, sqlite3
c = sqlite3.connect('file:/config/arrjanitor.db?mode=ro', uri=True)
for (t,) in c.execute(\"select name from sqlite_master where type='table' and name not like 'sqlite_%' order by name\"):
    cols = [r[1] for r in c.execute(f'pragma table_info(\"{t}\")') if r[1] not in ('updated_at', 'last_due_at')]
    rows = sorted(repr(r) for r in c.execute('select ' + ','.join(f'\"{k}\"' for k in cols) + f' from \"{t}\"'))
    print(t, len(rows), hashlib.sha256('\n'.join(rows).encode()).hexdigest()[:12])"; }
files() { docker run --rm --entrypoint sh -v "$1:/config" "$NEW" -c 'cd /config && find . -type f ! -path "./logs/*" | sort | tr "\n" " "'; }
state() { py "$1" 'import json, os, sqlite3
c = sqlite3.connect("file:/config/arrjanitor.db?mode=ro", uri=True)
rev = c.execute("select version_num from alembic_version").fetchone()[0]
cols = [r[1] for r in c.execute("pragma table_info(candidate)")]
tabs = [r[0] for r in c.execute("select name from sqlite_master where type=\"table\"")]
m = "/config/arrjanitor.db.migrating"
dg = "data_group" in cols
csl = "cross_seed_link" in tabs
ic = c.execute("pragma integrity_check").fetchone()[0]
mk = json.load(open(m)) if os.path.exists(m) else None
print(f"rev={rev} data_group={dg} cross_seed_link={csl} integrity={ic} marker={mk}")'; }
api() {
	csrf="$(curl -s -b "$JAR" "$BASE/auth/state" | sed -n 's/.*"csrf_token":"\([^"]*\)".*/\1/p')"
	curl -s -b "$JAR" -c "$JAR" -X "$1" -H 'content-type: application/json' -H "X-CSRF-Token: $csrf" ${3:+-d "$3"} "$BASE$2"
}
login() {
	rm -f "$JAR" && JAR="$(mktemp)"
	curl -s -c "$JAR" -X POST "$BASE/auth/login" -H 'content-type: application/json' \
		-d "{\"username\":\"owner\",\"password\":\"$PW\"}" | grep -q csrf_token
}
no_restore() { # LABEL: the last container's log shows no restore and no recovery
	if logs | grep -q -E 'restored the verified backup|after restoring|half-migrated|did not finish'; then
		fail "$1: recovery/restore in the log: $(logs | grep -E 'restored|half-migrated|did not finish' | head -2 | cut -c1-200)"
		return 1
	fi
	return 0
}

HEAD="$(docker run --rm --entrypoint python "$NEW" -c 'import arrjanitor, glob, os
print(max(os.path.basename(f)[:4] for f in glob.glob(os.path.dirname(arrjanitor.__file__) + "/db/migrations/versions/0*.py")))')"
[ -n "$HEAD" ] || {
	fail "no head revision in $NEW"
	exit 1
}

# ---- seed on OLD: setup, report mode kept, settings, instance, rule, 3000 audit rows; snapshot = SEED (0006)
SEED="$P-seed"
docker volume create "$SEED" >/dev/null
start "$OLD" "$SEED"
[ "$(outcome)" = healthy ] || {
	fail "$OLD not healthy"
	exit 1
}
token="$(docker exec "$P" cat /config/setup-token)"
curl -s -c "$JAR" -X POST "$BASE/auth/setup" -H 'content-type: application/json' \
	-d "{\"username\":\"owner\",\"password\":\"$PW\",\"setup_token\":\"$token\"}" | grep -q csrf_token || fail "setup on $OLD"
api PATCH /settings '{"max_actions_per_run":4}' >/dev/null
api POST /instances '{"kind":"sonarr","name":"Sonarr","url":"http://sonarr.invalid:8989","api_key":"rec-key"}' >/dev/null
api POST /rules '{"name":"PrivateHD","priority":10,"tracker_patterns":["tracker.privatehd.example"],"min_seed_time_hours":720,"min_ratio":2,"seed_requirement":"all","grace_hours":96,"action":"remove_keep_data","enabled":true}' >/dev/null
docker stop "$P" >/dev/null
py "$SEED" 'import sqlite3
c = sqlite3.connect("/config/arrjanitor.db")
cols = ",".join(chr(34) + r[1] + chr(34) for r in c.execute("pragma table_info(audit_log)") if r[1] not in ("id", "message"))
for i in range(3000):
    c.execute(f"insert into audit_log ({cols}, message) select {cols}, ? from audit_log order by id limit 1", ("pad " * 200,))
c.commit()' >/dev/null || fail "audit padding"
echo "ok   seeded on $OLD: $(state "$SEED")"

# Reference: an uninterrupted upgrade of the same seed.
REF="$P-ref"
copy_vol "$SEED" "$REF"
start "$NEW" "$REF"
[ "$(outcome)" = healthy ] || fail "uninterrupted upgrade not healthy"
no_restore "uninterrupted upgrade" || true
docker stop "$P" >/dev/null
REF_TABLES="$(digest_tables "$REF")"
echo "ok   reference (uninterrupted $OLD -> $NEW): $(state "$REF")"

interrupted_vol() { # VOLUME: SEED copy, NEW started with the injected exit; expects 0007 committed + marker
	copy_vol "$SEED" "$1"
	inject_start "$NEW" "$1"
	o="$(outcome)"
	logs | grep -q 'INJECTED EXIT' || fail "injection did not fire ($o)"
	st="$(state "$1")"
	echo "$st" | grep -q 'rev=0007 data_group=False' || fail "after the injected exit, expected 0007 without 0008 objects: $st"
	echo "$st" | grep -q "marker={" || fail "no marker after the injected exit: $st"
	IV="container $o: $st"
}
make_half() { # VOLUME: after the injected exit (0007 + marker), add 0008's audit_log objects by hand = rc.2's shape
	py "$1" 'import sqlite3
c = sqlite3.connect("/config/arrjanitor.db")
c.execute("alter table audit_log add column \"group\" varchar(160)")
c.execute("create index ix_audit_group on audit_log (\"group\")")
c.commit()' >/dev/null || fail "make_half"
}
consistent_resumed() { # LABEL: the last start found a consistent database: no restore, marker set aside, migrated
	logs | grep -q 'restored the verified backup' && fail "$1: restored a consistent database"
	logs | grep -q 'but the database is consistent at revision' || fail "$1: no 'consistent' log line"
}
same_as_ref() { # VOLUME LABEL
	got="$(digest_tables "$1")"
	d="$(printf '%s\n' "$REF_TABLES" | diff - "$(printf '%s\n' "$got" >"$INJ/got" && echo "$INJ/got")" | grep '^[<>]' | tr '\n' ' ')"
	if [ -n "$d" ]; then fail "$2: content differs from the uninterrupted upgrade: $d"; else echo "ok   $2: every table identical to the uninterrupted upgrade"; fi
}

for c in $CASES; do
	V="$P-$c"
	case "$c" in
	interrupted)
		interrupted_vol "$V"
		echo "ok   $c: injected exit in 0008 ($IV)"
		start "$NEW" "$V"
		o="$(outcome)"
		[ "$o" = healthy ] || fail "$c: restart after the interruption: $o"
		logs | grep -o 'migration marker .* found, but .*' | cut -c1-260 | sed 's/^/     /'
		consistent_resumed "$c"
		logs | grep -q 'database backed up to /config/backups/arrjanitor-0007-' || fail "$c: no fresh 0007 backup before migrating on"
		st2="$(state "$V")"
		echo "$st2" | grep -q "rev=$HEAD data_group=True cross_seed_link=True integrity=ok marker=None" || fail "$c: after recovery: $st2"
		same_as_ref "$V" "$c"
		echo "ok   $c: files after recovery: $(files "$V")"
		docker start "$P" >/dev/null 2>&1 || true
		docker restart "$P" >/dev/null
		[ "$(outcome)" = healthy ] && no_restore "$c second start" && echo "ok   $c: a second start does nothing more"
		;;
	twice)
		# Two interruptions in a row on a consistent database: the second start migrates on (attempt 2) and dies again;
		# the third start stops with exit 4 (loop guard) and says to delete the marker, not to restore.
		interrupted_vol "$V"
		inject_start "$NEW" "$V"
		o="$(outcome)"
		logs | grep -q 'INJECTED EXIT' || fail "$c: second interruption did not fire"
		consistent_resumed "$c second start"
		st="$(state "$V")"
		echo "$st" | grep -q "'attempt': 2" || fail "$c: marker not at attempt 2: $st"
		before="$(digest "$V")"
		start "$NEW" "$V"
		o="$(outcome)"
		[ "$o" = "exit 4" ] || fail "$c: third start: expected exit 4 (loop guard), got $o"
		[ "$before" = "$(digest "$V")" ] || fail "$c: database changed by the loop guard"
		logs | grep -q 'do NOT restore' || fail "$c: loop-guard message does not say 'do NOT restore'"
		echo "ok   $c: 2 interruptions, then $o: $(logs | grep -o 'failed twice in a row.\{0,60\}' | head -1)"
		py "$V" 'import os; os.remove("/config/arrjanitor.db.migrating")' >/dev/null
		start "$NEW" "$V"
		[ "$(outcome)" = healthy ] || fail "$c: after deleting the marker"
		docker stop "$P" >/dev/null
		same_as_ref "$V" "$c after deleting the marker"
		echo "     files: $(files "$V")"
		;;
	half-restore)
		interrupted_vol "$V"
		make_half "$V"
		echo "     half: $(state "$V" | cut -c1-80)"
		start "$NEW" "$V"
		o="$(outcome)"
		[ "$o" = healthy ] || fail "$c: $o"
		logs | grep -q 'restored the verified backup' || fail "$c: no restore of a half-migrated database"
		docker stop "$P" >/dev/null
		same_as_ref "$V" "$c"
		;;
	rc2-half)
		# The real rc.2 image on a full /config (tmpfs + filler), first start fails in the migration, second start
		# (space freed) fails on the half-migrated schema; the result is copied to a volume, then NEW starts on it.
		sz="$(py "$SEED" 'import os; print(os.path.getsize("/config/arrjanitor.db"))')"
		for free in 101 103; do
			V="$P-rc2half-$free"
			docker volume create "$V" >/dev/null
			docker rm -f "$P" >/dev/null 2>&1 || true
			out="$(docker run --name "$P" -e PUID=99 -e PGID=100 -e SZ="$sz" -e FREE="$free" -v "$SEED:/seed:ro" -v "$V:/out" \
				--mount "type=tmpfs,destination=/config,tmpfs-size=$((sz * 6 + 4194304)),tmpfs-mode=0777" \
				--entrypoint sh "$RC2" -c 'cp -a /seed/. /config/ && rm -rf /config/backups
avail=$(df -B1 --output=avail /config | tail -1)
head -c $((avail - SZ * FREE / 100)) /dev/zero >/config/filler
timeout 20 /usr/local/bin/entrypoint.sh arrjanitor >/tmp/a1 2>&1; echo "rc2 first start exit $?"
rm -f /config/filler
timeout 20 /usr/local/bin/entrypoint.sh arrjanitor >/tmp/a2 2>&1; echo "rc2 second start exit $?"
grep -o -E "duplicate column name: [a-z_]+|table [a-z_]+ already exists" /tmp/a2 | head -1
cp -a /config/. /out/' 2>&1)"
			echo "$out" | sed "s/^/     rc2 $free%: /"
			echo "$out" | grep -q 'second start exit 3' || fail "$c $free%: rc.2 did not leave a half-migrated /config"
			echo "     rc2 $free% state: $(state "$V"); files: $(files "$V")"
			start "$NEW" "$V"
			o="$(outcome)"
			[ "$o" = healthy ] || fail "$c $free%: $NEW on the rc.2 half-migrated /config: $o; $(logs | grep -E 'ERROR|did not start' | tail -2 | cut -c1-300)"
			logs | grep -o -E '(database .* is at revision .*|a migration .* did not finish .*)' | cut -c1-300 | sed 's/^/     /'
			docker stop "$P" >/dev/null 2>&1 || true
			st2="$(state "$V")"
			echo "$st2" | grep -q "rev=$HEAD data_group=True cross_seed_link=True integrity=ok marker=None" || fail "$c $free%: after recovery: $st2"
			same_as_ref "$V" "$c $free%"
		done
		;;
	changed-settings | changed-history)
		interrupted_vol "$V"
		make_half "$V"
		if [ "$c" = changed-settings ]; then
			py "$V" 'import sqlite3; c = sqlite3.connect("/config/arrjanitor.db"); c.execute("update settings set value = 9, updated_at = datetime(\"now\", \"+1 minute\") where key = \"max_actions_per_run\""); c.commit()' >/dev/null || fail "$c: setting change"
		else
			py "$V" 'import sqlite3
c = sqlite3.connect("/config/arrjanitor.db")
cols = ",".join(chr(34) + r[1] + chr(34) for r in c.execute("pragma table_info(audit_log)") if r[1] != "id")
c.execute(f"insert into audit_log ({cols}) select {cols} from audit_log order by id desc limit 1"); c.commit()' || fail "$c: history change"
		fi
		before="$(digest "$V")"
		start "$NEW" "$V"
		o="$(outcome)"
		after="$(digest "$V")"
		[ "$o" = "exit 4" ] || fail "$c: expected exit 4, got $o"
		[ "$before" = "$after" ] || fail "$c: database changed ($before -> $after)"
		logs | grep -q 'What to do' || fail "$c: no manual steps in the log"
		echo "ok   $c: $o, database unchanged ($after), log: $(logs | grep -o 'the database.s [a-z_, ]* changed after\|runs or audit entries newer than the backup' | head -1)"
		;;
	backup-missing | backup-corrupt)
		interrupted_vol "$V"
		make_half "$V"
		if [ "$c" = backup-missing ]; then
			py "$V" 'import glob, os; [os.remove(f) for f in glob.glob("/config/backups/arrjanitor-0006-*.db")]' >/dev/null
		else
			py "$V" 'import glob, os
f = glob.glob("/config/backups/arrjanitor-0006-*.db")[0]
with open(f, "r+b") as h: h.seek(2 * 4096); h.write(os.urandom(4 * 4096))' >/dev/null
		fi
		before="$(digest "$V")"
		start "$NEW" "$V"
		o="$(outcome)"
		after="$(digest "$V")"
		[ "$o" = "exit 4" ] || fail "$c: expected exit 4, got $o"
		[ "$before" = "$after" ] || fail "$c: database changed"
		echo "ok   $c: $o, database unchanged; log: $(logs | grep -o 'its backup .* cannot be used: [^.]*' | head -1 | cut -c1-200)"
		;;
	kill-retry)
		interrupted_vol "$V"
		make_half "$V"
		inject_start "$NEW" "$V" # the restore runs, then the retried migration dies at the same point
		o="$(outcome)"
		logs | grep -q 'restored the verified backup' || fail "$c: no restore before the retry"
		logs | grep -q 'INJECTED EXIT' || fail "$c: the retry was not interrupted"
		echo "ok   $c: restore, then the retry killed ($o): $(state "$V" | cut -c1-200)"
		files1="$(files "$V")"
		start "$NEW" "$V"
		o="$(outcome)"
		[ "$o" = "exit 4" ] || fail "$c: start after a killed retry: expected exit 4, got $o"
		logs | grep -q 'restored the verified backup' && fail "$c: restored again after the killed retry"
		echo "ok   $c: next start $o: $(logs | grep -o 'failed twice in a row.\{0,80\}\|failed again.\{0,80\}' | head -1)"
		echo "     files: $files1"
		# The documented manual way out: restore-backup with the stopped server, then start.
		bk="$(py "$V" 'import glob; print(sorted(glob.glob("/config/backups/arrjanitor-0006-*.db"))[0])')"
		r="$(docker run --rm -u 99:100 -v "$V:/config" --entrypoint arrjanitor "$NEW" restore-backup "$bk" 2>&1)"
		echo "     restore-backup: $(echo "$r" | tail -2 | tr '\n' ' ' | cut -c1-300)"
		start "$NEW" "$V"
		o="$(outcome)"
		[ "$o" = healthy ] || fail "$c: after restore-backup: $o"
		docker stop "$P" >/dev/null
		same_as_ref "$V" "$c after restore-backup"
		;;
	restart-loop | guard-loop)
		interrupted_vol "$V"
		if [ "$c" = guard-loop ]; then # consistent database, second interruption: the loop guard under a restart policy
			inject_start "$NEW" "$V"
			outcome >/dev/null
		else
			make_half "$V"
		fi
		[ "$c" = restart-loop ] && py "$V" 'import sqlite3; c = sqlite3.connect("/config/arrjanitor.db"); c.execute("update settings set updated_at = datetime(\"now\", \"+1 minute\")"); c.commit()' >/dev/null
		before="$(digest "$V")"
		f1="$(files "$V")"
		start "$NEW" "$V" --restart unless-stopped
		sleep 45
		n="$(docker inspect -f '{{.RestartCount}}' "$P")"
		docker update --restart no "$P" >/dev/null
		docker stop "$P" >/dev/null 2>&1 || true
		after="$(digest "$V")"
		f2="$(files "$V")"
		[ "$n" -ge 3 ] || fail "$c: only $n restarts in 45 s"
		[ "$before" = "$after" ] || fail "$c: database changed over $n restarts"
		[ "$f1" = "$f2" ] || fail "$c: files changed over $n restarts: before $f1 after $f2"
		echo "ok   $c: $n restarts in 45 s (exit 4 each), database and file list unchanged ($f2)"
		;;
	restore-cli)
		copy_vol "$REF" "$V"
		start "$NEW" "$V"
		[ "$(outcome)" = healthy ] || fail "$c: server not healthy"
		bk="$(py "$V" 'import glob; print(sorted(glob.glob("/config/backups/arrjanitor-0006-*.db"))[0])')"
		lst="$(docker run --rm -u 99:100 -v "$V:/config" --entrypoint arrjanitor "$NEW" restore-backup 2>&1)"
		echo "     list while serving: $(echo "$lst" | tr '\n' ' ' | cut -c1-300)"
		before="$(digest "$V")"
		r="$(docker run --rm -u 99:100 -v "$V:/config" --entrypoint arrjanitor "$NEW" restore-backup "$bk" 2>&1)" && fail "$c: restore-backup ran while the server runs: $r"
		after="$(digest "$V")"
		[ "$before" = "$after" ] || fail "$c: database changed by a refused restore"
		echo "ok   $c: refused while serving: $(echo "$r" | tail -1 | cut -c1-160)"
		docker stop "$P" >/dev/null
		r="$(docker run --rm -u 99:100 -v "$V:/config" --entrypoint arrjanitor "$NEW" restore-backup "$bk" 2>&1)" ||
			fail "$c: restore-backup after a normal upgrade needs more than a stopped server: $(echo "$r" | tail -1 | cut -c1-200)"
		echo "ok   $c: after stop, without --force: $(echo "$r" | tail -1 | cut -c1-220)"
		st="$(state "$V")"
		echo "$st" | grep -q 'rev=0006' || fail "$c: not at 0006 after restoring the 0006 backup: $st"
		ls_="$(files "$V")"
		echo "$ls_" | grep -q 'arrjanitor.db.failed-' || fail "$c: no aside copy: $ls_"
		start "$NEW" "$V"
		[ "$(outcome)" = healthy ] || fail "$c: start after restore-backup"
		docker stop "$P" >/dev/null
		echo "ok   $c: aside kept, next start migrated again: $(state "$V" | cut -c1-60); files: $(files "$V")"
		;;
	stale-marker)
		copy_vol "$REF" "$V"
		bk="$(py "$V" 'import glob; print(sorted(glob.glob("/config/backups/arrjanitor-0006-*.db"))[0])')"
		py "$V" "import json; json.dump({'from_rev': '0006', 'to_rev': '$HEAD', 'backup': '$bk', 'attempt': 1, 'started_at': '2026-12-27T00:00:00+00:00', 'reason': 'migration'}, open('/config/arrjanitor.db.migrating', 'w'))" >/dev/null
		before="$(digest "$V")"
		start "$NEW" "$V"
		o="$(outcome)"
		docker stop "$P" >/dev/null 2>&1 || true
		after="$(digest "$V")"
		[ "$o" = healthy ] || fail "$c: $o"
		[ "$before" = "$after" ] || fail "$c: database changed"
		no_restore "$c" || true
		files "$V" | grep -q -E 'migrating|failed-' && fail "$c: marker or aside copy left: $(files "$V")"
		echo "ok   $c: $o, marker removed, nothing restored, database unchanged; log: $(logs | grep -o 'migration marker .* nothing restored' | cut -c1-140)"
		;;
	fresh)
		docker volume create "$V" >/dev/null
		start "$NEW" "$V"
		[ "$(outcome)" = healthy ] || fail "$c: fresh start"
		token="$(docker exec "$P" cat /config/setup-token)"
		curl -s -c "$JAR" -X POST "$BASE/auth/setup" -H 'content-type: application/json' \
			-d "{\"username\":\"owner\",\"password\":\"$PW\",\"setup_token\":\"$token\"}" | grep -q csrf_token || fail "$c: setup"
		for k in 1 2; do
			if ! { docker restart "$P" >/dev/null && [ "$(outcome)" = healthy ]; }; then fail "$c: restart $k"; fi
		done
		no_restore "$c" || true
		docker stop "$P" >/dev/null
		f="$(files "$V")"
		echo "$f" | grep -q -E 'backups/|failed-|migrating' && fail "$c: unexpected files: $f"
		echo "ok   $c: setup + 2 restarts, no backup, no restore: $f"
		;;
	user-objects)
		# Objects a user might add with sqlite3: an index and a table, on the 0006 database before the upgrade and on
		# the migrated database after it. Neither may look like a half migration.
		copy_vol "$SEED" "$V"
		py "$V" 'import sqlite3; c = sqlite3.connect("/config/arrjanitor.db"); c.execute("create index my_audit_idx on audit_log(actor, ts)"); c.execute("create table my_notes (id integer primary key, note text)"); c.commit()' >/dev/null
		start "$NEW" "$V"
		o="$(outcome)"
		[ "$o" = healthy ] || fail "$c 0006: $o"
		no_restore "$c 0006" || true
		docker stop "$P" >/dev/null
		py "$V" 'import sqlite3; c = sqlite3.connect("/config/arrjanitor.db"); c.execute("create index my_cand_idx on candidate(status, hash)"); c.execute("create table my_more (x)"); c.commit()' >/dev/null
		before="$(digest "$V")"
		start "$NEW" "$V"
		o="$(outcome)"
		docker stop "$P" >/dev/null 2>&1 || true
		[ "$o" = healthy ] || fail "$c $HEAD: $o"
		no_restore "$c $HEAD" || true
		[ "$before" = "$(digest "$V")" ] || fail "$c: database changed on a start at head"
		echo "ok   $c: user index + table before and after the upgrade: normal migration, no restore, objects kept"
		;;
	hand-restored)
		# A healthy database at head replaced by hand with its 0006 backup (no marker): a normal migration, no restore.
		copy_vol "$REF" "$V"
		py "$V" 'import glob, os, shutil
b = sorted(glob.glob("/config/backups/arrjanitor-0006-*.db"))[0]
for s in ("", "-wal", "-shm"):
    if os.path.exists("/config/arrjanitor.db" + s): os.remove("/config/arrjanitor.db" + s)
shutil.copy(b, "/config/arrjanitor.db")' >/dev/null
		start "$NEW" "$V"
		o="$(outcome)"
		[ "$o" = healthy ] || fail "$c: $o"
		no_restore "$c" || true
		logs | grep -q "database migrated 0006 -> $HEAD" || fail "$c: no normal migration"
		docker stop "$P" >/dev/null
		same_as_ref "$V" "$c"
		;;
	marker-variants)
		# On a healthy database at head: odd marker files must never lead to a restore.
		for mv in empty garbage missing-backup attempt2 tmp-only other-backup; do
			V="$P-mv-$mv"
			copy_vol "$REF" "$V"
			bk="$(py "$V" 'import glob; print(sorted(glob.glob("/config/backups/arrjanitor-0006-*.db"))[0])')"
			py "$V" "import json
m = '/config/arrjanitor.db.migrating'
d = {'from_rev': '0006', 'to_rev': '$HEAD', 'backup': '$bk', 'attempt': 1, 'started_at': '2026-12-27T00:00:00+00:00', 'reason': 'migration'}
v = '$mv'
if v == 'empty': open(m, 'w').close()
elif v == 'garbage': open(m, 'w').write('{not json')
elif v == 'missing-backup': d['backup'] = '/config/backups/nope.db'; json.dump(d, open(m, 'w'))
elif v == 'attempt2': d['attempt'] = 2; json.dump(d, open(m, 'w'))
elif v == 'tmp-only': json.dump(d, open(m + '.tmp', 'w'))
elif v == 'other-backup':
    import sqlite3; s = sqlite3.connect('/config/backups/arrjanitor-0006-20990101T000000Z.db'); s.execute('create table x(a)'); s.commit(); s.close()
    d['backup'] = '/config/backups/arrjanitor-0006-20990101T000000Z.db'; json.dump(d, open(m, 'w'))" >/dev/null
			before="$(digest "$V")"
			start "$NEW" "$V"
			o="$(outcome)"
			docker stop "$P" >/dev/null 2>&1 || true
			after="$(digest "$V")"
			if [ "$before" != "$after" ]; then
				fail "CRITICAL $c $mv: a healthy database was changed ($before -> $after)"
			elif [ "$o" != healthy ]; then
				fail "$c $mv: healthy database at head, but $o: $(logs | grep -o 'ArrJanitor did not start: .\{0,160\}' | head -1)"
			else
				left="$(files "$V" | tr ' ' '\n' | grep -E 'migrating|failed-|stale-marker' | tr '\n' ' ')"
				echo "$left" | grep -q -E 'migrating|failed-' && fail "$c $mv: marker or aside copy left: $left"
				echo "ok   $c $mv: healthy, unchanged, files: $left"
			fi
			docker rm -f "$P" >/dev/null 2>&1 || true
			docker volume rm "$V" >/dev/null
		done
		;;
	rollback-forgot-marker)
		# Interrupted upgrade, then the owner goes back to OLD by hand (restores the backup) but leaves the marker;
		# OLD serves and writes history; later NEW again. Nothing may be restored over the history.
		interrupted_vol "$V"
		py "$V" 'import glob, os, shutil
b = sorted(glob.glob("/config/backups/arrjanitor-0006-*.db"))[0]
for s in ("", "-wal", "-shm"):
    if os.path.exists("/config/arrjanitor.db" + s): os.remove("/config/arrjanitor.db" + s)
shutil.copy(b, "/config/arrjanitor.db")' >/dev/null
		start "$OLD" "$V"
		[ "$(outcome)" = healthy ] || fail "$c: OLD after rollback"
		login || fail "$c: login on OLD"
		api PATCH /settings '{"max_actions_per_run":7}' >/dev/null
		docker stop "$P" >/dev/null
		before="$(digest "$V")"
		start "$NEW" "$V"
		o="$(outcome)"
		docker stop "$P" >/dev/null 2>&1 || true
		after="$(digest "$V")"
		if logs | grep -q 'restored the verified backup'; then
			fail "CRITICAL $c: restored the backup over the history OLD wrote"
		elif [ "$o" = healthy ]; then
			v="$(py "$V" 'import sqlite3; print(sqlite3.connect("/config/arrjanitor.db").execute("select value from settings where key=\"max_actions_per_run\"").fetchone()[0])')"
			[ "$v" = 7 ] || fail "$c: the setting OLD wrote is gone ($v)"
			echo "ok   $c: healthy, migrated, nothing restored, OLD's change kept (cap $v): $(state "$V" | cut -c1-40)"
		else
			fail "$c: $o: $(logs | grep -o "ArrJanitor did not start: .\{0,200\}" | head -1)"
		fi
		;;
	foreign-marker)
		# A consistent 0006 database with a marker that names another install's backup (different settings): never
		# restored; normal migration.
		copy_vol "$SEED" "$V"
		py "$V" "import json, os, shutil, sqlite3
os.makedirs('/config/backups', exist_ok=True)
f = '/config/backups/arrjanitor-0006-20990101T000000Z.db'
shutil.copy('/config/arrjanitor.db', f)
c = sqlite3.connect(f); c.execute(\"update settings set value = 1 where key = 'max_actions_per_run'\"); c.execute('delete from audit_log'); c.commit(); c.close()
json.dump({'from_rev': '0006', 'to_rev': '$HEAD', 'backup': f, 'attempt': 1, 'started_at': '2099-01-01T00:00:00+00:00'}, open('/config/arrjanitor.db.migrating', 'w'))" >/dev/null || fail "$c: setup"
		start "$NEW" "$V"
		o="$(outcome)"
		[ "$o" = healthy ] || fail "$c: $o"
		consistent_resumed "$c"
		docker stop "$P" >/dev/null
		same_as_ref "$V" "$c"
		;;
	rc2-clean-stop)
		# The real rc.2 image (non-transactional) stopped right at the start of 0009, after 0008 committed: the
		# database is consistent at 0008, no marker; NEW must simply migrate on (no restore).
		copy_vol "$SEED" "$V"
		inject_start "$RC2" "$V" create_table:retired_torrent
		o="$(outcome)"
		logs | grep -q 'INJECTED EXIT' || fail "$c: injection did not fire in $RC2 ($o)"
		echo "     rc.2 stopped: $(state "$V" | cut -c1-90); files: $(files "$V")"
		start "$NEW" "$V"
		o="$(outcome)"
		[ "$o" = healthy ] || fail "$c: $o"
		no_restore "$c" || true
		logs | grep -q "database migrated 0008 -> $HEAD" || fail "$c: no normal 0008 -> $HEAD migration"
		docker stop "$P" >/dev/null
		same_as_ref "$V" "$c"
		;;
	last-release)
		copy_vol "$SEED" "$V-from"
		start "$LAST" "$V-from"
		[ "$(outcome)" = healthy ] || fail "$c: $LAST not healthy"
		docker stop "$P" >/dev/null
		from="$(state "$V-from" | sed 's/^rev=\([0-9]*\) .*/\1/')"
		[ "$from" != "$HEAD" ] || {
			echo "skip $c: $LAST is at the head revision $HEAD already"
			continue
		}
		before="$(digest "$V-from")"
		copy_vol "$V-from" "$V-ref"
		start "$NEW" "$V-ref"
		[ "$(outcome)" = healthy ] || fail "$c: uninterrupted $LAST -> $NEW"
		no_restore "$c uninterrupted" || true
		logs | grep -q "database migrated $from -> $HEAD" || fail "$c: no migration $from -> $HEAD"
		docker stop "$P" >/dev/null
		REF_TABLES="$(digest_tables "$V-ref")"
		for at in ${AJ_LAST_STOPS:-create_table: create_index:ix_listing_search_indexer batch_alter_table:torrent batch_alter_table:candidate stamp:$HEAD}; do
			v="$V-$(echo "$at" | tr -c 'a-z0-9\n' '-')"
			copy_vol "$V-from" "$v"
			inject_start "$NEW" "$v" "$at"
			o="$(outcome)"
			logs | grep -q 'INJECTED EXIT' || fail "$c $at: injection did not fire ($o)"
			[ "$before" = "$(digest "$v")" ] || fail "$c $at: the stopped migration left something behind: $(state "$v")"
			state "$v" | grep -q "rev=$from .*marker={" || fail "$c $at: no marker or another revision: $(state "$v")"
			start "$NEW" "$v"
			o="$(outcome)"
			[ "$o" = healthy ] || fail "$c $at: next start: $o"
			consistent_resumed "$c $at"
			n="$(files "$v" | tr ' ' '\n' | grep -c "backups/arrjanitor-$from-")"
			[ "$n" = 2 ] || fail "$c $at: expected the backup of each attempt, found $n"
			docker stop "$P" >/dev/null
			same_as_ref "$v" "$c stopped at $at"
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
echo "PASS recovery $OLD -> $NEW ($CASES)"
