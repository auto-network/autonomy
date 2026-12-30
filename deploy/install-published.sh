#!/usr/bin/env bash
# Start an Autonomy node from signed, published images. The dashboard then builds
# the session images on this machine, in the background: they contain programs
# only their makers may distribute (Claude Code, Google Chrome).
#
#   curl -fsSLO <this file>; bash install-published.sh --lock <image-lock.env URL or path>
#
# The node has one Compose project directory: the autonomy-code volume. Its own
# settings, .env and docker-compose.override.yml, are written there (as uid
# 1000, gitignored) and the node is started with the volume's
# deploy/recreate.sh, the same command that recreates it later. Nothing is left
# on the host: no checkout, no compose file.
#
# Rerun with a newer release's lock to upgrade the node in place: data,
# identity, docker-compose.override.yml and every .env value except the image
# references are kept, and the autonomy-code volume moves to the commit in the
# release's node image (refused when the volume has uncommitted changes or its
# HEAD is not an ancestor of that commit).
#
# Options:
#   --lock URL|PATH      the release's image lock (required): image@sha256 digests
#   --port N             dashboard port (default: the .env value, else 8080)
#   --open-to-network    publish the dashboard on every interface, so devices in the
#                        same network reach it; without it a new node is reachable
#                        from this computer only (.env: DASHBOARD_BIND)
#   --only-this-computer closes it to them again
#   --restore FILE       on a computer without Autonomy: bring back the one in this copy
#                        (DEPLOY.md, "Portable snapshot and restore")
#   --host-home PATH     the operator's home, where existing Claude/Codex/Grok
#                        sign-ins are found (default: the .env value, else the
#                        invoking user's home, also under sudo; never /root
#                        unless root is the user)
#   --install-docker     install Docker Engine + Compose from docker.com when absent
#                        (apt; runs as root when invoked as root, else through sudo)
#   --yes                do not pause for confirmation before mutating steps
#   --http-port N        plain-HTTP first-screen port on localhost (default: the first free
#                        of 80, 8088, 8089; recorded in .env as DASHBOARD_HTTP_PORT)
#   --allow-downgrade    move the code volume to the release commit even when its
#                        HEAD is not an ancestor of it (a downgrade, local commits)
#
# AUTONOMY_FIRST_ORG=<org> or AUTONOMY_FLEET_INVITE=<invitation> in the
# environment reaches the node's first start (founds an organization, or joins
# the operator's fleet); unset, the node starts with no role.
#
# AUTONOMY_COSIGN_BIN=/path/to/cosign uses an existing cosign instead of the
# pinned download (air-gapped hosts, tests); the embedded key is used either way.
#
# Trust: every image digest in the lock is verified with cosign against the
# project public key embedded below (a copy of deploy/cosign.pub) BEFORE it is
# pulled into use. The lock itself needs no trust: it only names digests, and
# an unsigned digest is refused. The compose file is the one in the verified
# node image's code, so this script is the only file fetched outside the
# registry.
set -euo pipefail

PROJECT_PUBLIC_KEY='-----BEGIN PUBLIC KEY-----
MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAE/hvkp7eAFQTMIW0NIn99LiAehHvC
FhD37yhGPNRtFYRUsfPaUTKgMHcy6dfwP4p7yprBRlpXj3EbONR3Ra9u+w==
-----END PUBLIC KEY-----'
COSIGN_VERSION=v3.1.3
COSIGN_SHA256_AMD64=4629c757b7618056f8ddd7e2625ae9fdd94c0372a65049520bc7d9df9efc7f71
COSIGN_SHA256_ARM64=c5d324e091826b0d7a78eb16fef316450b4eb9aaec045611c08ba06f5e73220a
COSIGN_SHA256_DARWIN_AMD64=2347488e5d5b25336644024dfeca5601b190e91197a71a917bda44744aff106c
COSIGN_SHA256_DARWIN_ARM64=5cf948c2f4dfe59687bdd0b8523709067383e03982cc543475c8a7dc70e92a76

