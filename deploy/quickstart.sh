#!/usr/bin/env bash
# One command from a bare box to a running Autonomy node, built from source.
#
#   bash quickstart.sh --source <git URL> --first-org myorg                  # found a new identity's org
#   bash quickstart.sh --source <git URL> --fleet-invite "$FLEET_INVITATION" # join the operator's personal fleet
#   bash quickstart.sh --source <git URL> --bare                             # boot with no role; claim an
#                                                                            # invitation later in the browser
#
# Options:
#   --source URL|PATH        git source to build from (required). It is cloned to a temporary
#                            directory, which is removed when this script exits.
#   --data-root PATH         keep data at a host path (deploy/docker-compose.host-data.yml)
#   --port N                 dashboard port (default 8080)
#   --open-to-network        publish the dashboard on every interface, so devices in the same
#                            network reach it; without it a new node is reachable from this
#                            computer only (recorded in .env as DASHBOARD_BIND)
#   --only-this-computer     closes it to them again
#   --restore FILE           on a computer without Autonomy: bring back the one in this copy
#                            (DEPLOY.md, "Portable snapshot and restore")
#   --http-port N            plain-HTTP first-screen port on localhost (default: the first
#                            free of 80, 8088, 8089; recorded in .env as DASHBOARD_HTTP_PORT)
#   --direct-advertise URL   ws://<reachable-ip>:9410 — bind the fleet direct listener in the
#                            connector, map the port, and advertise it (fleet machines)
#   --claude-token-file F    long-lived Claude setup token; installed to ~/.claude/.setup-token
#                            (fleet machines receive their configuration by sync and need none)
#   --host-home PATH         the folder in which sign-ins to Claude, Codex or Grok are looked for
#                            (default: your home; an empty folder keeps yours out)
#   --install-docker         install Docker Engine + Compose from docker.com (apt; needs sudo)
#   --yes                    do not pause for confirmation before the mutating steps
#
# On a computer that has Autonomy already, it keeps the version there is: updates come from
# the menu. On a new one it builds the node and service-gateway images from the source,
# seeds the autonomy-code volume from the node image, writes the node's settings (.env, and
# with --direct-advertise docker-compose.override.yml) into that volume, and starts the
# node with the volume's deploy/recreate.sh: the volume is the node's only Compose project
# directory, and no checkout or compose file is left behind as one. Identity ceremonies stay
# in the operator's browser; this script never handles a passphrase, recovery code, or root
# key.
set -euo pipefail

ARGS=("$@")
ROLE_KIND="" ROLE_VALUE="" SOURCE="" DATA_ROOT="" PORT="" HTTP_PORT="" DIRECT="" TOKEN_FILE=""
INSTALL_DOCKER=0 YES=0 OPEN="" INVITED="" RESTORE="" HOST_HOME=""
while [[ $# -gt 0 ]]; do
    case "$1" in
        --first-org) ROLE_KIND=first-org; ROLE_VALUE="$2"; shift 2 ;;
        --fleet-invite) ROLE_KIND=fleet; ROLE_VALUE="$2"; shift 2 ;;
        # Nothing in the node takes it from here; older guides name it. Said twice, not refused.
        --org-invite) ROLE_KIND=bare; ROLE_VALUE=""; INVITED=1; shift 2 ;;
        --bare) ROLE_KIND=bare; ROLE_VALUE=""; shift ;;
        --source) SOURCE="$2"; shift 2 ;;
        --data-root) DATA_ROOT="$2"; shift 2 ;;
        --port) PORT="$2"; shift 2 ;;
        --http-port) HTTP_PORT="$2"; shift 2 ;;
        --direct-advertise) DIRECT="$2"; shift 2 ;;
        --claude-token-file) TOKEN_FILE="$2"; shift 2 ;;
        --host-home) HOST_HOME="$2"; shift 2 ;;
        --install-docker) INSTALL_DOCKER=1; shift ;;
        --yes) YES=1; shift ;;
        --open-to-network) OPEN=1; shift ;;
        --only-this-computer) OPEN=0; shift ;;
        --restore) RESTORE="$2"; shift 2 ;;
        -h|--help) sed -n '2,38p' "$0"; exit 0 ;;
        *) echo "unknown argument: $1" >&2; exit 2 ;;
    esac
done
[[ -z "$RESTORE" ]] || { [[ -z "$ROLE_KIND" || "$ROLE_KIND" == bare ]] || { echo "--restore brings back who the copy belongs to; it goes with no other role" >&2; exit 2; }; ROLE_KIND=bare; }
[[ -n "$ROLE_KIND" ]] || { echo "one of --first-org / --fleet-invite / --bare is required" >&2; exit 2; }
[[ -n "$SOURCE" ]] || { echo "--source <git URL or path> is required: the source to build from" >&2; exit 2; }

if [[ -n "$HOST_HOME" ]]; then
    HOST_HOME="$(cd "$HOST_HOME" 2>/dev/null && pwd)" || { echo "--host-home names no folder that can be opened" >&2; exit 2; }
fi
trap 'echo; echo "Stopped. Run the same line again to go on."; exit 130' INT
confirm() {
    [[ $YES -eq 1 ]] && return 0
    # Without a terminal the question isn't printed and nobody answers it.
    read -r -p "$1 [y/N] " answer || [[ -n "$answer" ]] || UNANSWERED="$1"
    [[ "$answer" == y || "$answer" == Y ]]
}
declined() {  # a "no", or Enter, at a question ; what was done before it is said
    echo "${AUTONOMY_DOCKER_INSTALLED:+Docker is installed now. }Nothing ${AUTONOMY_DOCKER_INSTALLED:+else }was changed."
    [[ -z "${UNANSWERED:-}" ]] || echo "Nobody answered \"$UNANSWERED\" To go on without questions, add --yes."
    exit 1
}

