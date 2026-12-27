#!/bin/sh
# Build the image from a clean snapshot of a git revision (default HEAD), not from the working tree, so that
# teammates' uncommitted edits never leak into the image.
#   docker/dev/build.sh [REV] [extra docker build args...]
#   AJ_BUILD_WORKTREE=1 docker/dev/build.sh      # build the working tree instead (still honours .dockerignore)
#   AJ_BUILD_OVERLAY="a/file b/file" docker/dev/build.sh   # HEAD + these working-tree files (stopgap only)
#   AJ_IMAGE_TAG=arrjanitor:2.0.0-rc.1 docker/dev/build.sh  # tag (default arrjanitor:dev)
# Uncommitted changes to the packaging files themselves (Dockerfile, .dockerignore, docker/) are overlaid so
# the packaging can be tested before it is committed.
set -eu
repo="$(cd "$(dirname "$0")/../.." && pwd)"
eval "$("$repo/docker/dev/rootless-docker.sh" env)"
rev="${1:-HEAD}"
[ $# -gt 0 ] && shift
tag="${AJ_IMAGE_TAG:-arrjanitor:dev}"
# Image version label = the SemVer release version of that revision (frontend/package.json, e.g. 2.0.0-rc.1; the
# Python package carries the PEP 440 form 2.0.0rc1). The CI derives the same value from the git tag v2.0.0-rc.1.
version="$(git -C "$repo" show "$rev:frontend/package.json" | sed -n 's/^  "version": "\(.*\)",$/\1/p')"
[ -n "$version" ] || { echo "no version in $rev:frontend/package.json" >&2; exit 1; }

if [ "${AJ_BUILD_WORKTREE:-0}" = 1 ]; then
	ctx="$repo"
else
	ctx="$(mktemp -d "${TMPDIR:-/tmp}/arrjanitor-ctx.XXXXXX")"
	trap 'rm -rf "$ctx"' EXIT
	git -C "$repo" archive "$rev" | tar -x -C "$ctx"
	cp "$repo/Dockerfile" "$repo/.dockerignore" "$ctx/"
	mkdir -p "$ctx/docker" && cp -R "$repo/docker/." "$ctx/docker/"
	for f in ${AJ_BUILD_OVERLAY:-}; do
		mkdir -p "$ctx/$(dirname "$f")" && cp "$repo/$f" "$ctx/$f"
		echo "overlay from working tree: $f"
	done
	echo "build context: $rev ($(git -C "$repo" rev-parse --short "$rev")) + packaging files from the working tree"
fi
docker build -t "$tag" --build-arg VERSION="$version" "$@" "$ctx"
docker image ls "$tag"