# Portable to macOS: its /bin/bash is 3.2 (no associative arrays) and its
# userland is BSD (stat -f, sed -i needs a suffix, no getent or sha256sum
# before macOS 15). Every such call goes through one of these helpers.
OS="$(uname -s)"
file_uid() { if [[ $OS == Darwin ]]; then stat -f %u "$1"; else stat -c %u "$1"; fi; }
file_mode() { if [[ $OS == Darwin ]]; then stat -f %Lp "$1"; else stat -c %a "$1"; fi; }
user_home() {  # user_home <user>
    if [[ $OS == Darwin ]]; then
        dscl . -read "/Users/$1" NFSHomeDirectory | sed 's/^NFSHomeDirectory: //'
    else
        getent passwd "$1" | cut -d: -f6
    fi
}
sha256_check() {  # sha256_check <sha256> <file>
    if command -v sha256sum >/dev/null 2>&1; then
        echo "$1  $2" | sha256sum -c --quiet -
    else
        echo "$1  $2" | shasum -a 256 -c --quiet -
    fi
}

ARGS=("$@")
LOCK="" PORT="" HTTP_PORT="" INSTALL_DOCKER=0 YES=0 HOST_HOME="" ALLOW_DOWNGRADE=0 OPEN="" RESTORE=""
while [[ $# -gt 0 ]]; do
    case "$1" in
        --lock) LOCK="$2"; shift 2 ;;
        --port) PORT="$2"; shift 2 ;;
        --http-port) HTTP_PORT="$2"; shift 2 ;;
        --install-docker) INSTALL_DOCKER=1; shift ;;
        --yes) YES=1; shift ;;
        --open-to-network) OPEN=1; shift ;;
        --only-this-computer) OPEN=0; shift ;;
        --restore) RESTORE="$2"; shift 2 ;;
        --host-home) HOST_HOME="$2"; shift 2 ;;
        --allow-downgrade) ALLOW_DOWNGRADE=1; shift ;;
        -h|--help) sed -n '2,53p' "$0"; exit 0 ;;
        *) echo "unknown argument: $1" >&2; exit 2 ;;
    esac
done
[[ -n "$LOCK" ]] || { echo "--lock is required" >&2; exit 2; }

