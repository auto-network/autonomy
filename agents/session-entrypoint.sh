#!/bin/bash
# The ONE session entrypoint, baked into every session image (base, platform,
# dind, and their descendants). Nothing here is image-family-specific: it
# runs /startup.sh in the background when the launcher mounted one (recording its exit in
# /workspace/output/.setup-exit — the marker the dashboard's setup wait
# reads), and execs the harness command. Whether a workspace's startup
# script runs must never depend on which image family it uses.
#
# Order of operations:
#   1. Remove the pid files a stopped nested dockerd left behind.
#   2. Kick off /startup.sh in the background as a single compound so
#      its exit status lands in /workspace/output/.setup-exit.
#   3. exec the caller's command.
set -e

# auto-a1jco: emit a single-line setup-phase marker the host watcher reads
# (mounted to data/agent-runs/<name>-<ts>/.setup_phase). Atomic via
# tmp-then-mv; best-effort so a marker write never aborts the entrypoint.
_setup_phase() {
    if [ -d /workspace/output ]; then
        printf '%s\n' "$1" > /workspace/output/.setup_phase.tmp 2>/dev/null \
            && mv -f /workspace/output/.setup_phase.tmp /workspace/output/.setup_phase 2>/dev/null \
            || true
    fi
}

# The entrypoint is now running (past container_starting): startup.sh
# kickoff, then exec the harness.
_setup_phase entrypoint_running

# Claude Code shows its folder-trust prompt for a git repository unless that
# exact path is trusted: a trusted parent folder does not cover a repository
# (checked 2026-10-04 with Claude Code v2.1.284). The prompt cost every
# workspace launch 2 s, and a launch hangs when the dashboard's one confirm
# keystroke is lost. Trust the session's working directory before the
# harness starts, and before /startup.sh runs: a setup that writes
# ~/.claude.json (claude mcp add, claude config ...) must not race this
# read-modify-move. Best-effort: a failed edit leaves the file as it was.
if [ -f "$HOME/.claude.json" ] && command -v jq >/dev/null 2>&1; then
    jq --arg p "$PWD" '.projects[$p].hasTrustDialogAccepted = true' \
        "$HOME/.claude.json" > "$HOME/.claude.json.tmp" 2>/dev/null \
        && mv -f "$HOME/.claude.json.tmp" "$HOME/.claude.json" \
        || rm -f "$HOME/.claude.json.tmp"
fi

# A container that restarts keeps /var/run. Its pids start again at 1, so the
# number in dockerd's old pid file soon names some other process, and dockerd
# refuses to start ("process with PID N is still running"). Nothing of this
# container ran before this line, so the files are always stale here.
if command -v dockerd >/dev/null 2>&1; then
    sudo -n rm -f /var/run/docker.pid /var/run/docker/containerd/containerd.pid || true
fi

if [ -f /startup.sh ]; then
    {
        # Dependency install / image pulls begin now.
        _setup_phase setup_running
        # errexit is inherited by this backgrounded subshell: without set +e
        # a failing /startup.sh kills the compound BEFORE the exit code is
        # recorded, so .setup-exit never appears and the host can only see
        # "setup still running" — setup failure becomes unreportable.
        set +e
        /startup.sh > /workspace/output/.setup.log 2>&1
        _setup_rc=$?
        echo "$_setup_rc" > /workspace/output/.setup-exit
        # Terminal marker: without it .setup_phase reads setup_running
        # forever after a successful boot, and any late marker read looks
        # like an in-progress setup.
        if [ "$_setup_rc" = "0" ]; then
            _setup_phase setup_complete
        else
            _setup_phase setup_failed
        fi
    } &
fi
exec "$@"
