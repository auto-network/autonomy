#!/bin/bash
# Host install for the browser capability (graph://149705db-a39): build the
# lease image autonomy-browser:local that the dashboard's browser plugin runs
# every lease in, then record the built image id as the success marker. The
# runner runs this with cwd = the capability's package_root, on each machine.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
repo="$(cd "$here/../../../.." && pwd)"
bash "$repo/tools/browser_broker/image/build.sh"
# The marker is written only once the image is really present.
id="$(docker image inspect --format '{{.Id}}' autonomy-browser:local)"
mkdir -p "$here/../state"
printf '%s\n' "$id" > "$here/../state/image-built"
echo "autonomy-browser:local built: $id"
