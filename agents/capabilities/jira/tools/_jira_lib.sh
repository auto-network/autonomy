# Shared plumbing for the jira-* tools. Sourced, not executed.
#
# These tools hold NO Jira credential. Reads call the dashboard's broker
# routes (the Jira call runs host-side); writes stage an approval request
# (kind=jira_write) and block until the operator decides — on approval the
# dashboard executes the write host-side and the outcome comes back through
# the approval result.

DASH="${AUTONOMY_DASHBOARD:-${GRAPH_API:-https://localhost:8080}}"
SESSION="${AUTONOMY_SESSION:-}"
# Org whose install Setting configures the broker. Reads derive the
# AUTHORITATIVE org from the caller's bearer server-side (jira_routes._org).
# A write sends it as ``org_slug`` only when set: an org session's bearer is
# its org (a different one is refused), and a local session (a host terminal)
# must name the org to write in.
ORG="${AUTONOMY_ORG:-}"

# Every broker/approvals call carries the session bearer: /api/jira/* and
# /api/approvals are default-deny like every other /api route (an unauthenticated
# call gets a bare 401). Wrap curl once so no call site can forget the header;
# the token is passed, never logged. ``:-`` keeps it safe under `set -u`.
jira_curl() { curl -H "Authorization: Bearer ${CROSSTALK_TOKEN:-}" "$@"; }

jira_fail() { echo "$1" >&2; exit 1; }

# jira_read_body: -f FILE, a positional file, or stdin -> prints the body.
jira_read_body() {
  if [ "${1:-}" = "-f" ]; then
    [ -n "${2:-}" ] && [ -f "$2" ] || jira_fail "usage: -f FILE (file not found: ${2:-})"
    cat "$2"
  elif [ -n "${1:-}" ] && [ -f "$1" ]; then
    cat "$1"
  else
    cat
  fi
}

# jira_approval_wait REQUEST_JSON_FILE — open the Central approval, block on
# the held GET until the operator decides and the write has run, print the
# execution outcome JSON.
# Exit 1 with a clear message on decline or execution failure.
jira_approval_wait() {
  local req_file="$1" answer id state
  # The first line is the request's id, the second why it was refused.
  answer="$(jira_curl -sk -X POST "$DASH/api/approvals" -H 'Content-Type: application/json' \
          --data-binary @"$req_file" \
          | python3 -c 'import sys,json
b=json.load(sys.stdin)
print(b.get("id") or "")
print(" ".join(str(b.get("detail") or b.get("error") or "").split()))' 2>/dev/null)"
  id="${answer%%$'\n'*}"
  [ -n "$id" ] || [ -z "$answer" ] || jira_fail "jira: the dashboard refused the request: ${answer#*$'\n'}"
  [ -n "$id" ] || jira_fail "jira: dashboard did not accept the request (is it running at $DASH?)"
  echo "Waiting for operator approval (request $id)…" >&2
  while :; do
    state="$(jira_curl -sk --max-time 70 "$DASH/api/approvals/$id?wait=55" \
              | python3 -c 'import sys,json
r=json.load(sys.stdin).get("result")
if r is None: print("PENDING")
elif not r.get("approved"): print("DECLINED")
else:
    ex=r.get("execution") or {}
    print("DONE" if ex.get("ok") else "FAILED\t"+str(ex.get("error","no execution outcome")))' 2>/dev/null)"
    case "$state" in
      DONE)     break ;;
      DECLINED) jira_fail "Operator declined the Jira write. Confirm intent with the user before retrying." ;;
      FAILED*)  jira_fail "jira: approved but execution failed: ${state#FAILED	}" ;;
      PENDING)  ;;          # held call elapsed undecided — hold a fresh one
      *)        sleep 2 ;;  # network/parse hiccup — brief backoff
    esac
  done
  jira_curl -sk "$DASH/api/approvals/$id?wait=0" \
    | python3 -c 'import sys,json; print(json.dumps(json.load(sys.stdin)["result"]["execution"], indent=2))'
}
