#!/bin/sh
# Checks a published release image the way a user gets it: anonymously, from the registry.
# Usage: docker/dev/verify-published.sh VERSION [DIGEST]
#   VERSION  e.g. 2.0.0-rc.4 (a leading v is accepted)
#   DIGEST   optional sha256:... index digest from the CI run summary; the tag must point at it
# Env: AJ_IMAGE (default ghcr.io/nickbrecht/arrjanitor), AJ_SMOKE_PORT (passed to the smoke test).
# Checks: the tag resolves without credentials (package public); it is a multi-arch index with linux/amd64 and
# linux/arm64; index annotations and both platforms' labels carry title, description, licence MIT, source = the
# GitHub repo, version = VERSION and a revision; moving tags: an -rc is :rc and never :latest/:X/:X.Y, a final
# release is :latest, :X.Y, :X and :rc (run it right after publishing); then pulls by digest and runs docker/smoke-test.sh on it, whose /api/v1/health must report VERSION.
# Exit 0 all good, 1 a check failed, 2 the image cannot be fetched (not published yet, or the package is private).
set -eu
cd "$(dirname "$0")/../.."
VERSION="${1:?usage: verify-published.sh VERSION [DIGEST]}"
VERSION="${VERSION#v}"
WANT_DIGEST="${2:-}"
IMAGE="${AJ_IMAGE:-ghcr.io/nickbrecht/arrjanitor}"
SOURCE="https://github.com/NickBrecht/ArrJanitor"
REF="$IMAGE:$VERSION"
err=0
bad() { echo "FAIL: $*" >&2; err=1; }

# Anonymous: an empty client config (no stored registry logins); keep the CLI plugins (buildx) of the real one.
REAL_CFG="${DOCKER_CONFIG:-$HOME/.docker}"
ANON="$(mktemp -d)"
trap 'rm -rf "$ANON"' EXIT
echo '{}' >"$ANON/config.json"
[ -d "$REAL_CFG/cli-plugins" ] && ln -s "$REAL_CFG/cli-plugins" "$ANON/cli-plugins"
export DOCKER_CONFIG="$ANON"
docker buildx version >/dev/null 2>&1 || { echo "FAIL: docker buildx is needed (imagetools)" >&2; exit 1; }

if ! raw="$(docker buildx imagetools inspect --raw "$REF" 2>"$ANON/err")"; then
	e="$(tr '\n' ' ' <"$ANON/err")"
	case "$e" in
	*403* | *denied* | *unauthorized* | *Unauthorized* | *forbidden* | *Forbidden*)
		echo "FAIL: anonymous pull of $REF DENIED: $e" >&2
		echo "      The ghcr package is private (the first publish always is), or nothing is published yet:" >&2
		echo "      ghcr answers both the same way. If the CI run for v$VERSION pushed the image, make the package" >&2
		echo "      public once: docs/RELEASING.md, one-time step 'Make the package public'." >&2 ;;
	*)
		echo "FAIL: cannot fetch $REF anonymously: $e" >&2
		echo "      Tag not published (check the CI run of v$VERSION) or the registry is unreachable." >&2 ;;
	esac
	exit 2
fi
digest="$(docker buildx imagetools inspect "$REF" --format '{{json .Manifest}}' |
	python3 -c 'import json,sys; print(json.load(sys.stdin)["digest"])')"
echo "ok   $REF resolves anonymously: $digest"
if [ -n "$WANT_DIGEST" ] && [ "$digest" != "$WANT_DIGEST" ]; then
	bad "$REF is $digest, expected $WANT_DIGEST (tag moved?)"
fi

# Index: media type, platforms, annotations.
checks="$(printf '%s' "$raw" | python3 -c '
import json, sys
version, source = sys.argv[1], sys.argv[2]
ix = json.load(sys.stdin)
mt = ix.get("mediaType", "")
if mt not in ("application/vnd.oci.image.index.v1+json", "application/vnd.docker.distribution.manifest.list.v2+json"):
    print("FAIL not a multi-arch index: " + mt)
    sys.exit()
plats = sorted({"%s/%s" % (m["platform"]["os"], m["platform"]["architecture"]) for m in ix["manifests"]
                if m.get("platform", {}).get("os") != "unknown"})
