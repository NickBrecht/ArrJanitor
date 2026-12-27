#!/bin/sh
# ArrJanitor container entrypoint (SPEC section 11).
#   PUID / PGID  numeric ids the app runs as (default 99:100, Unraid's nobody:users). 0 is refused.
#   UMASK        octal umask for files the app creates in /config (default 022).
#   TZ           time zone for log timestamps (default Etc/UTC). All stored data is UTC regardless.
# When started as root: makes /config owned by PUID:PGID, then drops privileges with setpriv
# (no supplementary groups, no capabilities, no_new_privs). When started non-root (`--user`): runs as is.
set -eu

CONFIG_DIR="${ARRJANITOR_CONFIG_DIR:-/config}"
PUID="${PUID:-99}"
PGID="${PGID:-100}"
UMASK="${UMASK:-022}"

die() {
	echo "entrypoint: $*" >&2
	exit 64
}

case "$PUID" in '' | *[!0-9]*) die "PUID must be a number, got '$PUID'" ;; esac
case "$PGID" in '' | *[!0-9]*) die "PGID must be a number, got '$PGID'" ;; esac
case "$UMASK" in '' | *[!0-7]*) die "UMASK must be octal (e.g. 022), got '$UMASK'" ;; esac
[ "${#UMASK}" -le 4 ] || die "UMASK must be at most 4 octal digits, got '$UMASK'"

if [ -n "${TZ:-}" ] && [ ! -e "/usr/share/zoneinfo/$TZ" ]; then
	echo "entrypoint: unknown TZ '$TZ', using UTC" >&2
	TZ=Etc/UTC
fi
export TZ

umask "$UMASK"

if [ "$(id -u)" = "0" ]; then
	[ "$PUID" != "0" ] || die "refusing to run as root: set PUID to a non-zero user id (Unraid default 99)"
	[ "$PGID" != "0" ] || die "refusing to run with group root: set PGID to a non-zero group id (Unraid default 100)"
	mkdir -p "$CONFIG_DIR"
	# Fix ownership only where it is wrong; never follow symlinks or leave the /config filesystem.
	find "$CONFIG_DIR" -xdev \( \! -user "$PUID" -o \! -group "$PGID" \) -exec chown -h "$PUID:$PGID" {} +
	chmod u+rwx "$CONFIG_DIR"
	export HOME="$CONFIG_DIR"
	echo "entrypoint: running as $PUID:$PGID, umask $UMASK, TZ $TZ, config $CONFIG_DIR"
	# Clearing the bounding set needs CAP_SETPCAP (bit 8); with --cap-drop ALL it is absent, and the
	# setuid to a non-root id plus no_new_privs already leaves the process with no capabilities.
	capeff="$(sed -n 's/^CapEff:[[:space:]]*//p' /proc/self/status)"
	bounding=""
	[ $((0x$capeff >> 8 & 1)) -eq 1 ] && bounding="--bounding-set=-all"
	# shellcheck disable=SC2086
	exec setpriv --reuid="$PUID" --regid="$PGID" --clear-groups --inh-caps=-all $bounding \
		--no-new-privs -- "$@"
fi

# Already non-root (docker run --user ...). /config must be writable by this user.
[ -w "$CONFIG_DIR" ] || die "$CONFIG_DIR is not writable by uid $(id -u); fix host permissions or drop --user"
export HOME="$CONFIG_DIR"
echo "entrypoint: running as $(id -u):$(id -g) (--user), umask $UMASK, TZ $TZ, config $CONFIG_DIR"
exec "$@"
