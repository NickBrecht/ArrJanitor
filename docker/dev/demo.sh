#!/bin/sh
# Acceptance demo: ArrJanitor (image built from a clean HEAD) + mock Sonarr/Radarr/Deluge/qBittorrent/Plex,
# in rootless Docker, reachable only on 127.0.0.1.
#
#   docker/dev/demo.sh start      # build images, start mocks + app, print URL, setup token, service URLs
#   docker/dev/demo.sh status
#   docker/dev/demo.sh stop       # remove containers and network; app state (volume) is kept
#   docker/dev/demo.sh reset      # stop and delete the app state (next start = first run again)
#
#   AJ_DEMO_WORLD=owner|scale     # owner (default): ~350 torrents; scale: ~3,700 torrents / ~49k history / 21k Plex
#   AJ_DEMO_PORT=18484            # host port of the UI
#   AJ_DEMO_BIND=127.0.0.1        # OPTIONAL: host address the UI port is published on (default loopback only).
#                                 # Any other value (e.g. a LAN address) exposes the UI beyond this machine: only
#                                 # with the owner's approval. The mock ports always stay on 127.0.0.1.
#   AJ_DEMO_NOBUILD=1             # reuse the existing images
#   AJ_DEMO_IMAGE=arrjanitor:X    # app image tag (default arrjanitor:<version of HEAD>, e.g. arrjanitor:2.0.0-rc.1)
#
# The worlds are the mocks' built-in scenarios "demo" (realistic) and "scale", built when the mocks start. The mocks
# keep their world in memory: every start (and every restart of the mocks container) brings back the world,
# including torrents ArrJanitor removed earlier, with dates rebased to "now". The app state (account, sources,
# rules, candidates, audit) lives in a Docker volume per world and survives stop/start.
#
# Why two containers: under rootless Docker the app container cannot reach the host's 127.0.0.1 (rootlesskit
# --disable-host-loopback), and the mocks only listen on loopback. So the mocks run in their own container on
# the private network "aj-demo" (bound to 0.0.0.0 inside that container with --host) and the app reaches them
# as http://aj-demo-mocks:<port>. Their ports are also published on 127.0.0.1 for the control API
# (/__mock__/calls, /__mock__/faults).
set -eu
repo="$(cd "$(dirname "$0")/../.." && pwd)"
"$repo/docker/dev/rootless-docker.sh" start >/dev/null
eval "$("$repo/docker/dev/rootless-docker.sh" env)"

WORLD="${AJ_DEMO_WORLD:-owner}"
PORT="${AJ_DEMO_PORT:-18484}"
BIND="${AJ_DEMO_BIND:-127.0.0.1}"
NET=aj-demo
APP=aj-demo
MOCKS=aj-demo-mocks
VOL=aj-demo-config
[ "$WORLD" = owner ] || VOL="aj-demo-config-$WORLD" # each world keeps its own app state
STATE="${AJ_TOOLCHAIN:-$HOME/.local/share/arrjanitor-toolchain}/demo"
VERSION="$(git -C "$repo" show HEAD:frontend/package.json | sed -n 's/^  "version": "\(.*\)",$/\1/p')"
IMAGE="${AJ_DEMO_IMAGE:-arrjanitor:${VERSION:-dev}}"
MOCK_PORTS="sonarr:18989 radarr:17878 deluge:18112 qbittorrent:18080 plex:32401"

build() {
	mkdir -p "$STATE"
	AJ_IMAGE_TAG="$IMAGE" "$repo/docker/dev/build.sh" >"$STATE/build.log" 2>&1 || { tail -30 "$STATE/build.log"; exit 1; }
	ctx="$(mktemp -d "${TMPDIR:-/tmp}/aj-mocks-ctx.XXXXXX")"
	git -C "$repo" archive HEAD | tar -x -C "$ctx"
	mkdir -p "$ctx/docker" && cp -R "$repo/docker/." "$ctx/docker/"
	docker build -q -t arrjanitor-mocks:dev --build-arg APP_IMAGE="$IMAGE" -f "$ctx/docker/dev/mocks.Dockerfile" "$ctx" >/dev/null
	rm -rf "$ctx"
}

