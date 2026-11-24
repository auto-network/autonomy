#!/usr/bin/env bash
# Track this worktree's PR CI now: refresh the Worktrees dashboard's PR
# snapshot and arm its smart-cadence terminal nag.
#
# PRs created with ``gh pr create`` and pushed with ``push-signed`` are
# tracked automatically; run this after a push the dashboard did not
# make, or to re-arm a watch whose 2-hour window has elapsed.
#
# Behaviour:
#   1. Force-refreshes the dashboard's source_control snapshot for the
#      row (binding-walk + REST cache write — same as clicking Refresh).
#   2. Arms ``nag_when_terminal`` with a 2-hour cap. The dashboard polls
#      on a smart cadence (30s / 60s / 5min tiers) and fires one
#      CrossTalk per PR when its checks transition to terminal — GREEN
#      with the count of passing checks, or RED with the failing names.
#
# Usage:
#   declare-pr-amended.sh
#   declare-pr-amended.sh <SESSION> <REPO>
#
# Session, dashboard and token come from the session's environment
# (AUTONOMY_SESSION, GRAPH_API, CROSSTALK_TOKEN); the repo is the
# worktree's, from origin's URL as the gh shim reads it.
set -euo pipefail

usage() {
  sed -n '2,22p' "$0" >&2
  exit 64
}

if [ $# -ge 1 ]; then
  case "$1" in
    -h|--help) usage ;;
  esac
fi

repo_from_origin() {
  local url name
  url="$(git config --get remote.origin.url 2>/dev/null || true)"
  url="${url%/}"
  name="${url##*/}"
  name="${name##*:}"
  printf '%s' "${name%.git}"
}

SESSION="${1:-${AUTONOMY_SESSION:-${SESSION_NAME:-}}}"
REPO="${2:-${REPO_NAME:-$(repo_from_origin)}}"
DASHBOARD="${AUTONOMY_DASHBOARD:-${GRAPH_API:-${DASHBOARD_URL:-}}}"
: "${SESSION:?AUTONOMY_SESSION (or first arg) is required}"
: "${REPO:?not in a git repository with an origin; pass <SESSION> <REPO>}"
: "${DASHBOARD:?GRAPH_API must be set (run it in a session)}"

exec curl -sk --fail-with-body -X POST \
  -H "Authorization: Bearer ${CROSSTALK_TOKEN:-}" \
  "${DASHBOARD%/}/api/worktrees/${SESSION}/${REPO}/refresh?nag_when_terminal=1"
