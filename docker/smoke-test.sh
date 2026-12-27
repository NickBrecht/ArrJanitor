#!/bin/sh
# Container smoke test: health, non-root uid, /config ownership follows PUID/PGID, secret files 0600 at UMASK 022,
# setup token (log + file), security headers, Host allow-list, restart keeps state, reset-password (root refused,
# PUID works), PUID=0 refused.
# Usage: docker/smoke-test.sh [image]   (default arrjanitor:dev). Publishes on 127.0.0.1 only.
set -eu
IMAGE="${1:-arrjanitor:dev}"
NAME="aj-smoke-$$"
VOL="aj-smoke-$$"
PORT="${AJ_SMOKE_PORT:-18499}"
BASE="http://127.0.0.1:$PORT/api/v1"
fail() {
	echo "FAIL: $*" >&2
	docker logs "$NAME" 2>&1 | tail -20 >&2 || true
	exit 1
}
cleanup() { docker rm -f "$NAME" >/dev/null 2>&1 || true; docker volume rm "$VOL" >/dev/null 2>&1 || true; }
trap cleanup EXIT

wait_healthy() {
	i=0
	until [ "$(docker inspect -f '{{.State.Health.Status}}' "$NAME")" = healthy ]; do
		i=$((i + 1))
		[ $i -lt 90 ] || fail "container not healthy after 90s"
		sleep 1
	done
}

start() { # PUID PGID UMASK
	docker run -d --name "$NAME" -p "127.0.0.1:$PORT:8484" -e PUID="$1" -e PGID="$2" -e UMASK="$3" \
		--health-interval=2s --health-start-period=60s -v "$VOL:/config" "$IMAGE" >/dev/null
}

start 99 100 022
wait_healthy
echo "ok   healthy: $(curl -fsS "$BASE/health")"
uids="$(docker exec "$NAME" sh -c 'grep -E "^(Uid|Gid):" /proc/1/status | tr -s "\t" " "')"
echo "$uids" | grep -q "Uid: 99 99 99 99" || fail "app not running as uid 99: $uids"
echo "$uids" | grep -q "Gid: 100 100 100 100" || fail "app not running as gid 100: $uids"
echo "ok   pid 1 runs as 99:100"
own="$(docker exec "$NAME" stat -c '%u:%g %a' /config/arrjanitor.db /config/setup-token /config/logs)"
want="$(printf '99:100 600\n99:100 600\n99:100 700')"
[ "$own" = "$want" ] || fail "config modes at UMASK 022: got '$own', want db/setup-token 600 and logs/ 700"
echo "ok   /config/arrjanitor.db + setup-token 600, logs/ 700 (UMASK 022), owner 99:100"

token="$(docker exec "$NAME" cat /config/setup-token)"
docker logs "$NAME" 2>&1 | grep -q "Setup token: $token" || fail "setup token not in the container log"
hdrs="$(curl -sS -D - -o /dev/null "http://127.0.0.1:$PORT/")"
for h in "content-security-policy: default-src 'self'" "x-frame-options: DENY" "x-content-type-options: nosniff"; do
	printf '%s' "$hdrs" | tr -d '\r' | grep -qi "^$h" || fail "missing header '$h' on /"
done
printf '%s' "$hdrs" | grep -qi '^server:' && fail "server header present"
printf '%s' "$hdrs" | grep -qi '^content-type: text/html' || fail "SPA index not served"
echo "ok   SPA served with CSP / X-Frame-Options / nosniff, no server header"
code="$(curl -s -o /dev/null -w '%{http_code}' -H 'Host: attacker.example' "$BASE/health")"
[ "$code" = 400 ] || fail "foreign Host header returned $code, want 400"
echo "ok   Host: attacker.example -> 400 invalid_host"

code="$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/auth/setup" -H 'content-type: application/json' \
	-d '{"username":"admin","password":"smoke-test-pw","setup_token":"wrong-token"}')"
[ "$code" = 401 ] || fail "wrong setup token returned $code, want 401"
code="$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/auth/setup" -H 'content-type: application/json' \
	-d "{\"username\":\"admin\",\"password\":\"smoke-test-pw\",\"setup_token\":\"$token\"}")"
[ "$code" = 201 ] || fail "setup returned $code"
docker exec "$NAME" test ! -e /config/setup-token || fail "setup-token file still present after setup"
echo "ok   wrong setup token 401, right one 201, token file removed"
docker restart "$NAME" >/dev/null
wait_healthy
curl -fsS "$BASE/auth/state" | grep -q '"setup_required":false' || fail "state lost across restart"
echo "ok   restart keeps state"

login() { curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/auth/login" -H 'content-type: application/json' \
	-d "{\"username\":\"admin\",\"password\":\"$1\"}"; }
if out="$(echo 'smoke-new-pw-1' | docker exec -i "$NAME" arrjanitor reset-password --password-stdin 2>&1)"; then
	fail "reset-password as root was accepted"
fi
echo "$out" | grep -q -- "-u 99:100" || fail "root refusal does not name the app user: $out"
out="$(echo 'smoke-new-pw-1' | docker exec -i -u 99:100 "$NAME" arrjanitor reset-password --password-stdin 2>&1)" ||
	fail "reset-password as 99:100 failed: $out"
echo "$out" | grep -q "Password changed for 'admin'" || fail "unexpected reset output: $out"
[ "$(login smoke-test-pw)" = 401 ] || fail "old password still works after reset"
[ "$(login smoke-new-pw-1)" = 200 ] || fail "new password rejected after reset"
bad="$(docker exec "$NAME" find /config ! -user 99)"
[ -z "$bad" ] || fail "files not owned by the app user after reset: $bad"
echo "ok   reset-password: root refused with the -u 99:100 hint; as 99:100 the new password works, the old one not"

docker rm -f "$NAME" >/dev/null
start 1000 1000 022
wait_healthy
own="$(docker exec "$NAME" stat -c '%u:%g' /config/arrjanitor.db)"
[ "$own" = "1000:1000" ] || fail "ownership did not follow new PUID/PGID: $own"
echo "ok   PUID/PGID change re-owns /config ($own)"
docker rm -f "$NAME" >/dev/null

if docker run --rm -e PUID=0 "$IMAGE" >/dev/null 2>&1; then fail "PUID=0 was accepted"; fi
echo "ok   PUID=0 refused"
echo "PASS $IMAGE ($(docker image inspect -f '{{.Size}}' "$IMAGE") bytes)"