# The docker group reaches a shell only when it starts. This starts the installer
# again inside the group, with the same arguments and settings, so the person need
# not open a new window: right after installing Docker, and later in a window from
# before. sudo to oneself reads the groups anew (Ubuntu 26.04 has no sg). Settings
# and arguments go through a private file: sudo writes its own arguments to the
# log, and an invitation can be among them. Returns only when that is not
# possible, or when the group is not what is missing (Docker is not running).
rejoin_in_docker_group() {  # rejoin_in_docker_group <original arguments>...
    local me settings
    me="$(id -un)"
    [[ -z "${AUTONOMY_IN_DOCKER_GROUP:-}" && -f "$0" ]] || return 0
    command -v sudo >/dev/null 2>&1 || return 0
    [[ " $(id -nG) " != *" docker "* && " $(id -nG "$me" 2>/dev/null) " == *" docker "* ]] || return 0
    echo "Going on as a member of the docker group (your password may be asked for)."
    sudo -u "$me" docker ps >/dev/null 2>&1 || return 0
    export AUTONOMY_IN_DOCKER_GROUP=1
    settings="$(mktemp)"
    { export -p; printf 'set --'; printf ' %q' "$0" "$@"; echo; } >"$settings"
    exec sudo -u "$me" bash -c 'settings_file="$1"; . "$settings_file"; rm -f "$settings_file"; exec bash "$@"' installer "$settings"
}

# ── 0. Docker ────────────────────────────────────────────────────────────────
if ! command -v docker >/dev/null 2>&1 || ! docker compose version >/dev/null 2>&1; then
    if [[ $INSTALL_DOCKER -eq 1 ]]; then
        confirm "Install Docker Engine + Compose from docker.com (sudo apt)?" || declined
        sudo apt-get update -y
        sudo apt-get install -y ca-certificates curl gnupg
        sudo install -m 0755 -d /etc/apt/keyrings
        curl -fsSL https://download.docker.com/linux/ubuntu/gpg | sudo gpg --dearmor -o /etc/apt/keyrings/docker.gpg
        sudo chmod a+r /etc/apt/keyrings/docker.gpg
        # shellcheck disable=SC1091
        echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.gpg] https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo "$VERSION_CODENAME") stable" \
            | sudo tee /etc/apt/sources.list.d/docker.list >/dev/null
        sudo apt-get update -y
        sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
        export AUTONOMY_DOCKER_INSTALLED=1    # also after the restart in the docker group
        sudo usermod -aG docker "$USER" || true
        if ! docker ps >/dev/null 2>&1; then
            rejoin_in_docker_group ${ARGS[@]+"${ARGS[@]}"}
            echo "Docker is installed. Open a new shell (docker group membership) and re-run this same command." >&2
            exit 3
        fi
    else
        echo "Docker Engine + Compose plugin are required (re-run with --install-docker on Ubuntu)." >&2
        exit 1
    fi
fi
# The node's Compose files mount two directories of the autonomy-code volume by
# subpath (volume: subpath:, auto-8pohz), which needs Docker Engine API 1.45
# (Engine 26) or later. Name the floor here rather than let `compose up` fail
# with an interpolation error on an older daemon.
DOCKER_API_FLOOR=1.45
docker_api_version() { docker version --format '{{.Server.APIVersion}}' 2>/dev/null; }
require_docker_api() {  # require_docker_api <min-api> ; e.g. 1.45
    local have
    have="$(docker_api_version)"
    if [[ -z "$have" ]]; then
        echo "could not read the Docker Engine API version (is the daemon running and reachable?)" >&2
        return 1
    fi
    if [[ "$(printf '%s\n%s\n' "$1" "$have" | sort -V | head -1)" != "$1" ]]; then
        echo "Docker Engine API $have is too old: this node needs API $1 or later (Docker Engine 26+) for volume subpath mounts." >&2
        return 1
    fi
}
docker ps >/dev/null 2>&1 || rejoin_in_docker_group ${ARGS[@]+"${ARGS[@]}"}
require_docker_api "$DOCKER_API_FLOOR" || exit 1
# The images fetch bd, dolt, desync and others for these two (their Dockerfiles).
platform="$(docker version --format '{{.Server.Os}}/{{.Server.Arch}}')"
case "$platform" in
    linux/amd64|linux/arm64) ;;
    *) echo "Autonomy does not run on this computer yet: it is for 64-bit Intel, AMD and ARM processors, and Docker here is $platform. Autonomy was not installed." >&2
       exit 11 ;;
