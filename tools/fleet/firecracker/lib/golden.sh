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
  cid=$(docker create --entrypoint /bin/true "$img"); docker export "$cid" | tar -x -C "$m"; docker rm "$cid" >/dev/null
  "$fill" "$m"
  umount "$m"; rmdir "$m"
  zfs snapshot "$vol@base"
}
