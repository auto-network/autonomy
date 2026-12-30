#!/usr/bin/env bash
# Remove Autonomy from this computer, with everything in it.
#
#   bash remove.sh          shows what would go, asks, then deletes exactly that
#   bash remove.sh --list   only shows it
#
# It takes what is provably this installation's: by the labels Compose and the
# session launcher set, and by exact names for the rest. Never by the beginning
# of a name: somebody's own autonomy-something, or a second Autonomy under
# another project name, stays. It never forces: a volume or an image something
# else still uses is refused by Docker and stays.
# Runs on macOS too: bash 3.2, no GNU tools.
set -uo pipefail

PROJECT=label=com.docker.compose.project=autonomy  # `name:` in docker-compose.yml
VOLUMES="autonomy-code autonomy-data autonomy-orgs autonomy-tmux autonomy-service-gateway-control autonomy-prometheus-data"
LEASES=autonomy_leases                              # tools/dashboard/plugins/browser
IMAGES="autonomy-node autonomy-service-gateway autonomy-session autonomy-session-platform autonomy-session-dind autonomy-host-terminal autonomy-browser autonomy-whisper autonomy-comfyui autonomy-speech autonomy-python"

LIST_ONLY=0
case "${1:-}" in
    "") ;;
    --list) LIST_ONLY=1 ;;
    -h|--help) sed -n '2,12p' "$0"; exit 0 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
esac
docker info >/dev/null 2>&1 || { echo "Docker does not answer. Start it, or run this with sudo if your account may not use Docker." >&2; exit 2; }

