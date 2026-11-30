# golden.sh: the golden-image pipeline fc-golden, fc-golden-docker and
# fc-golden-session share. Sourced (bash); installed as /opt/firecracker/lib/golden.sh.
#
# golden_rootfs <zvol> <size> <image> <fill>: create the sparse zvol at 16K
# (its other properties inherited from data/fc/golden), make an ext4 root
# filesystem on it, export <image> into it, run "<fill> <mountpoint>" for the
# caller's own files, unmount, and snapshot <zvol>@base.
golden_rootfs() {
  local vol=$1 size=$2 img=$3 fill=$4 m cid
  zfs create -s -V "$size" -o volblocksize=16k "$vol"; udevadm settle; sleep 1
  mkfs.ext4 -q -F -L fcroot "/dev/zvol/$vol"
  m=$(mktemp -d); mount "/dev/zvol/$vol" "$m"
  cid=$(docker create --entrypoint /bin/true "$img"); docker export "$cid" | tar -x -C "$m"
  # Docker's zfs driver can find the container's dataset busy for a moment
  # after the export (SJC-4, 2026-11-30): ask again before giving up.
  for i in 1 2 3 4 5 6; do docker rm "$cid" >/dev/null 2>&1 && break; sleep 5; done
  if docker container inspect "$cid" >/dev/null 2>&1; then
    echo "export container $cid would not go: docker rm $cid" >&2; umount "$m"; exit 1
  fi
  "$fill" "$m"
  umount "$m"; rmdir "$m"
  zfs snapshot "$vol@base"
}

# The bake: a stage disk boots once as fc-vm index 250 and powers itself off
# (the guest init's fc_bake), and the baked disk becomes <zvol>@base. Used by
# fc-golden-docker (node goldens) and fc-golden-builder (the session builder).
GOLDEN_T0=$(date +%s.%N)
lap() { printf '%-28s %6.1f s\n' "$1" "$(echo "$(date +%s.%N) - $GOLDEN_T0" | bc)"; }

# golden_bake_ready <zvol>: exit 0 when <zvol>@base exists; exit 2 on a
# leftover from an earlier run or a bake VM already running.
golden_bake_ready() {
  local vol=$1 v
  if zfs list -H "$vol@base" >/dev/null 2>&1; then echo "exists: $vol@base"; exit 0; fi
  for v in "$vol" "$vol-stage" data/fc/vm/vm250; do
    zfs list -H "$v" >/dev/null 2>&1 && { echo "leftover $v from an earlier run: zfs destroy -r $v" >&2; exit 2; }
  done
  systemctl is-active --quiet fc-vm250 && { echo "vm250 is running" >&2; exit 2; }
  return 0
}

# golden_bake <zvol> <image> <fill> [size]: write the stage disk (default
# 32G, sparse) from <image> with
# golden_rootfs (<fill> adds the bake marker and what the bake needs), boot
# it, and keep the result as <zvol>@base when the guest removed its marker.
golden_bake() {
  local vol=$1 img=$2 fill=$3 size=${4:-32G} name=${1#data/fc/golden/} bvol=data/fc/vm/vm250 m baked=1
  golden_rootfs "$vol-stage" "$size" "$img" "$fill"
  lap "stage disk written"
  fc-vm up 250 --golden "$name-stage" --vcpu 4 --mem 4096 >/dev/null
  for _ in $(seq 1 1200); do systemctl is-active --quiet fc-vm250 || break; sleep 1; done
  systemctl is-active --quiet fc-vm250 && { fc-vm down 250 >/dev/null; echo "bake VM did not power off in 20 min" >&2; exit 1; }
  fc-vm down 250 >/dev/null
  lap "bake boot finished"
  m=$(mktemp -d); mount -o ro,noload "/dev/zvol/$bvol" "$m"
  grep FCINIT "$m/var/log/fc-init.log" | sed "s/^/  guest: /" || true
  [ -e "$m/etc/autonomy-fc/bake" ] && baked=0
  umount "$m"; rmdir "$m"
  [ $baked = 1 ] || { echo "bake failed: the guest left its bake marker; disk kept at $bvol" >&2; exit 1; }
  zfs snapshot "$bvol@baked"
  zfs send "$bvol@baked" | zfs recv "$vol"
  zfs rename "$vol@baked" "$vol@base"
  zfs destroy -r "$bvol"; zfs destroy -r "$vol-stage"
  lap "golden snapshotted"
}