kinds() {
	case "$WORLD" in
	scale) echo "sonarr,deluge,plex" ;;
	*) echo "sonarr,radarr,deluge,qbittorrent,plex" ;;
	esac
}

start() {
	[ "${AJ_DEMO_NOBUILD:-0}" = 1 ] || build
	case "$WORLD" in owner) scenario=demo ;; *) scenario="$WORLD" ;; esac
	if [ "$BIND" != 127.0.0.1 ]; then
		echo "WARNING: publishing the UI on $BIND:$PORT, reachable beyond this machine (AJ_DEMO_BIND)" >&2
	fi
	docker network inspect "$NET" >/dev/null 2>&1 || docker network create "$NET" >/dev/null
	docker rm -f "$MOCKS" "$APP" >/dev/null 2>&1 || true
	pub=""
	for kp in $MOCK_PORTS; do pub="$pub -p 127.0.0.1:${kp#*:}:${kp#*:}"; done
	# shellcheck disable=SC2086
	docker run -d --name "$MOCKS" --network "$NET" $pub arrjanitor-mocks:dev \
		--scenario "$scenario" --host 0.0.0.0 --ports default --kinds "$(kinds)" >/dev/null
	docker run -d --name "$APP" --label "aj.world=$WORLD" --network "$NET" -p "$BIND:$PORT:8484" -v "$VOL:/config" \
		-e TZ="${TZ:-Etc/UTC}" --security-opt no-new-privileges "$IMAGE" >/dev/null
	i=0
	until [ "$(docker inspect -f '{{.State.Health.Status}}' "$APP")" = healthy ]; do
		i=$((i + 1))
		[ $i -lt 90 ] || { docker logs "$APP" | tail -20; exit 1; }
		sleep 1
	done
	status
}

status() {
	if ! docker inspect "$APP" >/dev/null 2>&1; then echo "demo not running"; return 1; fi
	WORLD="$(docker inspect -f '{{index .Config.Labels "aj.world"}}' "$APP")"
	addr="$(docker inspect -f '{{(index (index .HostConfig.PortBindings "8484/tcp") 0).HostIp}}' "$APP")"
	PORT="$(docker inspect -f '{{(index (index .HostConfig.PortBindings "8484/tcp") 0).HostPort}}' "$APP")"
	echo "ArrJanitor:  http://${addr:-127.0.0.1}:$PORT   ($(docker inspect -f '{{.State.Health.Status}}' "$APP"), world: $WORLD, image: $(docker inspect -f '{{.Config.Image}}' "$APP"))"
	if docker exec "$APP" test -f /config/setup-token 2>/dev/null; then
		echo "Setup token: $(docker exec "$APP" cat /config/setup-token)"
		echo "             (also: docker logs $APP | grep 'Setup token', file /config/setup-token in the container)"
	else
		echo "Setup:       done (state in Docker volume $VOL)"
	fi
	echo "Enter these URLs in ArrJanitor (container network names):"
	echo "  Sonarr       http://$MOCKS:18989   API key mock-sonarr-key"
	[ "$WORLD" = scale ] || echo "  Radarr       http://$MOCKS:17878   API key mock-radarr-key"
	echo "  Deluge       http://$MOCKS:18112   password mock-deluge"
	[ "$WORLD" = scale ] || echo "  qBittorrent  http://$MOCKS:18080   admin / mock-qbit"
	echo "  Plex         http://$MOCKS:32401   token mock-plex-token, mappings /data/movies -> /media/movies, /data/tv -> /media/tv"
	echo "Mock control API from the host: http://127.0.0.1:<port>/__mock__/calls (ports as above)"
}

stop() {
	docker rm -f "$APP" "$MOCKS" >/dev/null 2>&1 || true
	docker network rm "$NET" >/dev/null 2>&1 || true
	echo "demo stopped (app state kept in volume $VOL; 'reset' deletes it)"
}

case "${1:-}" in
start) start ;;
status) status ;;
stop) stop ;;
reset)
	stop
	docker volume rm "$VOL" >/dev/null 2>&1 || true
	echo "state deleted"
	;;
*)
	echo "usage: $0 start|status|stop|reset" >&2
	exit 2
	;;
esac