signins() {  # signins ours|unknown ; sign-ins begun before they carried a label: the whole name, and the
    # image they were started from, which Docker keeps also when that name has moved to a newer build
    local name whose
    docker ps -a --format '{{.Names}}' | grep -E '^autonomy-signin-[0-9a-f]{8,12}$' | while read -r name; do
        case "$(docker inspect --format '{{.Config.Image}}' "$name" 2>/dev/null)" in
            autonomy-session|autonomy-session:latest) whose=ours ;;
            *) whose=unknown ;;
        esac
        [[ "$whose" != "$1" ]] || echo "$name"
    done
}
containers() {  # a session carries no project label: it is known by the volumes it uses;
    # an open sign-in to an assistant has neither: its own label says it
    local v by=()
    for v in $VOLUMES; do by+=(--filter "volume=$v"); done
    { docker ps -a --format '{{.Names}}' --filter "$PROJECT"
      docker ps -a --format '{{.Names}}' ${by[@]+"${by[@]}"}
      docker ps -a --format '{{.Names}}' --filter label=autonomy.signin
      signins ours
      docker ps -a --format '{{.Names}}' --filter "network=$LEASES"; } | sed "/^$/d" | sort -u
}
steps() {  # steps ours|unknown [running] ; the containers of an image's build that was cut off, or is at work
    # The builder gives each step a container without a name of ours: a shell's command, no
    # log, on an image without a name. Ours is known by a line only our recipe has in it: the
    # label at its top, or, in recipes from before the label, one from the third step on. What
    # was cut before that is only told, never deleted.
    local id name kind image whose
    for id in $(docker ps -aq ${2:+--filter status=running}); do
        IFS='|' read -r name kind image < <(docker inspect --format \
            '{{.Name}}|{{.HostConfig.LogConfig.Type}} {{.Path}} {{range $i, $a := .Args}}{{if eq $i 0}}{{$a}}{{end}}{{end}}|{{.Image}}' "$id" 2>/dev/null)
        [[ "$kind" == "none /bin/sh -c" && "$(docker image inspect --format '{{len .RepoTags}}' "$image" 2>/dev/null)" == 0 ]] || continue
        whose=unknown
        ! docker history --no-trunc --format '{{.CreatedBy}}' "$image" 2>/dev/null | grep -E 'LABEL autonomy.recipe=|ARG BD_SHA256_AMD64=' >/dev/null || whose=ours
        [[ "$whose" != "$1" ]] || echo "${name#/}"
    done | sort -u
}
volumes() {
    local v
    { docker volume ls -q --filter "$PROJECT"
      docker volume ls -q --filter label=autonomy.session
      for v in $VOLUMES; do docker volume inspect --format '{{.Name}}' "$v" 2>/dev/null; done; } | sed "/^$/d" | sort -u
}
networks() {
    { docker network ls --format '{{.Name}}' --filter "$PROJECT"
      docker network inspect --format '{{.Name}}' "$LEASES" 2>/dev/null; } | sed "/^$/d" | sort -u
}
images() {
    docker images --digests --format '{{.Repository}} {{.Tag}} {{.Digest}}' | while read -r repo tag digest; do
        case " $IMAGES " in *" $repo "*) ;; *) case "$repo" in ghcr.io/auto-network/*) ;; *) continue ;; esac ;; esac
        if [[ "$tag" != "<none>" ]]; then echo "$repo:$tag"; elif [[ "$digest" != "<none>" ]]; then echo "$repo@$digest"; fi
    done | sed "/^$/d" | sort -u
}

# Under WSL the installers add, after a yes, an entry to the programs Windows starts
# at sign-in. Only the very one they write for this Linux is Autonomy's.
RUN_KEY='HKCU:\Software\Microsoft\Windows\CurrentVersion\Run'
POWERSHELL="$(command -v powershell.exe 2>/dev/null || echo /mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe)"
windows() { "$POWERSHELL" -NoProfile -NonInteractive -Command "$1" 2>/dev/null </dev/null | tr -d '\r'; }
startup() {
    local distro
    grep -qi microsoft "${WSL_OSRELEASE_FILE:-/proc/sys/kernel/osrelease}" 2>/dev/null && [[ -x "$POWERSHELL" ]] || return 0
    distro="${WSL_DISTRO_NAME:-$(wslpath -w / 2>/dev/null | cut -d'\' -f4)}"
    [[ "$(windows "(Get-ItemProperty '$RUN_KEY' -ErrorAction SilentlyContinue).Autonomy")" \
        != "conhost.exe --headless wsl.exe -d $distro --exec sleep infinity" ]] || echo Autonomy
}
remove_startup() {  # remove_startup <name>; Windows has to say that it is gone, silence is no answer
    [[ "$(windows "Remove-ItemProperty '$RUN_KEY' '$1' -ErrorAction SilentlyContinue
        if (-not (Get-ItemProperty '$RUN_KEY' -ErrorAction SilentlyContinue).'$1') { 'gone' }")" == gone ]]
}

show() { echo; echo "$1"; if [[ -n "$2" ]]; then printf '%s\n' "$2" | sed 's/^/  /'; else echo "  none"; fi; }
C="$(containers)" B="$(steps ours)" V="$(volumes)" N="$(networks)" I="$(images)" S="$(startup)"
U="$(signins unknown | grep -vxF -f <(printf '%s\n' "$C"))"
left_alone() { [[ -z "$U" ]] || show "These containers stay, because nothing shows that they are Autonomy's:" "$U"; }
if [[ -z "$C$B$V$N$I$S" ]]; then echo "Nothing of Autonomy's is in this Docker."; left_alone; exit 0; fi
echo "This is what belongs to Autonomy in this Docker:"
show "Containers, running assistants included:" "$C"
[[ -z "$B" ]] || show "Unfinished steps of building the assistants' images:" "$B"
show "Volumes, with all notes, sessions and keys:" "$V"
show "Networks:" "$N"
show "Images:" "$I"
[[ -z "$S" ]] || show "Among the programs Windows starts when you sign in:" "$S"
left_alone
echo
[[ $LIST_ONLY -eq 1 ]] && exit 0
echo "Check that everything in this list is Autonomy's. It is deleted for good; only a backup brings it back."
echo "If a second Autonomy is on this computer, stores of its ended sessions and images it does not use right"
echo "now can be in the list too: they look the same."
read -r -p 'Type "remove" to delete it: ' answer || answer=""
[[ "$answer" == remove ]] || { echo "Nothing was deleted."; exit 1; }

gone() {  # gone <docker command...> <names, one per line> ; deletes each, says what stayed
    local names="$1" name; shift
    printf '%s\n' "$names" | while read -r name; do
        [[ -z "$name" ]] || "$@" "$name" >/dev/null || echo "  stays: $name"
    done
}
build_steps() {  # a build at work ends with the dashboard, and leaves the step it was at
    local n
    for n in 1 2 3 4 5 6 7 8 9 10; do [[ -n "$(steps ours running)" ]] || break; sleep 1; done
    gone "$(steps ours)" docker rm
}
stays="$(gone "$C" docker rm -f; build_steps; gone "$V" docker volume rm; gone "$N" docker network rm; gone "$I" docker rmi; gone "$S" remove_startup)"
if [[ -n "$stays" ]]; then
    echo "Not everything could be removed:"
    printf '%s\n' "$stays"
    echo "Something else uses these, or something started in between. Close what uses them and run this again."
    exit 1
fi
echo "Done. Now restart the computer (with Docker Desktop: restart Docker). Until then the keys"
echo "Autonomy worked with stay in its memory."
echo "Still there, if you had them: Docker itself, the installer's file where you downloaded it, images of"
echo "your own workspaces (docker images), and a folder of your own that you chose for the data."

# What a build leaves behind carries no name of ours, so it is only told: it can be
# another project's. "Up to", because images share parts and Docker counts them in each.
unnamed="$(docker images --filter dangling=true --format '{{.Size}}' 2>/dev/null)"
cache="$(docker system df --format '{{.Type}}={{.Size}}' 2>/dev/null | sed -n 's/^Build Cache=//p')"
[[ "$cache" != 0B ]] || cache=""
if [[ -n "$unnamed$cache" ]]; then
    gb="$(printf '%s\n' "$unnamed" "$cache" | awk '
        /[0-9]TB$/ { s += $1 * 1000 } /[0-9]GB$/ { s += $1 } /[0-9]MB$/ { s += $1 / 1000 }
        END { if (s >= 0.5) printf " up to %.0f GB", s }')"
    echo
    echo "Docker still holds${gb:- something} from building. Some of it may belong to your other projects."
    echo "To free it:"
    # They hold the images they were built on: without them the next line frees nothing.
    others="$(steps unknown)"
    if [[ -n "$others" ]]; then
        echo "  first the steps of a build that was cut off, where they aren't another project's:"
        printf '%s\n' "$others" | sed 's/^/    docker rm /'
        echo "  then:"
    fi
    [[ -z "$unnamed" ]] || echo "    docker image prune"
    [[ -z "$cache" ]] || echo "    docker builder prune"
fi