# The operator's home is where the Welcome page's sign-in scan looks for an
# existing Claude, Codex or Grok sign-in. Under sudo, $HOME is root's home,
# which holds none of the operator's sign-ins and which the dashboard (uid
# 1000 in its container) cannot read, so the invoking user's home is used.
operator_home() {
    if [[ -n "$HOST_HOME" ]]; then printf '%s\n' "$HOST_HOME"; return; fi
    if [[ $(id -u) -eq 0 && -n "${SUDO_USER:-}" && "$SUDO_USER" != root ]]; then
        user_home "$SUDO_USER"; return
    fi
    printf '%s\n' "$HOME"
}
check_host_home() {
    [[ -d "$HOST_HOME" ]] || { echo "operator home $HOST_HOME does not exist (use --host-home)" >&2; exit 2; }
    # The dashboard reads the home as uid 1000. Say so now when it cannot, instead
    # of the Welcome page later reporting that no sign-in exists.
    # Docker Desktop (macOS) shares the home through its file-sharing layer,
    # which presents files to the container's user whatever their host owner.
    [[ $OS == Darwin ]] && return 0
    local home_uid home_mode
    home_uid="$(file_uid "$HOST_HOME")"; home_mode="$(file_mode "$HOST_HOME")"
    if [[ "$home_uid" != 1000 && $(( 8#$home_mode & 5 )) -ne 5 ]]; then
        echo "warning: the dashboard runs as uid 1000 and cannot read $HOST_HOME (owner uid $home_uid, mode $home_mode);" >&2
        echo "         sign-ins there will not be found. Use --host-home with your own home." >&2
    fi
}
# A home named on the command line is checked before anything is fetched; one
# kept from an existing node's .env is checked once that .env is read.
[[ -z "$HOST_HOME" ]] || check_host_home

T0=$(date +%s)
step() { printf '==> [%4ss] %s\n' "$(( $(date +%s) - T0 ))" "$*"; }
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
as_root() { if [[ $(id -u) -eq 0 ]]; then "$@"; else sudo "$@"; fi; }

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

# ── 1. Docker ────────────────────────────────────────────────────────────────
if ! command -v docker >/dev/null 2>&1 || ! docker compose version >/dev/null 2>&1; then
    if [[ $OS == Darwin ]]; then
        echo "Docker is required: install Docker Desktop (https://docs.docker.com/desktop/setup/install/mac-install/)," >&2
        echo "start it once and accept its terms, then open a new terminal and re-run this same command." >&2
        exit 1
    fi
    [[ $INSTALL_DOCKER -eq 1 ]] || {
        echo "Docker Engine + Compose are required (re-run with --install-docker on Ubuntu/Debian)." >&2
        exit 1
    }
    confirm "Install Docker Engine + Compose from docker.com?" || declined
    step "installing Docker Engine"
    # shellcheck disable=SC1091
    . /etc/os-release
    as_root apt-get update -y -qq
    as_root apt-get install -y -qq ca-certificates curl gnupg >/dev/null
    as_root install -m 0755 -d /etc/apt/keyrings
    curl -fsSL "https://download.docker.com/linux/${ID}/gpg" | as_root gpg --dearmor --yes -o /etc/apt/keyrings/docker.gpg
    as_root chmod a+r /etc/apt/keyrings/docker.gpg
    echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.gpg] https://download.docker.com/linux/${ID} ${VERSION_CODENAME} stable" \
        | as_root tee /etc/apt/sources.list.d/docker.list >/dev/null
    as_root apt-get update -y -qq
    as_root apt-get install -y -qq docker-ce docker-ce-cli containerd.io docker-compose-plugin >/dev/null
    export AUTONOMY_DOCKER_INSTALLED=1    # also after the restart in the docker group
    as_root systemctl enable --now docker >/dev/null 2>&1 || as_root service docker start
    if [[ $(id -u) -ne 0 ]]; then
        as_root usermod -aG docker "$USER"
        if ! docker ps >/dev/null 2>&1; then
            rejoin_in_docker_group ${ARGS[@]+"${ARGS[@]}"}
            echo "Docker is installed. Open a new shell (docker group membership) and re-run this same command." >&2
            exit 3
        fi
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
require_docker_api "$DOCKER_API_FLOOR" || exit 8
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
docker ps >/dev/null || { echo "docker is installed but not usable by $(id -un)" >&2; exit 1; }

# ── 2. cosign, pinned by checksum ────────────────────────────────────────────
TOOLS="$(mktemp -d)"
trap 'rm -rf "$TOOLS"' EXIT
case "$(uname -m)" in
    x86_64|amd64) ARCH=amd64 ;;
    aarch64|arm64) ARCH=arm64 ;;
    *) echo "unsupported architecture $(uname -m)" >&2; exit 1 ;;
esac
case "$OS:$ARCH" in
    Linux:amd64) COSIGN_OS=linux COSIGN_SHA256=$COSIGN_SHA256_AMD64 ;;
    Linux:arm64) COSIGN_OS=linux COSIGN_SHA256=$COSIGN_SHA256_ARM64 ;;
    Darwin:amd64) COSIGN_OS=darwin COSIGN_SHA256=$COSIGN_SHA256_DARWIN_AMD64 ;;
    Darwin:arm64) COSIGN_OS=darwin COSIGN_SHA256=$COSIGN_SHA256_DARWIN_ARM64 ;;
    *) COSIGN_OS="" COSIGN_SHA256="" ;;
esac
if [[ -n "${AUTONOMY_COSIGN_BIN:-}" ]]; then
    cp "$AUTONOMY_COSIGN_BIN" "$TOOLS/cosign"
else
    [[ -n "$COSIGN_OS" ]] || {
        echo "no pinned cosign for $OS/$ARCH: set AUTONOMY_COSIGN_BIN to a cosign $COSIGN_VERSION binary" >&2; exit 1; }
    step "fetching cosign $COSIGN_VERSION"
    curl -fsSL -o "$TOOLS/cosign" \
        "https://github.com/sigstore/cosign/releases/download/${COSIGN_VERSION}/cosign-${COSIGN_OS}-${ARCH}"
    sha256_check "$COSIGN_SHA256" "$TOOLS/cosign"
fi
chmod +x "$TOOLS/cosign"
printf '%s\n' "$PROJECT_PUBLIC_KEY" >"$TOOLS/cosign.pub"