for p in ("linux/amd64", "linux/arm64"):
    print(("ok   platform " if p in plats else "FAIL missing platform ") + p)
print("info platforms " + " ".join(plats) + ", attestations %d" % sum(
    1 for m in ix["manifests"] if m.get("platform", {}).get("os") == "unknown"))
a = ix.get("annotations", {})
want = {"org.opencontainers.image.version": version, "org.opencontainers.image.source": source,
        "org.opencontainers.image.licenses": "MIT", "org.opencontainers.image.title": "ArrJanitor"}
for k, v in want.items():
    print(("ok   index " if a.get(k) == v else "FAIL index ") + "%s=%r" % (k, a.get(k)))
for k in ("org.opencontainers.image.description", "org.opencontainers.image.revision"):
    print(("ok   index " if a.get(k) else "FAIL index empty ") + "%s=%r" % (k, a.get(k)))
' "$VERSION" "$SOURCE")"
echo "$checks"
echo "$checks" | grep -q '^FAIL' && err=1

# Image config labels of every platform.
for p in linux/amd64 linux/arm64; do
	labels="$(docker buildx imagetools inspect "$REF" --format "{{json (index .Image \"$p\").Config.Labels}}" 2>/dev/null || echo null)"
	res="$(printf '%s' "$labels" | python3 -c '
import json, sys
version, source = sys.argv[1], sys.argv[2]
l = json.load(sys.stdin) or {}
want = {"org.opencontainers.image.version": version, "org.opencontainers.image.source": source,
        "org.opencontainers.image.licenses": "MIT"}
bad = ["%s=%r" % (k, l.get(k)) for k, v in want.items() if l.get(k) != v]
bad += ["%s empty" % k for k in ("org.opencontainers.image.description", "org.opencontainers.image.revision")
        if not l.get(k)]
print("FAIL " + ", ".join(bad) if bad else "ok   revision " + l["org.opencontainers.image.revision"])
' "$VERSION" "$SOURCE")"
	echo "$res ($p labels)"
	case "$res" in FAIL*) err=1 ;; esac
done

# Moving tags, checked right after publishing (so "this release" is the newest one):
#   X.Y.Z-rc.N -> :rc = this; :latest, :X, :X.Y never this.   X.Y.Z -> :latest, :X.Y, :X (from 1.x), :rc = this.
#   alpha/beta -> no moving tag points at it.
tagdigest() {
	docker buildx imagetools inspect "$IMAGE:$1" --format '{{json .Manifest}}' 2>/dev/null |
		python3 -c 'import json,sys; print(json.load(sys.stdin)["digest"])' 2>/dev/null || echo none
}
major="${VERSION%%.*}"
minor="$(echo "$VERSION" | cut -d. -f1-2)"
case "$VERSION" in
*-rc.*) is="rc" isnot="latest $major $minor" ;;
*-*) is="" isnot="rc latest $major $minor" ;;
0.*) is="latest $minor rc" isnot="" ;;
*) is="latest $major $minor rc" isnot="" ;;
esac
for t in $is; do
	d="$(tagdigest "$t")"
	if [ "$d" = "$digest" ]; then echo "ok   :$t = $VERSION"; else bad ":$t is $d, not $VERSION"; fi
done
for t in $isnot; do
	d="$(tagdigest "$t")"
	if [ "$d" = "$digest" ]; then bad ":$t points at pre-release $VERSION"; else echo "ok   :$t is not this pre-release ($d)"; fi
done

# Pull by digest (this host's platform) and run the smoke test; health must report VERSION.
docker pull -q "$IMAGE@$digest" >/dev/null || { echo "FAIL: docker pull $IMAGE@$digest" >&2; exit 1; }
out="$(docker/smoke-test.sh "$IMAGE@$digest" 2>&1)" || { echo "$out" >&2; bad "smoke test on $IMAGE@$digest"; }
echo "$out" | sed 's/^/     smoke: /'
echo "$out" | grep -q "\"version\":\"$VERSION\"" || bad "/api/v1/health does not report version $VERSION"

if [ "$err" = 0 ]; then
	echo "PASS $REF = $IMAGE@$digest"
else
	echo "FAILED $REF ($digest)"
	exit 1
fi
