#!/bin/sh
# Prints the release notes for VERSION (e.g. 2.0.0-rc.4): docs/releases/VERSION.md if it exists, else the
# "## VERSION - date" section of CHANGELOG.md (without its heading). Exit 1 if neither exists.
# Used by the release job in .github/workflows/ci.yml; run it locally to preview the notes.
set -eu
cd "$(dirname "$0")/../.."
ver="${1:?usage: release-notes.sh VERSION}"
if [ -f "docs/releases/$ver.md" ]; then
	cat "docs/releases/$ver.md"
	exit 0
fi
out="$(awk -v h="## $ver - " 'index($0, h) == 1 { on = 1; next } on && /^## / { exit } on { print }' CHANGELOG.md)"
[ -n "$(echo "$out" | tr -d '[:space:]')" ] || { echo "no release notes for $ver (docs/releases/$ver.md or CHANGELOG.md section)" >&2; exit 1; }
printf '%s\n\nFull history: CHANGELOG.md\n' "$out"