# ── 3. Lock ──────────────────────────────────────────────────────────────────
if [[ "$LOCK" == http://* || "$LOCK" == https://* ]]; then
    curl -fsSL -o "$TOOLS/image-lock.env" "$LOCK"
else
    cp "$LOCK" "$TOOLS/image-lock.env"
fi
# The lock's images, one variable per name (IMG_AUTONOMY_NODE_IMAGE, ...):
# bash 3.2 has no associative arrays. IMG_NAMES lists the names, in lock order.
IMG_NAMES=""
img() { local v="IMG_$1"; printf '%s' "${!v:-}"; }
RELEASE_TAG="" PYTHON_FLAVOUR="" PLATFORMS=""
while IFS='=' read -r name value; do
    case "$name" in
        AUTONOMY_RELEASE_TAG) RELEASE_TAG="$value" ;;
        AUTONOMY_PLATFORMS) PLATFORMS="$value" ;;
        AUTONOMY_PYTHON) PYTHON_FLAVOUR="$value" ;;  # absent: the default python:3.12 node
        AUTONOMY_*_IMAGE)
            [[ "$value" =~ ^[A-Za-z0-9._:/-]+@sha256:[0-9a-f]{64}$ ]] || {
                echo "refusing non-digest lock entry: $name=$value" >&2; exit 2; }
            printf -v "IMG_$name" '%s' "$value"
            IMG_NAMES="$IMG_NAMES $name" ;;
    esac
done <"$TOOLS/image-lock.env"
[[ -n "$(img AUTONOMY_NODE_IMAGE)" ]] || { echo "lock is missing AUTONOMY_NODE_IMAGE" >&2; exit 2; }
[[ -n "$PLATFORMS" ]] || { echo "This release file does not say which processors it is for (AUTONOMY_PLATFORMS): it is from before December 2026, and this installer cannot install it. Take the newest file in deploy/releases/. This release was not installed." >&2; exit 2; }
step "release ${RELEASE_TAG:-?}${PYTHON_FLAVOUR:+ (Python $PYTHON_FLAVOUR)}"
# Docker's processor, not this shell's: Docker Desktop runs its own. Images for
# another one do not start, or run translated and then build session images
# with programs for the wrong processor in them.
platform="$(docker version --format '{{.Server.Os}}/{{.Server.Arch}}')"
if [[ " $PLATFORMS " != *" $platform "* ]]; then
    echo "This release does not run on this computer yet: it is for ${PLATFORMS// /, }, and Docker here is $platform. Autonomy was not installed." >&2
    exit 11
fi

# ── The port, before anything is fetched ─────────────────────────────────────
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

# ── 4. Verify every signature, then pull ─────────────────────────────────────
for name in $IMG_NAMES; do
    ref="$(img "$name")"
    "$TOOLS/cosign" verify --insecure-ignore-tlog --key "$TOOLS/cosign.pub" "$ref" >/dev/null 2>"$TOOLS/verify.err" || {
        # cosign fetches the signature from the registry first: a registry
        # that refuses the anonymous pull (a package left private, a wrong
        # name) fails here too, and that is not a signature failure. Windows
        # run 6 (2026-09-27) read a private GHCR package as a bad signature.
        # Registry forms only: cosign's own "no matching signatures" or
        # "signature not found" is a signature failure and stays exit 4.
        if grep -Eqi 'UNAUTHORIZED|unauthorized|denied|MANIFEST_UNKNOWN|NAME_UNKNOWN|manifest unknown|repository name not known|no such host|could not resolve' "$TOOLS/verify.err"; then
            echo "IMAGE UNREACHABLE: $ref cannot be pulled anonymously (private package or wrong reference) — refusing to install" >&2
            sed 's/^/    /' "$TOOLS/verify.err" >&2
            echo "    A first-time GHCR package is private: make it public in the package's settings, then rerun." >&2
            exit 9
        fi
        echo "SIGNATURE CHECK FAILED for $ref — refusing to install" >&2
        sed 's/^/    /' "$TOOLS/verify.err" >&2
        exit 4
    }
    step "signature verified: $ref"
