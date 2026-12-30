#!/bin/sh
# Scan time and number of Deluge calls of two images for the same scale world (about 3,700 torrents, 49k history
# records), each with fresh mocks and a fresh /config, one after the other.
#   docker/dev/scale-compare.sh OLD_IMAGE NEW_IMAGE   (e.g. ghcr.io/nickbrecht/arrjanitor:2.0.0-rc.6 arrjanitor:2.1.0-rc.1)
# NEW runs twice: as it is, and with clean_unregistered on. Fails when a report scan of NEW asks Deluge for torrents more
# often than OLD (the setting on or off: the tracker text is in the listing), makes more than 4 other calls more (daemon
# identity), or takes more than AJ_SCALE_FACTOR (1.5) times as long plus 1 s. A run that acts lists again before and after (SPEC 4.6 L4, 7): reported, not compared.
# Own names aj-scale-<pid>*, random ports on 127.0.0.1. AJ_MOCKS_WORKTREE=1: mocks from the working tree, not HEAD.
set -eu
OLD="${1:?old image}"
NEW="${2:?new image}"
repo="$(cd "$(dirname "$0")/../.." && pwd)"
"$repo/docker/dev/rootless-docker.sh" start >/dev/null
eval "$("$repo/docker/dev/rootless-docker.sh" env)"
PY="${AJ_PYTHON:-$repo/backend/.venv/bin/python}"
N="aj-scale-$$"
W="$(mktemp -d "${TMPDIR:-/tmp}/aj-scale.XXXXXX")"
stop() {
	docker rm -f -v "$N" "$N-mocks" >/dev/null 2>&1 || true
	docker volume rm "$N" >/dev/null 2>&1 || true
}
cleanup() {
	stop
	docker network rm "$N" >/dev/null 2>&1 || true
	docker rmi "$N-mocks:tmp" >/dev/null 2>&1 || true
	rm -rf "$W"
}
trap cleanup EXIT
port_of() { docker port "$1" "$2/tcp" | head -1 | sed 's/.*://'; }

mkdir -p "$W/ctx/backend"
if [ "${AJ_MOCKS_WORKTREE:-0}" = 1 ]; then
	cp -R "$repo/backend/mocks" "$W/ctx/backend/"
else
	git -C "$repo" archive HEAD backend/mocks | tar -x -C "$W/ctx"
fi
docker build -q -t "$N-mocks:tmp" --build-arg APP_IMAGE="$NEW" -f "$repo/docker/dev/mocks.Dockerfile" "$W/ctx" >/dev/null
docker network create "$N" >/dev/null
AJ_MOCKS="http://$N-mocks"
export AJ_MOCKS

measure() { # LABEL IMAGE [scale_measure options...]
	label="$1" image="$2"
	shift 2
	stop
	docker volume create "$N" >/dev/null
	docker run -d --name "$N-mocks" --network "$N" -p 127.0.0.1::18112 "$N-mocks:tmp" \
		--scenario scale --host 0.0.0.0 --ports default --kinds sonarr,deluge,plex >/dev/null
	docker run -d --name "$N" --network "$N" -p 127.0.0.1::8484 -v "$N:/config" --health-interval=2s \
		--health-start-period=60s "$image" >/dev/null
	i=0
	until [ "$(docker inspect -f '{{.State.Health.Status}}' "$N")" = healthy ]; do
		i=$((i + 1))
		[ $i -lt 90 ] || {
			echo "FAIL: $image not healthy" >&2
			exit 1
		}
		sleep 1
	done
	AJ_BASE="http://127.0.0.1:$(port_of "$N" 8484)/api/v1"
	AJ_CTL="deluge=http://127.0.0.1:$(port_of "$N-mocks" 18112)"
	export AJ_BASE AJ_CTL
	"$PY" "$repo/docker/dev/scale_measure.py" "$(docker exec "$N" cat /config/setup-token)" --json "$W/$label.json" "$@" \
		>"$W/$label.log" || {
		cat "$W/$label.log" >&2
		exit 1
	}
	echo "     $label $image: $(docker stats --no-stream --format '{{.MemUsage}}' "$N"), database $(docker exec "$N" du -m /config/arrjanitor.db | cut -f1) MB"
}
measure old "$OLD" --steady 5 --act
measure new "$NEW" --steady 5 --act
measure new-unregistered "$NEW" --steady 5 --clean-unregistered
"$PY" - "$W" "${AJ_SCALE_FACTOR:-1.5}" <<'PYEND'
import json, sys
w, factor = sys.argv[1], float(sys.argv[2])
d = {k: json.load(open(f"{w}/{k}.json")) for k in ("old", "new", "new-unregistered")}
bad = 0
for run in d["old"]:
    for k in d:
        if run not in d[k]:
            continue
        x, o = d[k][run], d["old"][run]
        n, m = sum(x["calls"].values()), sum(o["calls"].values())
        note = ""
        if run != "act" and k != "old":
            t, u = (sum(v for c, v in r["calls"].items() if "torrent" in c) for r in (x, o))
            if t > u:
                note += "  MORE TORRENT CALLS"
            if n - t > m - u + 4:
                note += "  MORE OTHER CALLS"
            if x["seconds"] > o["seconds"] * factor + 1:
                note += "  SLOWER"
            bad += bool(note)
        print(f"{run:8} {k:17} {x['seconds']:7.2f} s {n:4} calls {json.dumps(x['calls'])}{note}")
print("FAIL" if bad else "PASS", "scale comparison")
sys.exit(bool(bad))
PYEND