esac
# From API 1.48 (Engine 28) a port published on 127.0.0.1 cannot be reached from
# the network the computer is on. Only then is the first screen on localhost open
# without the code; the dashboard takes our word for it (AUTONOMY_LOCAL_DOOR).
LOCAL_DOOR_API=1.48
local_door() {  # echoes "checked" when this Docker keeps a localhost port local, else nothing
    local have
    have="$(docker_api_version)" || true
    [[ -n "$have" && "$(printf '%s\n%s\n' "$LOCAL_DOOR_API" "$have" | sort -V | head -1)" == "$LOCAL_DOOR_API" ]] \
        && echo checked || true
}
unused_code() {  # unused_code <dashboard container>: said when a person's install code found somebody here
    docker exec -u autonomy "$1" python3 -m tools.network.unused_code 2>/dev/null
}
# How to open it the first time. Nothing about a code on a machine that is set up.
still_preparing() {  # what the agents run in is built after this script has ended
    local name
    for name in autonomy-session autonomy-session-platform autonomy-host-terminal autonomy-session-dind; do
        docker image inspect "$name" >/dev/null 2>&1 && continue
        echo
        echo "This computer now prepares what your agents run in. That takes about ten minutes,"
        echo "longer on a slow connection. You can set Autonomy up meanwhile. It is ready when"
        echo "this lists four names:"
        echo "    docker images --format '{{.Repository}}' | grep -E '^autonomy-(session|host-terminal)'"
        return
    done
}
first_visit() {  # first_visit <dashboard container>
    local answer code="" page=/ local_port host
    # The dashboard says itself whether localhost needs the code.
    if answer="$(docker exec -u autonomy "$1" python3 -m tools.dashboard.first_setup --installer 2>/dev/null)" && [[ -n "$answer" ]]; then
        code="${answer%% *}"; page="/first-setup#code=$code"
        # An image from before --installer answers with the code alone.
        [[ "$answer" == *" "* ]] || answer="$code /first-setup#code=$code"
        echo "  on this computer:    http://localhost:${HTTP_PORT}${answer#* }"
    else
        echo "  on this computer:    http://localhost:${HTTP_PORT}/"
    fi
    if is_wsl; then
        # No ssh server in here, and Windows passes a port on to nobody else.
        echo "  Only this computer reaches it. For your phone or another computer, choose in the"
        echo "  set-up how to reach it from elsewhere."
    elif [[ -n "${BIND:-}" || -n "${PORT_ADDRESS:-}" ]]; then
        # Published on this computer only: another device comes in through ssh.
        # Port 80 needs root on the other side, so it uses 8088 there.
        local_port="$HTTP_PORT"; [[ "$local_port" -ge 1024 ]] || local_port=8088
        host="$(set -- ${SSH_CONNECTION:-}; echo "${3:-<this-host>}")"
        echo "  from another device: run this there, then open http://localhost:${local_port}${page}"
        echo "    ssh -L ${local_port}:localhost:${HTTP_PORT} ${SUDO_USER:-$(id -un)}@${host}"
        if [[ -n "${PORT_ADDRESS:-}" ]]; then
            echo "  DASHBOARD_PORT in this node's .env names the address ${PORT_ADDRESS}, and that decides"
            echo "  who reaches it; --open-to-network does not change it. To open it to your network,"
            echo "  leave only the port number there and run this installer again."
        else
            echo "  Only this computer reaches the dashboard's port. To open it to your network,"
            echo "  run this installer again with --open-to-network."
        fi
    elif [[ -n "$code" ]]; then
        echo "  from another device: https://<this-host>:${PORT}/first-setup#code=${code}"
        echo "                       (self-signed certificate, accept once)"
    else
        echo "  from another device: https://<this-host>:${PORT}/ (self-signed certificate, accept once)"
    fi
    if [[ -n "$code" ]]; then
        echo
        echo "  Your setup code: ${code}"
        echo "  It works once, for 30 minutes. This shows a new one:"
        echo "    docker exec -u autonomy $1 python3 -m tools.dashboard.first_setup"
    fi
}

# ── 1. Source (for the build only) ───────────────────────────────────────────
# WORK holds the clone and the scratch copy of the node's settings; both are
# removed when this script exits, so no checkout is left behind.
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
echo "==> cloning $SOURCE for the build"
git clone -q "$SOURCE" "$WORK/src"
SRC="$WORK/src"
echo "==> source: $SOURCE @ $(git -C "$SRC" rev-parse --short HEAD)"