done
# Who has typed "restore" has said yes to this too.
echo "Autonomy is free to use, change and pass on, under the MIT licence. Parts made by others keep their own."
[[ -n "$RESTORE" ]] || confirm "Pull the verified images and start Autonomy?" || declined
for name in $IMG_NAMES; do
    step "pulling $(img "$name")"
    docker pull -q "$(img "$name")" >/dev/null
done

# ── 5. The node's settings, read from the code volume ────────────────────────
# The code volume is the node's Compose project directory: its .env and
# docker-compose.override.yml sit beside the code it runs. They are edited
# here, in a scratch copy, and written back once the code step has passed.
CODE_VOLUME=autonomy-code
in_volume() {  # in_volume <sh script> ; runs it in the code volume (/app), as its owner
    docker run --rm -i --user 1000:1000 -v "$CODE_VOLUME:/app" \
        --entrypoint sh "$(img AUTONOMY_NODE_IMAGE)" -c "$1"
}
cd "$TOOLS"
NODE_EXISTS=0
if docker volume inspect "$CODE_VOLUME" >/dev/null 2>&1; then
    NODE_EXISTS=1
    in_volume 'cat /app/.env 2>/dev/null || true' >.env
else
    : >.env
fi
# An existing .env is a node being upgraded: a value it already holds is kept
# unless its flag is passed again, so an upgrade never moves the dashboard
# back to 8080 or points it at another home.
env_value() { sed -n "s/^$1=//p" .env | tail -1; }
# The address an older node has in front of its port, written there by hand
# (DASHBOARD_PORT=127.0.0.1:8080). Compose then publishes there.
port_address() {  # port_address ; echoes the address or nothing
    sed -n 's/^DASHBOARD_PORT=\(.*\):[0-9]*$/\1/p' .env | tail -1
}
# The address stays when --port gives only a number: a new port never opens a
# closed door. An address in --port is the person's own word.
# Asked once more: an earlier run's container may be gone, and what it wrote down not.
check_port "$PORT" "$(env_value DASHBOARD_PORT)" || exit 1
PORT_ADDRESS="$(port_address)"
[[ -n "$PORT" ]] || PORT="$(env_value DASHBOARD_PORT)"
[[ "$PORT" != *:* ]] || PORT_ADDRESS="${PORT%:*}"
PORT="${PORT##*:}"
PORT="${PORT:-8080}"
if [[ -z "$HOST_HOME" ]]; then
    HOST_HOME="$(env_value AUTONOMY_HOST_HOME)"
    HOST_HOME="$(operator_home)"
    check_host_home
fi

