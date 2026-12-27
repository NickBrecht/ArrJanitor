#!/bin/sh
# Rootless Docker for the ArrJanitor dev VM (no sudo, no systemd unit, nothing outside the toolchain dir).
#
#   docker/dev/rootless-docker.sh install   # one-time: download static docker + rootless extras
#   docker/dev/rootless-docker.sh start     # start dockerd as the current user (background)
#   docker/dev/rootless-docker.sh status
#   docker/dev/rootless-docker.sh stop
#   eval "$(docker/dev/rootless-docker.sh env)"   # point the docker CLI at this daemon
#
# See docker/dev/README.md for what this does and why.
set -eu

DOCKER_VERSION="${DOCKER_VERSION:-29.10.2}"
BUILDX_VERSION="${BUILDX_VERSION:-v0.39.1}"
AJ_TOOLCHAIN="${AJ_TOOLCHAIN:-$HOME/.local/share/arrjanitor-toolchain}"
D="$AJ_TOOLCHAIN/docker"
SOCK="$D/run/docker.sock"
PIDFILE="$D/run/rootlesskit.pid"
LOG="$D/run/dockerd.log"
: "${XDG_RUNTIME_DIR:=/run/user/$(id -u)}"
export XDG_RUNTIME_DIR

envs() {
	echo "export PATH=\"$D/bin:\$PATH\""
	echo "export DOCKER_HOST=\"unix://$SOCK\""
	echo "export DOCKER_CONFIG=\"$D/config\""
}

running() {
	[ -f "$PIDFILE" ] && kill -0 "$(cat "$PIDFILE")" 2>/dev/null
}

case "${1:-}" in
install)
	mkdir -p "$D/dl" "$D/bin"
	arch=$(uname -m)
	for f in "docker-$DOCKER_VERSION.tgz" "docker-rootless-extras-$DOCKER_VERSION.tgz"; do
		[ -f "$D/dl/$f" ] || curl -fsSL -o "$D/dl/$f" "https://download.docker.com/linux/static/stable/$arch/$f"
		tar -xzf "$D/dl/$f" -C "$D/bin" --strip-components=1
	done
	# buildx CLI plugin (BuildKit frontend for `docker build`); checksum verified against the release.
	mkdir -p "$D/config/cli-plugins"
	b="buildx-$BUILDX_VERSION.linux-amd64"
	[ "$arch" = aarch64 ] && b="buildx-$BUILDX_VERSION.linux-arm64"
	curl -fsSL -o "$D/dl/$b" "https://github.com/docker/buildx/releases/download/$BUILDX_VERSION/$b"
	curl -fsSL "https://github.com/docker/buildx/releases/download/$BUILDX_VERSION/checksums.txt" |
		grep " \\*$b\$" | sed 's/ \\*/  /' | (cd "$D/dl" && sha256sum -c -)
	install -m 0755 "$D/dl/$b" "$D/config/cli-plugins/docker-buildx"
	"$D/bin/docker" --version
	;;
start)
	if running; then echo "already running (pid $(cat "$PIDFILE"))"; exit 0; fi
	mkdir -p "$D/data" "$D/run" "$D/config"
	# /usr/sbin for sysctl and nft (used inside the rootless network namespace, not on the host).
	PATH="$D/bin:/usr/sbin:/sbin:$PATH"
	export PATH
	# Network: rootlesskit's built-in gvisor-tap-vsock driver (no slirp4netns/pasta on this VM).
	# Port driver "builtin"; host loopback disabled inside containers.
	export DOCKERD_ROOTLESS_ROOTLESSKIT_NET=gvisor-tap-vsock
	export DOCKERD_ROOTLESS_ROOTLESSKIT_PORT_DRIVER=builtin
	export DOCKERD_ROOTLESS_ROOTLESSKIT_DISABLE_HOST_LOOPBACK=true
	# No iptables on the VM: use the nftables firewall backend (nft runs inside the user namespace).
	# Published ports default to 127.0.0.1 so nothing is reachable from the LAN by accident.
	nohup dockerd-rootless.sh \
		--data-root "$D/data" \
		--exec-root "$D/run/exec" \
		--pidfile "$D/run/dockerd.pid" \
		-H "unix://$SOCK" \
		--firewall-backend=nftables \
		--ip=127.0.0.1 \
		>"$LOG" 2>&1 &
	echo $! >"$PIDFILE"
	i=0
	while [ ! -S "$SOCK" ] && [ $i -lt 30 ]; do sleep 1; i=$((i + 1)); done
	if [ -S "$SOCK" ]; then echo "dockerd started (pid $(cat "$PIDFILE")), log $LOG"; else
		echo "dockerd did not come up; see $LOG" >&2
		exit 1
	fi
	;;
stop)
	if running; then
		kill "$(cat "$PIDFILE")"
		i=0
		while running && [ $i -lt 20 ]; do sleep 1; i=$((i + 1)); done
	fi
	rm -f "$PIDFILE" "$SOCK"
	echo "stopped"
	;;
status)
	if running; then echo "running (pid $(cat "$PIDFILE"))"; else
		echo "not running"
		exit 1
	fi
	;;
env) envs ;;
*)
	echo "usage: $0 install|start|stop|status|env" >&2
	exit 2
	;;
esac