# The plain-HTTP first-screen port: the first free of the candidates, chosen once
# and recorded in .env (docker-compose.yml publishes it on 127.0.0.1). A connect
# probe on localhost is deterministic and needs no tool beyond bash.
# WSL detection that survives sudo: env_reset drops WSL_DISTRO_NAME and secure_path
# drops /mnt/c from PATH, so the kernel release and the absolute powershell path are
# consulted too. wsl_powershell prints the powershell.exe path; rc 1 means the
# Windows-side checks are skipped (the final check says so when this IS WSL).
is_wsl() { [[ -n "${WSL_DISTRO_NAME:-}" ]] || grep -qi microsoft "${WSL_OSRELEASE_FILE:-/proc/sys/kernel/osrelease}" 2>/dev/null; }
wsl_powershell() {
    is_wsl || return 1
    local candidate
    for candidate in "$(command -v powershell.exe 2>/dev/null || true)" \
                     /mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe; do
        [[ -n "$candidate" && -x "$candidate" ]] && { echo "$candidate"; return 0; }
    done
    return 1
}
# Every question to Windows goes through here and has a limit: with a busy disk a
# PowerShell was seen to hang for minutes, and the installation with it. Half a
# minute each, at most seven questions in one installation.
run_windows() {  # run_windows <powershell path> <command>
    local limit=""
    ! command -v timeout >/dev/null 2>&1 || limit="timeout --foreground ${WINDOWS_LIMIT:-30}"  # in front: Ctrl-C reaches it
    $limit "$1" -NoProfile -NonInteractive -Command "$2" 2>/dev/null </dev/null
}
ask_windows() { run_windows "$@" | tr -d '\r'; }  # echoes the answer, empty when there is none
port_is_free() {
    # Somebody who holds the port and doesn't take the call counts too, after three
    # seconds (macOS has no `timeout`).
    local call n=0
    (exec 3<>"/dev/tcp/127.0.0.1/$1") >/dev/null 2>&1 &
    call=$!
    while kill -0 "$call" 2>/dev/null; do
        [[ $n -lt 30 ]] || { kill "$call" 2>/dev/null; wait "$call" 2>/dev/null; return 1; }
        n=$((n + 1)); sleep 0.1
    done
    ! wait "$call" 2>/dev/null || return 1
    # Under WSL the distro's localhost is relayed from Windows, and a port Windows
    # itself holds (HTTP.sys on 80) is busy there while nothing answers in here.
    local ps win
    if ps="$(wsl_powershell)"; then
        win="$(ask_windows "$ps" \
            "if (Get-NetTCPConnection -State Listen -LocalPort $1 -ErrorAction SilentlyContinue) { 'busy' } else { 'free' }")" || win=""
        [[ "$win" == busy ]] && return 1
    fi
    return 0
}
# The dashboard's port, looked at before anything is built or fetched. A port our own
# running node holds is not a taken one. An address in front of the port that is not
# this computer's own can't be asked about here, so it passes.
recorded_port() {  # what an earlier run wrote down, read from the node's container, also a stopped one
    docker cp autonomy-dashboard-1:/app/.env - 2>/dev/null | tar -xOf - 2>/dev/null \
        | sed -n 's/^DASHBOARD_PORT=//p' | tail -1 || true
}
check_port() {  # check_port <asked for, or empty> <written down, or empty>
    local want="${1:-${2:-8080}}" ours p next
    case "$want" in *:*) case "${want%:*}" in 127.0.0.1|0.0.0.0) ;; *) return 0 ;; esac ;; esac
    p="${want##*:}"
    ours="$(docker port autonomy-dashboard-1 8080/tcp 2>/dev/null | sed -n 's/.*://p' | head -1)" || true
    if [[ "$p" == "$ours" ]] || port_is_free "$p"; then return 0; fi
    for next in 8080 8081 8082 8083 8084 8085 8086 8087 "and a free number"; do
        [[ "$next" == "$p" ]] || { [[ "$next" == 8* ]] && ! port_is_free "$next"; } || break
    done
    echo "Port $p is in use on this computer. Nothing was changed. Run the same command again with --port $next." >&2
    return 1
}
windows_first_screen_check() {  # windows_first_screen_check <http-port> <https-port>
    local ps code
    is_wsl || return 0
    if ! ps="$(wsl_powershell)"; then
        echo "NOTE: this is WSL but powershell.exe was not found (sudo drops /mnt/c from PATH), so the Windows-side" >&2
        echo "      port checks were skipped. Confirm http://localhost:$1/ opens from a Windows browser." >&2
        return 0
    fi
    # Windows' own curl, and more than once: the first web request of a new
    # PowerShell itself was seen to take 30 seconds. Where nothing answers, every
    # try takes its whole time, 25 seconds in all, and that must be told apart
    # from a Windows that doesn't answer.
    code="$(WINDOWS_LIMIT="${WINDOWS_LIMIT:-60}" ask_windows "$ps" \
        "foreach (\$i in 1..5) { \$c = curl.exe -s -o NUL -m 3 -w '%{http_code}' http://localhost:$1/api/ping; if (\$c -eq '200') { break }; Start-Sleep 2 }; \$c")" || code=""
    if [[ "$code" == 200 ]]; then
        echo "==> Windows reaches http://localhost:$1 (200)"
    elif [[ -z "$code" ]]; then
        echo "NOTE: Windows was too busy to answer, so whether it sees the page was not checked. Open" >&2
        echo "      http://localhost:$1/ in your Windows browser." >&2
    else
        echo "WARNING: Windows does not see the page yet. Open http://localhost:$1/ in your Windows browser in a" >&2
        echo "         minute. If it stays empty, open https://localhost:$2/ there and accept the certificate once." >&2
    fi
}
# Where the dashboard's port is published. A new node's is this computer only,
# until the person opens it with --open-to-network; a node from before keeps
# what it has. Written before DASHBOARD_PORT, whose absence marks a new node.
record_bind() {  # record_bind <1 opened, 0 closed, else empty>
    if [[ "$1" == 0 ]] && grep -q '^DASHBOARD_PORT=.*:' .env 2>/dev/null; then
        echo "DASHBOARD_PORT in this node's .env names an address, and that decides who reaches it; --only-this-computer changes nothing."
    elif [[ -n "$1" ]]; then
        grep -v '^DASHBOARD_BIND=' .env > .env.tmp || true
        if [[ "$1" == 1 ]]; then echo "DASHBOARD_BIND="; else echo "DASHBOARD_BIND=127.0.0.1"; fi >> .env.tmp
        mv .env.tmp .env
    elif ! grep -q '^DASHBOARD_PORT=\|^DASHBOARD_BIND=' .env 2>/dev/null; then
        echo "DASHBOARD_BIND=127.0.0.1" >> .env
    fi
}
# The address an older node has in front of its port, written there by hand
# (DASHBOARD_PORT=127.0.0.1:8080). Compose then publishes there.
port_address() {  # port_address ; echoes the address or nothing
    sed -n 's/^DASHBOARD_PORT=\(.*\):[0-9]*$/\1/p' .env | tail -1
}
# Windows stops a Linux nobody has a window open on after some seconds, and the
# node with it: services do not count as use. An entry among the programs Windows
# starts at sign-in holds this one open, without a window. It is the person's own
# entry (no administrator), asked for first, and named "Autonomy" where Windows
# lists such programs.
WINDOWS_RUN_KEY='HKCU:\Software\Microsoft\Windows\CurrentVersion\Run'
windows_keep_running() {
    local ps distro command have linux="this Linux"
    is_wsl || return 0
    ps="$(wsl_powershell)" || return 0
    ! grep -qs '^ID=ubuntu$' "${OS_RELEASE_FILE:-/etc/os-release}" || linux=Ubuntu
    # sudo drops WSL_DISTRO_NAME; the name is in the Windows path of / too.
    distro="${WSL_DISTRO_NAME:-$(wslpath -w / 2>/dev/null | cut -d'\' -f4)}"
    [[ "$distro" =~ ^[A-Za-z0-9._-]+$ ]] || {
        echo "NOTE: Windows stops $linux, and Autonomy with it, when its last window is closed." >&2; return 0; }
    command="conhost.exe --headless wsl.exe -d $distro --exec sleep infinity"
    have="$(ask_windows "$ps" "(Get-ItemProperty '$WINDOWS_RUN_KEY' -ErrorAction SilentlyContinue).Autonomy")" || have=""
    if [[ "$have" != "$command" ]]; then
        echo
        echo "Windows stops $linux, and Autonomy with it, soon after you close its last window."
        echo "An entry named Autonomy among the programs Windows starts when you sign in keeps it"
        echo "running in the background, also after a restart."
        confirm "Add it?" || {
            echo "Not added: Autonomy runs only while a window of $linux is open."; return 0; }
        ask_windows "$ps" \
            "if (-not (Test-Path '$WINDOWS_RUN_KEY')) { New-Item '$WINDOWS_RUN_KEY' -Force -ErrorAction Stop }; Set-ItemProperty '$WINDOWS_RUN_KEY' Autonomy '$command' -ErrorAction Stop" >/dev/null || {
            echo "WARNING: Windows did not take the entry: Autonomy runs only while a window of $linux is open." >&2; return 0; }
    fi
    # From now on too, not only after the next sign-in. A second install finds it
    # running: its sleep is a process of this Linux.
    if [[ "$have" != "$command" ]] || ! pgrep -xf 'sleep infinity' >/dev/null 2>&1; then
        run_windows "$ps" "Start-Process conhost.exe -ArgumentList '--headless wsl.exe -d $distro --exec sleep infinity'" >/dev/null || true
    fi
    echo "==> Autonomy keeps running when you close this window. To end that,"
    echo "    switch Autonomy off in Windows Settings, Apps, Startup, and restart Windows."
}
choose_http_port() {  # choose_http_port <requested-or-empty> <candidate>... ; echoes the port
    local requested="$1" p; shift
    if [[ -n "$requested" ]]; then
        grep -v '^DASHBOARD_HTTP_PORT=' .env > .env.tmp || true  # sed -i differs on macOS
        echo "DASHBOARD_HTTP_PORT=$requested" >> .env.tmp && mv .env.tmp .env
        echo "$requested"; return 0
    fi
    if grep -q '^DASHBOARD_HTTP_PORT=' .env; then
        sed -n 's/^DASHBOARD_HTTP_PORT=//p' .env | tail -1; return 0
    fi
    for p in "$@"; do
        if port_is_free "$p"; then echo "DASHBOARD_HTTP_PORT=$p" >> .env; echo "$p"; return 0; fi
    done
    return 1
}

# ── 2. Build ─────────────────────────────────────────────────────────────────
check_port "$PORT" "$(recorded_port)" || exit 1
# --restore: a computer without Autonomy becomes the one the copy was made of. Asked and
# looked at before anything is fetched or built; the empty data volume is filled before
# anything starts. The person's own word is needed each time, --yes doesn't give it.
RESTORE_RUN="$$-$RANDOM-$RANDOM"   # on the volume this run makes: it removes no other
restore_ask() {  # restore_ask <file> ; sets RESTORE to its whole path
    local volumes volume answer
    [[ -f "$1" ]] || { echo "There is no file $1 to restore from. Nothing was changed." >&2; exit 2; }
    [[ -r "$1" ]] || { echo "You may not read $1. Nothing was changed. To make it yours: sudo chown \"\$(id -un)\" \"$1\"" >&2; exit 2; }
    [[ "$1" != *'"'* ]] || { echo "Please give the file a name without quotation marks. Nothing was changed." >&2; exit 2; }
    RESTORE="$(cd "$(dirname "$1")" && pwd)/$(basename "$1")"
    volumes="$(docker volume ls -q)"
    # A restore's own volumes without a code volume may be one that broke off: looked at below.
    for volume in autonomy-code autonomy-data autonomy-orgs; do
        grep -qx "$volume" <<<"$volumes" || continue
        [[ "$volume" != autonomy-code && -n "$(docker volume inspect -f '{{index .Labels "autonomy.restore"}}' "$volume")" ]] \
            || { restore_refused; exit 2; }
    done
    echo "This brings back the Autonomy in $RESTORE."
    echo "Only go on if the old computer won't be used any more."
    read -r -p 'Type "restore" to go on: ' answer || answer=""
    [[ "$answer" == restore ]] || declined
}
restore_refused() {
    echo "There is an Autonomy on this computer already, and --restore never overwrites one. Nothing was changed." >&2
    echo "Remove it first (README, \"Removing it\"), or run this without --restore to go on with it." >&2
}
restore_unfinished() {  # restore_unfinished <node image> [<data root>] ; stops where a restore broke off
    local volume mounts=() names="" first="" left=""
    for volume in autonomy-data autonomy-orgs; do   # either may be left alone
        docker volume inspect "$volume" >/dev/null 2>&1 || continue
        [[ -n "$names" ]] || first="$(docker volume inspect -f '{{index .Labels "autonomy.restore"}}' "$volume")"
        mounts+=(-v "$volume:/v/$volume:nocopy"); names="$names $volume"
    done
    # The mark, in either; or a restore's volume with nothing in it yet, not even the mark.
    # The label alone says nothing: a restore that ended well leaves it too.
    if [[ -n "$names" ]] && docker run --rm --network none --user 0:0 ${mounts[@]+"${mounts[@]}"} --entrypoint sh "$1" -c '
            ls /v/*/.restore-unfinished || { [ -n "$1" ] && [ -z "$(ls -A "/v/$2")" ]; }' sh "$first" ${names} >/dev/null 2>&1; then left=1; fi
    [[ -z "${2:-}" || ! ( -e "$2/data/.restore-unfinished" || -e "$2/orgs/.restore-unfinished" ) ]] || left=1
    [[ -n "$left" ]] || return 0
    echo "A restore on this computer broke off, and what it left is not whole. Nothing was changed." >&2
    if [[ -n "$names" ]]; then
        echo "Take it away with this line:" >&2
        echo "    docker volume rm$names" >&2
    fi
    [[ -z "${2:-}" ]] || echo "Empty the folders $2/data and $2/orgs." >&2
    echo "Then run this again with --restore and the copy." >&2
    exit 2
}
restore_undo() {  # restore_undo <node image> ; takes away what this run made, and only that
    local n volume left
    trap '' INT TERM HUP    # a second Ctrl-C doesn't stop the tidying
    for n in 1 2 3 4 5 6 7 8 9 10; do   # a container that is just going still holds the volumes
        docker rm -f "autonomy-restore-$RESTORE_RUN" >/dev/null 2>&1 || true
        left=""
        for volume in autonomy-orgs autonomy-data; do
            [[ "$(docker volume inspect -f '{{index .Labels "autonomy.restore"}}' "$volume" 2>/dev/null)" == "$RESTORE_RUN" ]] || continue
            # The files too: a volume in a folder of the person's (--data-root) leaves them there.
            # This run's own mark is only ever written into an empty volume.
            docker run --rm --network none --user 0:0 -v "$volume:/v:nocopy" --entrypoint sh "$1" -c '
                [ "$(cat /v/.restore-unfinished 2>/dev/null)" != "$1" ] || find /v -mindepth 1 -delete' sh "$RESTORE_RUN" >/dev/null 2>&1 || true
            docker volume rm "$volume" >/dev/null 2>&1 || left="$left $volume"
        done
        [[ -n "$left" ]] || return 0
        sleep 1
    done
    echo "What this restore made could not all be taken away: still there is$left." >&2
}
restore_fill() {  # restore_fill <node image> [<data root>]
    local image="$1" root="${2:-}" volume backing
    for volume in autonomy-orgs autonomy-data; do
        if docker volume inspect "$volume" >/dev/null 2>&1; then restore_refused; exit 2; fi
    done
    trap 'restore_undo "$image"; echo; echo "Broken off. Nothing was installed." >&2; exit 130' INT TERM HUP
    for volume in autonomy-orgs autonomy-data; do
        backing=()
        if [[ -n "$root" ]]; then
            mkdir -p "$root/${volume#autonomy-}"
            backing=(--driver local --opt type=none --opt o=bind --opt "device=$root/${volume#autonomy-}")
        fi
        docker volume create ${backing[@]+"${backing[@]}"} --label autonomy.restore="$RESTORE_RUN" \
            --label com.docker.compose.project=autonomy --label com.docker.compose.volume="$volume" "$volume" >/dev/null
    done
    # nocopy: Docker would put the image's own files in first. The mark goes last of all,
    # when nobody broke this off: while it is there, no installer starts on these volumes.
    # uploads/.gitkeep: a session's mount point.
    if ! docker run --rm --name "autonomy-restore-$RESTORE_RUN" --network none --user 0:0 -v autonomy-data:/v:nocopy \
        -v autonomy-orgs:/o:nocopy --mount "type=bind,\"source=$RESTORE\",target=/copy,readonly" --entrypoint sh "$image" -c '
            set -e
            [ -z "$(ls -A /v)$(ls -A /o)" ] || { echo "the place for the data is not empty" >&2; exit 1; }
            for to in /o /v; do echo "$1" > $to/.restore-unfinished; done
            python3 -m tools.portability restore /copy /v/.new --orgs-output /o/.new >/dev/null
            for to in /o /v; do
                [ -d $to/.new ] || continue     # a copy without files of the workspaces
                find $to/.new -mindepth 1 -maxdepth 1 -exec mv {} $to/ \;
                rmdir $to/.new
            done
            mkdir -p /v/uploads && touch /v/uploads/.gitkeep
            chown -hR 1000:1000 /v /o
            # The day and door of the old computer: not on this sign-in page. As the owner, and
            # never a reason to break off.
            setpriv --reuid=1000 --regid=1000 --clear-groups \
                python3 -m tools.dashboard.first_setup --forget-record /v >/dev/null 2>&1 \
                || echo "The sign-in page may still say when the old computer was set up." >&2
            sync' sh "$RESTORE_RUN"; then
        restore_undo "$image"
        echo "The copy could not be restored, for the reason above. Nothing was installed." >&2
        exit 1
    fi
    trap - INT TERM HUP
    docker run --rm --network none --user 0:0 -v autonomy-data:/v:nocopy -v autonomy-orgs:/o:nocopy \
        --entrypoint rm "$image" /o/.restore-unfinished /v/.restore-unfinished
}
[[ -z "$RESTORE" ]] || restore_ask "$RESTORE"
# Run again on a computer that has Autonomy, this keeps the version it has: the code volume
# is moved by the menu's update only. So the image is built from that version as well, not
# from the source's newest, which it might not fit.
kept_version() {  # the commit in the code volume; nothing on a computer without one
    local image
    docker volume inspect autonomy-code >/dev/null 2>&1 || return 0
    image="$(docker inspect -f '{{.Config.Image}}' autonomy-dashboard-1 2>/dev/null)" || image=autonomy-node:local
    docker run --rm --network none --user 1000:1000 -v autonomy-code:/app --entrypoint git "$image" \
        -C /app rev-parse HEAD 2>/dev/null || true
}
KEEPS="$(kept_version)" NEWER=""
if [[ -n "$KEEPS" && "$KEEPS" != "$(git -C "$SRC" rev-parse HEAD)" ]]; then
    NEWER=1
    if git -C "$SRC" checkout -q --detach "$KEEPS" 2>/dev/null; then
        echo "==> this computer has Autonomy already: building the version it has, ${KEEPS:0:9}"
    else
        echo "WARNING: this source doesn't have the version this computer runs, ${KEEPS:0:9}. The image is built from another one." >&2
    fi
fi
INVITED_WORDS='Set Autonomy up first. In the set-up, choose "I have an invitation" and paste the link there.'
[[ -z "$INVITED" ]] || echo "$INVITED_WORDS"
# Who has typed "restore" has said yes to this too.
echo "Autonomy is free to use, change and pass on, under the MIT licence. Parts made by others keep their own."
[[ -n "$RESTORE" ]] || confirm "Build Autonomy and start it now?" || declined
# The build reads no setting; the two values Compose requires to load the file
# are given here only so it loads.
AUTONOMY_HOST_HOME="$HOME" AUTONOMY_SUBNET=172.31.255.0/24 \
    docker compose --project-directory "$SRC" -f "$SRC/docker-compose.yml" --env-file /dev/null \
    --profile service-gateway build dashboard service-gateway
NODE_IMAGE=autonomy-node:local
restore_unfinished "$NODE_IMAGE" "$DATA_ROOT"
if [[ -n "$RESTORE" ]]; then
    echo "==> restoring"
    restore_fill "$NODE_IMAGE" "$DATA_ROOT"
fi

# ── 3. The code volume: seeded from the node image ───────────────────────────
# The volume is the node's Compose project directory. A first run creates it
# (on --data-root's directory when given, as deploy/docker-compose.host-data.yml
# declares it) and Docker seeds it from the image's /app the first time it is
# mounted. The labels are the ones Compose puts on a volume it creates itself.
CODE_VOLUME=autonomy-code
in_volume() {  # in_volume <sh script> ; runs it in the code volume (/app), as its owner
    docker run --rm -i --user 1000:1000 -v "$CODE_VOLUME:/app" \
        --entrypoint sh "$NODE_IMAGE" -c "$1"
}
if ! docker volume inspect "$CODE_VOLUME" >/dev/null 2>&1; then
    echo "==> seeding the $CODE_VOLUME volume from $NODE_IMAGE"
    BACKING=()
    if [[ -n "$DATA_ROOT" ]]; then
        mkdir -p "$DATA_ROOT/code"
        BACKING=(--driver local --opt type=none --opt o=bind --opt "device=$DATA_ROOT/code")
    fi
    docker volume create ${BACKING[@]+"${BACKING[@]}"} --label com.docker.compose.project=autonomy \
        --label com.docker.compose.volume="$CODE_VOLUME" "$CODE_VOLUME" >/dev/null
    docker run --rm -v "$CODE_VOLUME:/app" --entrypoint sh "$NODE_IMAGE" -c :
fi

# ── 4. Preflight + .env, written into the volume ─────────────────────────────
cd "$WORK"
in_volume 'cat /app/.env 2>/dev/null || true' >.env
named_subnet_works() {  # one that Docker refuses is not written down: it would be kept, also when the next run names a better one
    docker network create --subnet "$AUTONOMY_SUBNET" "autonomy-subnet-$$" >/dev/null || {
        echo "Docker doesn't take AUTONOMY_SUBNET=$AUTONOMY_SUBNET. Name another one, for instance 10.213.7.0/24." >&2; exit 6; }
    docker network rm "autonomy-subnet-$$" >/dev/null
}
if grep -q '^AUTONOMY_SUBNET=' .env; then
    :
elif [[ -n "${AUTONOMY_SUBNET:-}" ]]; then
    named_subnet_works
    echo "AUTONOMY_SUBNET=$AUTONOMY_SUBNET" >>.env    # named by whoever runs this, as the message below says
else
    echo "==> network preflight (chooses a free subnet)"
    (cd "$SRC" && python3 -m tools.network.network_preflight) || true
    (cd "$SRC" && python3 -m tools.network.network_preflight --env) >> .env || {
        echo "network preflight could not choose a safe subnet; pass AUTONOMY_SUBNET=<cidr> in the environment" >&2
        exit 6
    }
fi
if [[ -n "$HOST_HOME" ]]; then
    grep -v '^AUTONOMY_HOST_HOME=' .env >.env.tmp || true
    echo "AUTONOMY_HOST_HOME=$HOST_HOME" >>.env.tmp && mv .env.tmp .env
fi
grep -q '^AUTONOMY_HOST_HOME=' .env || echo "AUTONOMY_HOST_HOME=$HOME" >> .env
record_bind "$OPEN"
BIND="$(sed -n 's/^DASHBOARD_BIND=//p' .env | tail -1)"
# --port counts whenever it is given, also over one an earlier run wrote down. A plain
# number keeps the address in front of it: a new port never opens a closed door.
# Asked once more: an earlier run's container may be gone, and what it wrote down not.
check_port "$PORT" "$(sed -n 's/^DASHBOARD_PORT=//p' .env | tail -1)" || exit 1
PORT_ADDRESS="$(port_address)"
[[ -n "$PORT" ]] || PORT="$(sed -n 's/^DASHBOARD_PORT=//p' .env | tail -1)"
[[ "$PORT" != *:* ]] || PORT_ADDRESS="${PORT%:*}"
PORT="${PORT##*:}"; PORT="${PORT:-8080}"
grep -v '^DASHBOARD_PORT=' .env > .env.tmp || true
echo "DASHBOARD_PORT=${PORT_ADDRESS:+$PORT_ADDRESS:}$PORT" >> .env.tmp && mv .env.tmp .env
# The computer's name, offered as the dashboard address's first label.
grep -q '^AUTONOMY_HOST_NAME=' .env || {
    if [[ "$(uname -s)" == Darwin ]]; then host_name="$(scutil --get ComputerName 2>/dev/null || hostname)"
    else host_name="$(hostname 2>/dev/null || true)"; fi
    # The owner's possessive goes first ("Alex’s MacBook Air" → "MacBook
    # Air"): a person's first name must never become a public DNS label.
    host_name="$(printf '%s' "$host_name" | sed -E "s/^[^ ]+('|’)s +//" \
        | LC_ALL=C tr -c 'A-Za-z0-9 ._()-' ' ' | tr -s ' ' | cut -c1-63)"
    [[ -z "${host_name// }" ]] || echo "AUTONOMY_HOST_NAME=$host_name" >> .env
}
# Docker Desktop's VM has a private /run, which the key cache's rslave bind
# refuses; /var/lib/docker is shared there (install-published.sh, same rule).
grep -q '^AUTONOMY_KEYCACHE_HOST=' .env \
    || [[ "$(docker info --format '{{.OperatingSystem}}' 2>/dev/null)" != "Docker Desktop" ]] \
    || echo "AUTONOMY_KEYCACHE_HOST=/var/lib/docker/autonomy-keycache" >> .env
HTTP_PORT="$(choose_http_port "$HTTP_PORT" 80 8088 8089)" || {
    echo "ports 80, 8088 and 8089 are all in use on localhost; pass --http-port N" >&2; exit 1; }
LOCAL_DOOR="$(local_door)"
grep -v '^AUTONOMY_LOCAL_DOOR=' .env > .env.tmp || true
echo "AUTONOMY_LOCAL_DOOR=$LOCAL_DOOR" >> .env.tmp && mv .env.tmp .env
[[ -z "$DATA_ROOT" ]] || { grep -q '^AUTONOMY_HOST_DATA_ROOT=' .env || echo "AUTONOMY_HOST_DATA_ROOT=$DATA_ROOT" >> .env; }

# ── 5. Direct fleet listener (compose port mapping; the row is written after boot) ──
if [[ -n "$DIRECT" ]]; then
    DIRECT_HOST="${DIRECT#*://}"; DIRECT_HOST="${DIRECT_HOST%%:*}"
    DIRECT_PORT="${DIRECT##*:}"
    cat > docker-compose.override.yml <<YML
# Fleet direct tier: expose the connector-hosted listener on the reachable address.
services:
  dashboard:
    ports:
      - "${DIRECT_HOST}:${DIRECT_PORT}:${DIRECT_PORT}"
YML
    in_volume 'if [ -f /app/docker-compose.override.yml ]; then cat /app/docker-compose.override.yml; fi' >override.existing
    if [[ -s override.existing ]] && ! cmp -s override.existing docker-compose.override.yml; then
        echo "the $CODE_VOLUME volume already has a docker-compose.override.yml; add the direct listener's port to it by hand:" >&2
        sed 's/^/    /' docker-compose.override.yml >&2
        exit 1
    fi
    in_volume 'cat >/app/docker-compose.override.yml' <docker-compose.override.yml
fi
# Compose loads docker-compose.override.yml by itself only while COMPOSE_FILE
# is unset; the host-data volumes need the list, so it names the override too.
if [[ -n "$DATA_ROOT" ]] && ! grep -q '^COMPOSE_FILE=' .env; then
    files=docker-compose.yml:deploy/docker-compose.host-data.yml
    in_volume 'test -f /app/docker-compose.override.yml' && files+=:docker-compose.override.yml
    echo "COMPOSE_FILE=$files" >> .env
fi
in_volume 'cat >/app/.env.new && mv /app/.env.new /app/.env' <.env
echo "==> .env (in the $CODE_VOLUME volume):"; sed 's/^/    /' .env

# ── 6. Inference token (new identities only) ─────────────────────────────────
if [[ -n "$TOKEN_FILE" ]]; then
    install -d -m 0700 "$HOME/.claude"
    install -m 0600 "$TOKEN_FILE" "$HOME/.claude/.setup-token"
    echo "==> Claude setup token installed at ~/.claude/.setup-token"
fi

# ── 7. Up, from the volume ───────────────────────────────────────────────────
# The volume's own recreate command, in a one-shot container of the node image
# with the volume at /app: the Compose project directory is the volume.
ROLE_ENV=()  # used as ${X[@]+"${X[@]}"}: bash 3.2, the one of macOS, calls an empty list unbound
case "$ROLE_KIND" in
    first-org) ROLE_ENV=(-e "AUTONOMY_FIRST_ORG=$ROLE_VALUE") ;;
    fleet)     ROLE_ENV=(-e "AUTONOMY_FLEET_INVITE=$ROLE_VALUE") ;;
esac
echo "==> starting the node (deploy/recreate.sh in the $CODE_VOLUME volume)"
docker run --rm ${ROLE_ENV[@]+"${ROLE_ENV[@]}"} -v /var/run/docker.sock:/var/run/docker.sock -v "$CODE_VOLUME:/app" \
    --entrypoint sh "$NODE_IMAGE" /app/deploy/recreate.sh

# ── 8. Health ────────────────────────────────────────────────────────────────
echo -n "==> waiting for https://${PORT_ADDRESS:-localhost}:${PORT}/healthz "
for _ in $(seq 1 90); do
    if curl -sk --max-time 3 "https://${PORT_ADDRESS:-localhost}:${PORT}/healthz" >/dev/null 2>&1; then echo "up"; break; fi
    echo -n "."; sleep 2
done
echo -n "==> waiting for http://localhost:${HTTP_PORT}/healthz "
ANSWERS=""
for _ in $(seq 1 30); do
    if curl -s --max-time 3 "http://localhost:${HTTP_PORT}/healthz" >/dev/null 2>&1; then echo "up"; ANSWERS=1; break; fi
    echo -n "."; sleep 2
done
if [[ -z "$ANSWERS" ]]; then  # the address a person is told to open
    echo
    if [[ "$(docker inspect -f '{{.State.Status}} {{.RestartCount}}' autonomy-dashboard-1 2>/dev/null)" == "running 0" ]]; then
        echo "Autonomy was started, but its page doesn't answer yet. A slow computer can need longer."
        echo "This shows what it is doing:"
    else
        echo "Autonomy was started, but its page doesn't answer."
        echo "This shows why:"
    fi
    echo "    docker logs --tail 50 autonomy-dashboard-1"
    echo "Nothing was removed. Running this same command again is safe."
    exit 1
fi >&2
windows_first_screen_check "$HTTP_PORT" "$PORT"
windows_keep_running

# ── 9. Direct listener row (machine-local; the connector binds within 15 s of arming) ──
if [[ -n "$DIRECT" ]]; then
    CONTAINER="$(docker ps -q --filter label=com.docker.compose.project=autonomy \
        --filter label=com.docker.compose.service=dashboard)"
    docker exec -u autonomy "$CONTAINER" python3 -c "
from tools.network import fleet_direct_config as f
f.store(f.FleetDirectConfig('0.0.0.0', ${DIRECT_PORT}, ('${DIRECT}',)))
print('fleet-direct row:', f.load())"
fi

echo
echo "Autonomy is running. Open it:"
DASHBOARD="$(docker ps --format '{{.Names}}' --filter label=com.docker.compose.project=autonomy \
    --filter label=com.docker.compose.service=dashboard)"
first_visit "$DASHBOARD"
still_preparing
# This window was open before the docker group existed for this person.
if [[ -n "${AUTONOMY_IN_DOCKER_GROUP:-}" ]]; then
    echo "Docker commands work in a new terminal window, not yet in this one."
fi
if [[ "$ROLE_KIND" == fleet ]] && UNUSED="$(unused_code "$DASHBOARD")"; then
    printf '\n%s\n' "$UNUSED"; exit 0
fi
[[ -z "$NEWER" ]] || { echo "This computer keeps the version it has. Update from the menu."; exit 0; }
[[ -z "$RESTORE" ]] || { echo "Your Autonomy is back. Sign in with your password or your recovery code; a passkey of the old computer doesn't work here."; exit 0; }
case "$ROLE_KIND" in
    fleet) echo "Next: open the address above. When the page and your other computer show the same code, approve this one there." ;;
    *)     echo "Next: open the address above and follow the page." ;;
esac
[[ -z "$INVITED" ]] || echo "$INVITED_WORDS"