# ── 6. Code volume to the release commit (an existing node only) ─────────────
# The image's ENTRYPOINT and CMD run from the autonomy-code volume, which Docker
# seeds from the image only while it is empty: a new image over an existing
# volume runs the old code. So the volume is moved to the commit the release's
# node image carries. A one-shot container of the new image does it as
# autonomy (uid 1000, the volume's owner; root would leave root-owned files
# behind), with the volume at a second path: fetch the image's /app commit
# into the volume's repository, then `git reset --keep`, which never discards
# a change. It runs twice: first only the checks, so a refusal comes before
# anything the node uses has changed (its code, its settings);
# then, with the node's containers stopped, the move, because the dashboard
# hot-reloads from the volume and would otherwise run the new code on the old
# image until `compose up` recreates it.
code_step() {  # code_step check|move ; prints "<old HEAD> <release commit>"
    docker run --rm -i --user 1000:1000 --network none -e HOME=/tmp \
        -e AUTONOMY_CODE_STEP="$1" -e AUTONOMY_ALLOW_DOWNGRADE="$ALLOW_DOWNGRADE" \
        -v "$CODE_VOLUME:/volume" --entrypoint sh "$(img AUTONOMY_NODE_IMAGE)" -s <<'CODE'
set -eu
release=/app code=/volume
want="$(sed -n 's/^commit=//p' "$release/VERSION")"
[ -n "$want" ] || { echo "the release node image names no commit in /app/VERSION" >&2; exit 1; }
cd "$code"
have="$(git rev-parse -q --verify HEAD)" || { echo "the autonomy-code volume holds no git repository" >&2; exit 1; }
if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
    echo "refusing to upgrade: the autonomy-code volume has uncommitted changes (commit or discard them in the dashboard container's /app first)" >&2
    exit 1
fi
git fetch -q "$release" HEAD
[ "$(git rev-parse FETCH_HEAD)" = "$want" ] || { echo "the release node image's /app HEAD is not the commit in its /app/VERSION" >&2; exit 1; }
if ! git merge-base --is-ancestor HEAD "$want" && [ "$AUTONOMY_ALLOW_DOWNGRADE" != 1 ]; then
    echo "refusing to upgrade: the autonomy-code volume's HEAD $have is not an ancestor of release commit $want (a downgrade, or local commits); --allow-downgrade overrides" >&2
    exit 1
fi
if [ "$AUTONOMY_CODE_STEP" = move ]; then
    git reset -q --keep "$want"
    cp "$release/VERSION" "$code/VERSION"
fi
echo "$have $want"
CODE
}
if [[ $NODE_EXISTS -eq 1 ]]; then
    step "checking the $CODE_VOLUME volume against the release commit"
    code_step check >/dev/null || exit 10
    # Every container of the node's Compose project (name: autonomy in
    # docker-compose.yml), found by label. But not the terminals while a session
    # is at work in them: it would end with them. They only run tmux, so new code
    # beside their old image does them no harm; deploy/recreate.sh asks the same
    # question and leaves them too.
    node=label=com.docker.compose.project=autonomy
    terminals="$(docker ps -q --filter "$node" --filter label=com.docker.compose.service=tmux)"
    if [[ -n "$terminals" ]] && sessions="$(docker exec -u 1000:1000 "$terminals" tmux list-sessions -F '#{session_name}' 2>/dev/null)" \
        && [[ -z "$sessions" ]]; then
        terminals=""  # nobody at work: they stop and are renewed with the rest
    fi
    running="$(docker ps -q --filter "$node" | grep -vxF "${terminals:-none}" || true)"
    if [[ -n "$running" ]]; then
        step "stopping the node's containers${terminals:+, but not the terminals: sessions are at work}"
        # shellcheck disable=SC2086
        docker stop $running >/dev/null
    fi
    step "moving the $CODE_VOLUME volume to the release commit"
    moved="$(code_step move)" || {
        echo "the node is stopped and its code volume was not moved; nothing else changed: the volume's deploy/recreate.sh restarts the previous release (DEPLOY.md, Recreating the node's containers)" >&2
        exit 10
    }
    step "code volume: ${moved% *} -> ${moved#* }"
    # From here a failure leaves the node stopped on the release's code: say
    # how to finish, so the operator does not have to guess. A rerun passes
    # the code checks (HEAD is the release commit) and picks up where this
    # one stopped.
    trap 'rc=$?; rm -rf "$TOOLS"
          [[ $rc -eq 0 ]] || echo "the node may be stopped on the new release'"'"'s code: rerun this same command to finish the upgrade" >&2' EXIT
fi

# ── 7. Settings into the code volume ─────────────────────────────────────────
# A first install creates the volume and seeds it from the verified node image
# (Docker copies the image's /app into an empty volume when it is first
# mounted), so the .env written next sits beside that image's code and compose
# file. The labels are the ones Compose puts on a volume it creates itself.
restore_unfinished "$(img AUTONOMY_NODE_IMAGE)"
if [[ -n "$RESTORE" ]]; then
    step "restoring"
    restore_fill "$(img AUTONOMY_NODE_IMAGE)"
fi
if [[ $NODE_EXISTS -eq 0 ]]; then
    step "seeding the $CODE_VOLUME volume from the node image"
    docker volume create --label com.docker.compose.project=autonomy \
        --label com.docker.compose.volume="$CODE_VOLUME" "$CODE_VOLUME" >/dev/null
    docker run --rm -v "$CODE_VOLUME:/app" --entrypoint sh "$(img AUTONOMY_NODE_IMAGE)" -c :
