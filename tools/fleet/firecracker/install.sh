#!/bin/bash
# install.sh: install this directory onto an SJC Firecracker host (as root).
# Idempotent. Run from an unpacked copy of the repository's tools/fleet/firecracker
# (plus deploy/releases for the release locks and tools/network/idkit for the
# guest agent), e.g. a `git archive` of a commit:
#
#   C=$(git rev-parse --short <commit>)
#   git archive $C tools/fleet/firecracker deploy/releases tools/network/idkit |
#     ssh host "sudo mkdir -p /opt/firecracker/src/$C && sudo tar -x -C /opt/firecracker/src/$C &&
#               sudo /opt/firecracker/src/$C/tools/fleet/firecracker/install.sh $C"
#
# Installs Firecracker + jailer v1.17.0 when missing (checksum-verified either
# way), the guest kernel built on this host from kernel/ (build-kernel; the
# result must match KERNEL_SHA, so every host has the same bytes), the scripts into /opt/firecracker/bin
# (and microvm.py, the VM lifecycle fc-vm runs, into /opt/firecracker/lib),
# the guest build files into /opt/firecracker/guest, the release locks into
# /opt/firecracker/releases, and the fc-net unit. It does not change
# /opt/firecracker/golden-default or any running VM.
set -euo pipefail
SRC=$(cd "$(dirname "$0")" && pwd); REPO=$(cd "$SRC/../../.." && pwd); FC=/opt/firecracker
FC_VERSION=v1.17.0; KERNEL=vmlinux-6.1.188-autonomy
FC_SHA=99ad0f5cd0514a88aad0e9ae8cfdb3cc3b4ab9d190e1194602406c786b5de7a5
JAILER_SHA=65ef226e96f0ceda55ba643f445801ef2cc0ea667ef67cad8ac4f406c9c8434f
KERNEL_SHA=6a825fbca20bebf19de4a72d01a0aec48469a1fbb1051c0b4fdbc45d4329532f
check() { echo "$1  $2" | sha256sum -c --quiet - ; }
mkdir -p "$FC/$FC_VERSION" "$FC/kernels" "$FC/bin" "$FC/lib" "$FC/guest" "$FC/releases"
if ! { check $FC_SHA "$FC/$FC_VERSION/firecracker" && check $JAILER_SHA "$FC/$FC_VERSION/jailer"; } 2>/dev/null; then
  t=$(mktemp -d)
  curl -fsSL "https://github.com/firecracker-microvm/firecracker/releases/download/$FC_VERSION/firecracker-$FC_VERSION-x86_64.tgz" | tar -xz -C "$t"
  install -m 0755 "$t/release-$FC_VERSION-x86_64/firecracker-$FC_VERSION-x86_64" "$FC/$FC_VERSION/firecracker"
  install -m 0755 "$t/release-$FC_VERSION-x86_64/jailer-$FC_VERSION-x86_64" "$FC/$FC_VERSION/jailer"
  rm -rf "$t"
fi
check $FC_SHA "$FC/$FC_VERSION/firecracker"; check $JAILER_SHA "$FC/$FC_VERSION/jailer"
if ! check $KERNEL_SHA "$FC/kernels/$KERNEL" 2>/dev/null; then
  t=$(mktemp -d); "$SRC/kernel/build-kernel" "$t" >/dev/null
  install -m 0644 "$t/$KERNEL" "$FC/kernels/$KERNEL"; rm -rf "$t"
fi
check $KERNEL_SHA "$FC/kernels/$KERNEL"
ln -sfn "$FC/$FC_VERSION" "$FC/current"; ln -sfn "$FC/kernels/$KERNEL" "$FC/kernels/vmlinux-current"
ln -sfn "$FC/current/firecracker" /usr/local/bin/firecracker; ln -sfn "$FC/current/jailer" /usr/local/bin/jailer

install -m 0755 "$SRC"/bin/* "$FC/bin/"
install -m 0644 "$SRC"/lib/*.py "$SRC"/lib/*.sh "$SRC/lib/private-ranges" "$FC/lib/"   # microvm.py (fc-vm), golden.sh (fc-golden*), private-ranges (fc-net-up), read from ../lib
install -m 0644 "$SRC/guest/Dockerfile" "$SRC/guest/fc-init-common" "$FC/guest/"
install -m 0755 "$SRC/guest/fc-init-docker" "$SRC/guest/fc-init-session" "$SRC/guest/fc-init-builder" "$SRC/guest/fc-init-stub" \
  "$SRC/guest/fc-build-golden" "$SRC/guest/fc-guest-agent" "$FC/guest/"
rm -f "$FC/guest/Dockerfile.session"   # merged into guest/Dockerfile's session target
# The idkit modules fc-guest-agent loads from /usr/local/lib/fc-guest-agent/idkit.
mkdir -p "$FC/guest/idkit"
for m in sealing canonical errors keys; do install -m 0644 "$REPO/tools/network/idkit/$m.py" "$FC/guest/idkit/"; done
[ -d "$REPO/deploy/releases" ] && install -m 0644 "$REPO"/deploy/releases/*.env "$FC/releases/"
# The repository fc-golden-docker --commit and fc-testnode build from; send-commit fills it.
[ -d "$FC/repo.git" ] || { git init -q --bare "$FC/repo.git"; }
ln -sfn "$FC/bin/fc-testnode" /usr/local/bin/fc-testnode
ln -sfn "$FC/bin/fc-vm" /usr/local/bin/fc-vm   # fc-vm and fc-testnode are on PATH; the others run as /opt/firecracker/bin/<name>
if ! cmp -s "$SRC/systemd/fc-net.service" /etc/systemd/system/fc-net.service; then
  install -m 0644 "$SRC/systemd/fc-net.service" /etc/systemd/system/fc-net.service
  systemctl daemon-reload
fi
systemctl enable --now fc-net.service >/dev/null 2>&1
# The channel the host service's software update follows (tools/fleet/hostsvc/software.py):
# written once; editing it changes the channel.
mkdir -p /var/lib/autonomy-hostsvc
[ -e /var/lib/autonomy-hostsvc/host.json ] || echo '{"channel": "dev"}' > /var/lib/autonomy-hostsvc/host.json
echo "${1:-unknown} $(date -u +%FT%TZ)" > "$FC/SOURCE"
echo "installed into $FC from ${1:-an unnamed source} (scripts: $(ls "$SRC/bin" | tr '\n' ' '))"
