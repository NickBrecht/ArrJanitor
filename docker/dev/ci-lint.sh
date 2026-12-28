#!/bin/sh
# Runs the `packaging` job's lint steps exactly as .github/workflows/ci.yml does, with the same tool
# versions: shellcheck 0.9.0 (what ubuntu-24.04 runners ship preinstalled), hadolint 2.17.0, plus
# actionlint and the Unraid template + ca_profile.xml check. Default shellcheck severity, so info findings fail.
# Override the binaries with SHELLCHECK=, HADOLINT=, ACTIONLINT= (versions are still checked).
set -eu
cd "$(dirname "$0")/../.."
Q="$HOME/.local/share/arrjanitor-toolchain/qa-bin"
SHELLCHECK="${SHELLCHECK:-$Q/shellcheck-0.9.0}"
HADOLINT="${HADOLINT:-$Q/hadolint}"
ACTIONLINT="${ACTIONLINT:-$Q/actionlint}"

"$SHELLCHECK" --version | grep -qx 'version: 0.9.0' || { echo "need shellcheck 0.9.0 (CI runner version): $SHELLCHECK" >&2; exit 2; }
"$HADOLINT" --version | grep -q ' 2\.17\.0' || { echo "need hadolint 2.17.0 (pinned in the workflow): $HADOLINT" >&2; exit 2; }

rc=0
echo "== shellcheck 0.9.0 (workflow command)"
"$SHELLCHECK" docker/entrypoint.sh docker/smoke-test.sh docker/dev/*.sh || rc=1
echo "== hadolint"
"$HADOLINT" Dockerfile || rc=1
echo "== actionlint"
"$ACTIONLINT" -shellcheck="$SHELLCHECK" || rc=1
echo "== Unraid template and ca_profile.xml"
python3 unraid/validate_template.py unraid/arrjanitor.xml ca_profile.xml || rc=1
if [ "$rc" = 0 ]; then echo "ci-lint ok"; else echo "ci-lint FAILED"; fi
exit "$rc"