fi
set_env() {  # set_env NAME VALUE ; replaces or appends (no sed -i: BSD sed differs)
    if grep -q "^$1=" .env; then
        sed "s|^$1=.*|$1=$2|" .env >.env.tmp && mv .env.tmp .env
    else
        echo "$1=$2" >>.env
    fi
}
# The plain-HTTP first-screen port: the first free of the candidates, chosen once
# and recorded in .env (docker-compose.yml publishes it on 127.0.0.1). A connect
# probe on localhost is deterministic and needs no tool beyond bash.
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
    if [[ -n "$requested" ]]; then set_env DASHBOARD_HTTP_PORT "$requested"; echo "$requested"; return 0; fi
    if grep -q '^DASHBOARD_HTTP_PORT=' .env; then
        sed -n 's/^DASHBOARD_HTTP_PORT=//p' .env | tail -1; return 0
    fi
    for p in "$@"; do
        if port_is_free "$p"; then set_env DASHBOARD_HTTP_PORT "$p"; echo "$p"; return 0; fi
    done
    return 1
}
set_env AUTONOMY_IMAGE "$(img AUTONOMY_NODE_IMAGE)"
# The Service gateway is started by the dashboard itself, from a Compose run
# inside its container where this .env is not read: docker-compose.yml passes
# the value into the dashboard's environment. A release cut before the gateway
# was published (2026.09.26) has none; its gateway cannot start until updated.
if [[ -n "$(img AUTONOMY_SERVICE_GATEWAY_IMAGE)" ]]; then
    set_env AUTONOMY_SERVICE_GATEWAY_IMAGE "$(img AUTONOMY_SERVICE_GATEWAY_IMAGE)"
fi
set_env AUTONOMY_HOST_HOME "$HOST_HOME"
record_bind "$OPEN"
BIND="$(env_value DASHBOARD_BIND)"
set_env DASHBOARD_PORT "${PORT_ADDRESS:+$PORT_ADDRESS:}$PORT"
LOCAL_DOOR="$(local_door)"
set_env AUTONOMY_LOCAL_DOOR "$LOCAL_DOOR"
HTTP_PORT="$(choose_http_port "$HTTP_PORT" 80 8088 8089)" || {
    echo "ports 80, 8088 and 8089 are all in use on localhost; pass --http-port N" >&2; exit 7; }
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
    step "network preflight (choosing a free subnet)"
    # Host network namespace for the host's routes; the Docker socket so the
    # networks Docker already holds are avoided too.
    subnet_line="$(docker run --rm --network host \
        -v /var/run/docker.sock:/var/run/docker.sock \
        --entrypoint python3 "$(img AUTONOMY_NODE_IMAGE)" \
        -m tools.network.network_preflight --env)" || {
        echo "network preflight could not choose a safe subnet; pass AUTONOMY_SUBNET=<cidr> in the environment" >&2
        exit 6
    }
    echo "$subnet_line" >>.env
