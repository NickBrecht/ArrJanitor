#!/bin/sh
# Release consistency check. Every version string must agree before a tag is pushed:
#   backend/src/arrjanitor/__init__.py (DISPLAY_VERSION + __version__), backend/pyproject.toml, backend/uv.lock,
#   frontend/package.json + package-lock.json,
#   docs/api/openapi.json, a "## <version> - <date>" CHANGELOG.md section, the Unraid template's <Changes> entry,
#   and its <Repository>/<Beta> channel (:rc + Beta for release candidates, :latest for final releases).
# Usage: docker/dev/release-check.sh [TAG]   TAG = v<semver>, e.g. v2.0.0-rc.4 (CI passes the pushed tag).
# Without TAG it checks that the files agree with each other (run before tagging; CI runs it on every push).
# With TAG it also checks TAG == v<DISPLAY_VERSION> and that release notes exist (docs/releases/<version>.md or the
# CHANGELOG section). Prints the version and whether it is a pre-release; exits 1 on any mismatch.
set -eu
cd "$(dirname "$0")/../.."
TAG="${1:-}"
err=0
bad() { echo "FAIL: $*" >&2; err=1; }

ver="$(sed -n 's/^DISPLAY_VERSION = "\(.*\)"$/\1/p' backend/src/arrjanitor/__init__.py)"
[ -n "$ver" ] || { echo "FAIL: no DISPLAY_VERSION in backend/src/arrjanitor/__init__.py" >&2; exit 1; }
echo "$ver" | grep -Eq '^[0-9]+\.[0-9]+\.[0-9]+(-(alpha|beta|rc)\.[0-9]+)?$' || bad "DISPLAY_VERSION '$ver' is not X.Y.Z or X.Y.Z-(alpha|beta|rc).N"
# SemVer -> PEP 440: 2.0.0-rc.4 -> 2.0.0rc4, 2.0.0-beta.1 -> 2.0.0b1, 2.0.0-alpha.1 -> 2.0.0a1
pep="$(echo "$ver" | sed -e 's/-rc\./rc/' -e 's/-beta\./b/' -e 's/-alpha\./a/')"

py="$(sed -n 's/^__version__ = "\(.*\)"$/\1/p' backend/src/arrjanitor/__init__.py)"
[ "$py" = "$pep" ] || bad "__version__ '$py' != '$pep'"
pp="$(sed -n '/^\[project\]/,/^\[/s/^version = "\(.*\)"$/\1/p' backend/pyproject.toml)"
[ "$pp" = "$pep" ] || bad "backend/pyproject.toml version '$pp' != '$pep'"
ul="$(sed -n '/^name = "arrjanitor"$/{n;s/^version = "\(.*\)"$/\1/p;}' backend/uv.lock)"
[ "$ul" = "$pep" ] || bad "backend/uv.lock arrjanitor version '$ul' != '$pep' (run uv lock)"
fl="$(python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print(d["version"], d["packages"][""]["version"])' frontend/package-lock.json)"
[ "$fl" = "$ver $ver" ] || bad "frontend/package-lock.json versions '$fl' != '$ver' (run npm install --package-lock-only)"
fe="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["version"])' frontend/package.json)"
[ "$fe" = "$ver" ] || bad "frontend/package.json version '$fe' != '$ver'"
oa="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["info"]["version"])' docs/api/openapi.json)"
[ "$oa" = "$ver" ] || bad "docs/api/openapi.json info.version '$oa' != '$ver'"
grep -Eq "^## $(echo "$ver" | sed 's/\./\\./g') - [0-9]{4}-[0-9]{2}-[0-9]{2}\$" CHANGELOG.md || bad "CHANGELOG.md has no '## $ver - YYYY-MM-DD' section"

# Unraid only offers an update when the digest of the template's tag changes, so the template follows a moving tag:
# :rc (with <Beta>true</Beta>) while the version is a release candidate, :latest (no Beta) once it is final.
repo="$(sed -n 's:.*<Repository>\(.*\)</Repository>.*:\1:p' unraid/arrjanitor.xml)"
beta="$(sed -n 's:.*<Beta>\(.*\)</Beta>.*:\1:p' unraid/arrjanitor.xml)"
case "$ver" in
*-rc.*) if ! { [ "$repo" = ghcr.io/nickbrecht/arrjanitor:rc ] && [ "$beta" = true ]; }; then
	bad "unraid/arrjanitor.xml: Repository '$repo' Beta '$beta', want ghcr.io/nickbrecht/arrjanitor:rc with <Beta>true</Beta> for $ver"
fi ;;
*-*) case "$repo" in ghcr.io/nickbrecht/arrjanitor:rc | ghcr.io/nickbrecht/arrjanitor:latest) ;;
	*) bad "unraid/arrjanitor.xml: Repository '$repo', want :rc or :latest (alpha/beta tags get no moving tag)" ;; esac ;;
*) if ! { [ "$repo" = ghcr.io/nickbrecht/arrjanitor:latest ] && [ "$beta" != true ]; }; then
	bad "unraid/arrjanitor.xml: Repository '$repo' Beta '$beta', want ghcr.io/nickbrecht/arrjanitor:latest without <Beta>true</Beta> for $ver"
fi ;;
esac
grep -q "^### $ver " unraid/arrjanitor.xml || bad "unraid/arrjanitor.xml <Changes> has no '### $ver (date)' entry"

if [ -n "$TAG" ]; then
	[ "$TAG" = "v$ver" ] || bad "tag '$TAG' != 'v$ver' (DISPLAY_VERSION): bump the version files or fix the tag"
	[ -f "docs/releases/$ver.md" ] || echo "note: no docs/releases/$ver.md; release notes come from the CHANGELOG section"
fi

[ "$err" = 0 ] || exit 1
case "$ver" in *-*) pre=true ;; *) pre=false ;; esac
echo "ok   version $ver (PEP 440 $pep), prerelease=$pre${TAG:+, tag $TAG}"