fi
# The computer's own name, offered as the first label of the dashboard's
# address in onboarding ("macbook-air.<you>.serve.auto.network"; operator,
# 2026-12-04). Folded to a safe .env value here; the dashboard makes the label.
if ! grep -q '^AUTONOMY_HOST_NAME=' .env; then
    if [[ $OS == Darwin ]]; then
        host_name="$(scutil --get ComputerName 2>/dev/null || hostname)"
    else
        host_name="$(hostname 2>/dev/null || true)"
    fi
    # The owner's possessive goes first ("Alex’s MacBook Air" → "MacBook
    # Air"): a person's first name must never become a public DNS label.
    host_name="$(printf '%s' "$host_name" | sed -E "s/^[^ ]+('|’)s +//" \
        | LC_ALL=C tr -c 'A-Za-z0-9 ._()-' ' ' | tr -s ' ' | cut -c1-63)"
    [[ -z "${host_name// }" ]] || set_env AUTONOMY_HOST_NAME "$host_name"
fi
# Docker Desktop (macOS, Windows) runs the daemon in a VM whose /run is a
# private mount, and Docker refuses the key cache's rslave bind from it ("is
# mounted on /run but it is not a shared or slave mount"). /var/lib/docker is
# a shared mount there and survives the VM's restarts; the dashboard still
# mounts a ramfs over the directory at every start (agents.secret_ramfs).
if ! grep -q '^AUTONOMY_KEYCACHE_HOST=' .env \
        && [[ "$(docker info --format '{{.OperatingSystem}}' 2>/dev/null)" == "Docker Desktop" ]]; then
    set_env AUTONOMY_KEYCACHE_HOST /var/lib/docker/autonomy-keycache
fi
in_volume 'cat >/app/.env.new && mv /app/.env.new /app/.env' <.env

# ── 8. Start, from the volume, and wait for a real answer ────────────────────
# The volume's own recreate command, in a one-shot container of the node image
# with the volume at /app: the Compose project directory is the volume.
node_compose() {  # node_compose <docker compose args> ; Compose in the code volume
    docker run --rm -v /var/run/docker.sock:/var/run/docker.sock -v "$CODE_VOLUME:/app" \
        -w /app --entrypoint docker "$(img AUTONOMY_NODE_IMAGE)" compose "$@"
}
step "starting the node (deploy/recreate.sh in the $CODE_VOLUME volume)"
# A bare -e passes a variable only when it is set here.
docker run --rm -e AUTONOMY_FIRST_ORG -e AUTONOMY_FLEET_INVITE \
    -v /var/run/docker.sock:/var/run/docker.sock -v "$CODE_VOLUME:/app" \
    --entrypoint sh "$(img AUTONOMY_NODE_IMAGE)" /app/deploy/recreate.sh --quiet-pull
for _ in $(seq 1 "${AUTONOMY_READY_TIMEOUT:-180}"); do
    code="$(curl -sk -o /dev/null -w '%{http_code}' --max-time 3 "https://${PORT_ADDRESS:-localhost}:${PORT}/api/ping" || true)"
    [[ "$code" == 200 ]] && break
    sleep 1
done
[[ "${code:-}" == 200 ]] || { echo "the dashboard did not answer /api/ping with 200 (last: $code)" >&2; node_compose ps >&2; exit 5; }
for _ in $(seq 1 30); do
    plain="$(curl -s -o /dev/null -w '%{http_code}' --max-time 3 "http://localhost:${HTTP_PORT}/api/ping" || true)"
    [[ "$plain" == 200 ]] && break
    sleep 1
done
[[ "${plain:-}" == 200 ]] || { echo "the plain-HTTP listener did not answer http://localhost:${HTTP_PORT}/api/ping with 200 (last: $plain)" >&2; node_compose ps >&2; exit 5; }
windows_first_screen_check "$HTTP_PORT" "$PORT"
windows_keep_running
step "dashboard is up"

# ── 9. Record the installed release in the data volume ───────────────────────
# release/installed.env is the lock this node now runs plus when it was
# installed; the one it replaces moves to release/history/. Written only once
# the dashboard answers, so it never names a release that did not start.
INSTALLED_AT="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
docker run --rm -i --user 1000:1000 --network none -e INSTALLED_AT="$INSTALLED_AT" \
    -v autonomy-data:/data --entrypoint sh "$(img AUTONOMY_NODE_IMAGE)" -c '
set -eu
d=/data/release
mkdir -p "$d/history"
if [ -f "$d/installed.env" ]; then
    was="$(sed -n "s/^AUTONOMY_INSTALLED_AT=//p" "$d/installed.env" | tr -d :)"
    mv "$d/installed.env" "$d/history/${was:-unknown-$INSTALLED_AT}.env"
fi
{ cat; echo "AUTONOMY_INSTALLED_AT=$INSTALLED_AT"; } >"$d/installed.env.tmp"
mv "$d/installed.env.tmp" "$d/installed.env"' <"$TOOLS/image-lock.env" \
    || echo "warning: could not record the installed release in the autonomy-data volume (release/installed.env)" >&2
echo
echo "Autonomy ${RELEASE_TAG} is running: open http://localhost:${HTTP_PORT}/"
first_visit autonomy-dashboard-1
still_preparing
# This window was open before the docker group existed for this person.
if [[ -n "${AUTONOMY_IN_DOCKER_GROUP:-}" ]]; then
    echo "Docker commands work in a new terminal window, not yet in this one."
fi
echo "Total time: $(( $(date +%s) - T0 )) s"
[[ -z "$RESTORE" ]] || echo "Your Autonomy is back. Sign in with your password or your recovery code; a passkey of the old computer doesn't work here."
if [[ -n "${AUTONOMY_FLEET_INVITE:-}" ]] && UNUSED="$(unused_code autonomy-dashboard-1)"; then
    printf '\n%s\n' "$UNUSED"
fi
