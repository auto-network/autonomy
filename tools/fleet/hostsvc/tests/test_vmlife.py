"""Unit tests for the host service's VM lifecycle, against a fake host."""
import json
import os
import subprocess

import pytest

from tools.fleet.firecracker.lib import microvm
from tools.fleet.hostsvc import vmlife
from tools.fleet.hostsvc.vmlife import HOST, HostError, Lifecycle, Slot

GOLDEN = "session-dev"
DISK_A = "0b0c6a52-6a0e-4f43-9c4f-2f0c1e9b0a01"
DISK_B = "0b0c6a52-6a0e-4f43-9c4f-2f0c1e9b0a02"


class FakeHost:
    """Records every command; models ZFS datasets, taps and units."""

    def __init__(self):
        self.calls = []
        self.datasets = {f"data/fc/golden/{GOLDEN}", f"data/fc/golden/{GOLDEN}@base"}
        self.props = {}
        self.volblocksize = {f"data/fc/golden/{GOLDEN}": "16384"}
        self.taps = set()
        self.units = set()
        self.rules_ok = True
        self.missing_tables = set()   # iptables tables whose fc-net-up rules are absent
        self.missing_ranges = set()   # (table, cidr) whose fc-net-up drop is absent
        self.fail_on = None

    def __call__(self, argv, check=True):
        self.calls.append(list(argv))
        rc, out = self._do(list(argv))
        if check and rc != 0:
            raise subprocess.CalledProcessError(rc, argv, out, "fake failure")
        return subprocess.CompletedProcess(argv, rc, out, "")

    def _do(self, a):
        if self.fail_on and self.fail_on(a):
            return 1, ""
        if a[:len(HOST)] == HOST:
            a = a[len(HOST):]
            if a[0] == "systemd-run":
                self.units.add(a[a.index("--unit") + 1])
                return 0, ""
            if a[:2] == ["systemctl", "is-active"]:
                return (0 if a[-1][:-8] in self.units else 3), ""
            if a[:2] == ["systemctl", "stop"]:
                self.units.discard(a[2][:-8])
                return 0, ""
            if a[:2] == ["systemctl", "list-units"]:
                return 0, "".join(f"{u}.service loaded active running x\n" for u in self.units)
            return 0, ""
        if a[0] == "zfs":
            if a[1] == "list":
                if "-d" in a:
                    root = a[-1]
                    return 0, "\n".join(sorted(d for d in self.datasets
                                               if d == root or (d.startswith(root + "/") and "/" not in d[len(root) + 1:])))
                return (0 if a[-1] in self.datasets else 1), a[-1]
            if a[1] == "get":
                return 0, self.volblocksize.get(a[-1], "8192")
            if a[1] == "create":
                self.datasets.add(a[-1])
                self.props[a[-1]] = a[2:-1]
                return 0, ""
            if a[1] == "clone":
                self.datasets.add(a[-1])
                self.props[a[-1]] = a[2:-2]
                return 0, ""
            if a[1] == "rename":
                self.datasets.discard(a[2])
                self.datasets.add(a[3])
                return 0, ""
            if a[1] == "destroy":
                root = a[-1]
                self.datasets = {d for d in self.datasets if d != root and not d.startswith(root + "/")}
                return 0, ""
        if a[0] == "mksquashfs" and not a[2].startswith("/dev/"):
            with open(a[2], "ab") as f:            # the image file the build writes
                f.write(b"squashfs\n")
            return 0, ""
        if a[0] == "ip":
            if a[1:3] == ["tuntap", "add"]:
                self.taps.add(a[4])
            elif a[1:3] == ["link", "del"]:
                if a[3] not in self.taps:
                    return 1, ""
                self.taps.discard(a[3])
            elif a[1:3] == ["link", "show"]:
                return (0 if a[3] in self.taps else 1), ""
            elif a[1:3] == ["-o", "link"]:
                return 0, "".join(f"{i}: {t}: <BROADCAST>\n" for i, t in enumerate(sorted(self.taps)))
            return 0, ""
        if a[0] == "iptables":
            table = a[a.index("-t") + 1] if "-t" in a else "filter"
            gone = table in self.missing_tables or any(t == table and d in a for t, d in self.missing_ranges)
            return (0 if self.rules_ok and not gone else 1), ""
        return 0, ""


class FakeFC(microvm.Host):
    """microvm.Host with the device and file helpers that need root recorded instead."""

    def __init__(self, run, tmp):
        super().__init__(run=run, host=HOST, jail_base=str(tmp / "jail"), cgroup_parent=str(tmp / "cg"),
                         sleep=lambda s: None)
        self.nodes = {}

    def _device(self, dataset):
        return (230, sorted(self.run.datasets).index(dataset))

    def _mknod(self, path, major, minor, uid):
        self.nodes[path] = (major, minor, uid)
        open(path, "w").close()

    def _install_kernel(self, dst, uid):
        open(dst, "w").close()

    def _write_config(self, path, cfg, uid):
        with open(path, "w") as f:
            json.dump(cfg, f)


class FakeLifecycle(Lifecycle):
    def __init__(self, host, tmp):
        super().__init__(run=host, state_dir=str(tmp / "state"), lock_file=str(tmp / "lock"),
                         cgroup_parent=str(tmp / "cg"), sleep=lambda s: None, fc=FakeFC(host, tmp))
        self.jail_base = self.fc.jail_base
        self.nodes = self.fc.nodes


@pytest.fixture
def host():
    return FakeHost()


@pytest.fixture
def life(host, tmp_path, monkeypatch):
    guest = tmp_path / "guest"                       # the installed guest tree
    (guest / "idkit").mkdir(parents=True)
    for name in ("fc-guest-agent", "fc-init-session", "fc-init-common", "idkit/keys.py"):
        (guest / name).write_text(f"{name} v1\n")
    monkeypatch.setattr(vmlife, "GUEST_DIR", str(guest))
    checkout = tmp_path / "checkout"                 # the host's checkout, at a commit
    (checkout / ".git").mkdir(parents=True)
    (checkout / ".git" / "HEAD").write_text("c0ffee" + "0" * 34 + "\n")
    monkeypatch.setattr(vmlife, "PLATFORM_CHECKOUT", str(checkout))
    zvols = tmp_path / "zvol"                        # zvol devices, as plain files

    def opener(real_open=open):
        def fake(path, mode="r", *a, **kw):
            if isinstance(path, str) and path.startswith(str(zvols)) and "+" in mode:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                return real_open(path, "w+b")
            return real_open(path, mode, *a, **kw)
        return fake
    monkeypatch.setattr(vmlife, "ZVOL_DEV", str(zvols))
    monkeypatch.setattr("builtins.open", opener())
    return FakeLifecycle(host, tmp_path)


def start(life, session="s-a", disk=DISK_A, **kw):
    args = dict(session=session, golden=GOLDEN, vcpu=2, mem_mib=2048, session_gib=8,
                session_disk_id=disk, scratch_gib=16)
    args.update(kw)
    return life.start(**args)


def config_of(life, rec):
    with open(os.path.join(life.jail_base, "firecracker", rec["vmid"], "root", "vm.json")) as f:
        return json.load(f)


def test_start_creates_three_disks_tap_jail_and_unit(life, host):
    rec = start(life)
    assert rec["vmid"] == "fcs-0" and rec["tap"] == "fcs0"
    assert set(rec["disks"].values()) <= host.datasets
    assert rec["disks"]["session"] == f"data/fc/session/disk/{DISK_A}"
    assert "fcs0" in host.taps and "fcs-0" in host.units
    jail = os.path.join(life.jail_base, "firecracker", "fcs-0", "root")
    assert sorted(os.listdir(jail)) == ["guest", "platform", "rootfs", "scratch", "session", "slot",
                                        "vm.json", "vmlinux"]
    assert all(uid == rec["uid"] for _, _, uid in life.nodes.values())


def test_zvols_are_16k_and_metadata_cached(life, host):
    rec = start(life)
    for name in ("session", "scratch"):
        opts = host.props[rec["disks"][name]]
        assert "volblocksize=16K" in opts and "primarycache=metadata" in opts and "-s" in opts
    assert "primarycache=metadata" in host.props[rec["disks"]["root"]]


def test_golden_not_16k_is_refused(life, host):
    host.volblocksize[f"data/fc/golden/{GOLDEN}"] = "8192"
    with pytest.raises(HostError) as e:
        start(life)
    assert e.value.code == "image-unavailable"
    assert not any(c[:2] == ["zfs", "clone"] for c in host.calls)


def test_missing_golden_is_refused(life, host):
    with pytest.raises(HostError) as e:
        start(life, golden="nope")
    assert e.value.code == "image-unavailable"


def test_drive_cache_modes_and_layout(life):
    cfg = config_of(life, start(life))
    drives = [(d["drive_id"], d["path_on_host"], d["cache_type"], d["is_root_device"], d["is_read_only"])
              for d in cfg["drives"]]
    assert drives == [("rootfs", "/rootfs", "Writeback", True, False),
                      ("session", "/session", "Writeback", False, False),
                      ("scratch", "/scratch", "Unsafe", False, False),
                      ("guest", "/guest", "Unsafe", False, True),
                      ("platform", "/platform", "Unsafe", False, True),
                      ("slot", "/slot", "Writeback", False, False)]


def test_the_platform_drive_is_this_hosts_checkout_made_once_per_commit(life, host):
    """A launch that wants the platform at /workspace/repo gets this host's
    platform drive mounted there (start_sequence), not 52 MiB of files in
    its bundle: data/fc/platform/p-<commit12>, made once per commit from the
    checkout's working tree (the host service has no git: the commit is
    .git/HEAD, .git is left out), with .platform-commit appended at its
    root, copied onto the zvol."""
    rec = start(life, platform="/workspace/repo")
    ds = rec["disks"]["platform"]
    assert ds == "data/fc/platform/p-c0ffee000000" and ds in host.datasets
    assert rec["platform"] == {"device": "vde", "path": "/workspace/repo"}
    tree, marker = [c for c in host.calls if c[0] == "mksquashfs" and c[1] != vmlife.GUEST_DIR]
    assert tree[1] == vmlife.PLATFORM_CHECKOUT and tree[-2:] == ["-e", ".git"]
    assert "-noappend" not in marker and marker[2] == tree[2]              # appended
    with open(os.path.join(vmlife.ZVOL_DEV, f"{ds}.building"), "rb") as f:
        assert f.read() == b"squashfs\nsquashfs\n"                     # the image, copied
    life.stop("s-a")
    assert "platform" not in start(life)                      # attached, not asked for
    assert len([c for c in host.calls if c[0] == "mksquashfs" and c[1] == vmlife.PLATFORM_CHECKOUT]) == 1
    life.stop("s-a")
    with open(os.path.join(vmlife.PLATFORM_CHECKOUT, ".git", "HEAD"), "w") as f:
        f.write("beef" + "1" * 36 + "\n")                     # the host moved on
    assert start(life)["disks"]["platform"] == "data/fc/platform/p-beef11111111"


def test_the_guest_drive_is_the_installed_guest_tree_made_once_per_content(life, host):
    """The agent, idkit and session init reach every VM on a read-only drive
    named by their content (fc-init-stub mounts it as /dev/vdd): a changed
    tree is a new drive, the same tree the drive already made."""
    rec = start(life)
    ds = rec["disks"]["guest"]
    assert ds == "data/fc/guest/g-" + vmlife.guest_tree_hash(vmlife.GUEST_DIR)[:16]
    assert ds in host.datasets and f"{ds}.building" not in host.datasets
    squash = [c for c in host.calls if c[0] == "mksquashfs" and c[1] == vmlife.GUEST_DIR]
    assert squash == [["mksquashfs", vmlife.GUEST_DIR, f"/dev/zvol/{ds}.building", "-noappend",
                       "-quiet", "-e", "__pycache__"]]
    life.stop("s-a")
    assert ds in host.datasets                            # shared: a stop keeps it
    start(life)
    assert len([c for c in host.calls if c[0] == "mksquashfs" and c[1] == vmlife.GUEST_DIR]) == 1
    with open(os.path.join(vmlife.GUEST_DIR, "fc-guest-agent"), "w") as f:
        f.write("fc-guest-agent v2\n")
    life.stop("s-a")
    assert start(life)["disks"]["guest"] != ds


FOLDERS = [{"org": "autonomy", "folder_id": "f-docs", "path": "/shared/docs",
            "working_path": "/home/autonomy/shared/docs"},
           {"org": "anchore", "folder_id": "f-specs", "path": "/shared/specs",
            "working_path": "/home/autonomy/shared/specs"}]
IMAGE = "data/fc/folders-img/abc/f-docs/m0123456789abcdef"
IMAGE_AT = {"dataset": IMAGE, "generation": 7, "manifest_sha256": "0123456789abcdef" + "0" * 48}


def test_folder_drives_follow_scratch_read_only_in_declared_order_then_the_slot(life, host):
    host.datasets.add(IMAGE)
    life.folder_image = lambda org, fid: IMAGE_AT if (org, fid) == ("autonomy", "f-docs") else None
    rec = start(life, folders=FOLDERS)
    cfg = config_of(life, rec)
    drives = [(d["drive_id"], d["cache_type"], d["is_read_only"]) for d in cfg["drives"]]
    assert drives == [("rootfs", "Writeback", False), ("session", "Writeback", False),
                      ("scratch", "Unsafe", False), ("guest", "Unsafe", True),
                      ("platform", "Unsafe", True),
                      ("folder0", "Unsafe", True), ("folder1", "Unsafe", True),
                      ("slot", "Writeback", False)]
    f0, f1 = rec["folders"]
    # The guest's device names, in Firecracker's attach order: vda root, vdd
    # the guest drive, vde the platform drive, ... vdh slot.
    assert (f0["device"], f1["device"]) == ("vdf", "vdg")
    assert f0["dataset"] == IMAGE and f0["image"] is True
    assert f1["dataset"] == "data/fc/session/run/fcs-0/folder1" and f1["image"] is False
    # auto-rwlxn: the image drive records the version it was attached with.
    assert (f0["generation"], f0["manifest_sha256"]) == (7, IMAGE_AT["manifest_sha256"])
    assert "generation" not in f1 and "manifest_sha256" not in f1
    assert {k: f0[k] for k in ("org", "folder_id", "path", "working_path")} == FOLDERS[0]
    # The device nodes behind each drive are the datasets named.
    jail = os.path.join(life.jail_base, "firecracker", "fcs-0", "root")
    assert life.nodes[os.path.join(jail, "folder0")][1] == sorted(host.datasets).index(IMAGE)
    assert life.nodes[os.path.join(jail, "slot")][1] == sorted(host.datasets).index(rec["disks"]["slot"])


def test_placeholder_and_slot_are_empty_zvols_in_the_run_dataset(life, host):
    rec = start(life, folders=FOLDERS[:1])
    placeholder, slot = rec["folders"][0]["dataset"], rec["disks"]["slot"]
    creates = {c[-1]: c for c in host.calls if c[:2] == ["zfs", "create"]}
    assert creates[slot][creates[slot].index("-V") + 1] == "64M"
    assert creates[placeholder][creates[placeholder].index("-V") + 1] == vmlife.PLACEHOLDER_SIZE
    assert "volblocksize=16K" in host.props[slot] and "-s" in host.props[slot]
    assert slot.startswith("data/fc/session/run/fcs-0/") and placeholder.startswith("data/fc/session/run/fcs-0/")


def test_an_image_the_host_does_not_hold_gets_a_placeholder(life, host):
    life.folder_image = lambda org, fid: IMAGE_AT       # named, but not on this pool
    rec = start(life, folders=FOLDERS[:1])
    assert rec["folders"][0]["image"] is False and rec["folders"][0]["dataset"] in host.datasets


def test_stop_removes_placeholders_and_slot_but_never_a_folder_image(life, host):
    host.datasets.add(IMAGE)
    life.folder_image = lambda org, fid: IMAGE_AT if fid == "f-docs" else None
    rec = start(life, folders=FOLDERS)
    life.stop("s-a")
    assert IMAGE in host.datasets
    assert rec["folders"][1]["dataset"] not in host.datasets and rec["disks"]["slot"] not in host.datasets
    assert life.leftovers(Slot(0)) == []


def test_guest_device_names():
    assert [vmlife.guest_device(i) for i in (0, 3, 25, 26, 27)] == ["vda", "vdd", "vdz", "vdaa", "vdab"]


def test_each_vm_gets_its_own_cid_socket_tap_and_network(life):
    a, b = start(life), start(life, session="s-b", disk=DISK_B)
    ca, cb = config_of(life, a), config_of(life, b)
    assert ca["vsock"]["guest_cid"] != cb["vsock"]["guest_cid"]
    assert ca["vsock"]["guest_cid"] >= 3 and ca["vsock"]["guest_cid"] != 3
    assert a["vsock"] != b["vsock"] and a["tap"] != b["tap"]
    assert {a["guest_ip"], a["host_ip"]}.isdisjoint({b["guest_ip"], b["host_ip"]})
    assert ca["network-interfaces"][0]["guest_mac"] != cb["network-interfaces"][0]["guest_mac"]
    assert f"ip={a['guest_ip']}::{a['host_ip']}:255.255.255.252:" in ca["boot-source"]["boot_args"]


def test_slot_addressing_stays_in_session_net():
    last = Slot(vmlife.MAX_SLOTS - 1)
    assert last.guest_ip == "10.201.255.254" and last.host_ip == "10.201.255.253"
    assert Slot(1).host_ip == "10.201.0.5" and Slot(1).guest_ip == "10.201.0.6"
    assert len({Slot(n).mac for n in range(vmlife.MAX_SLOTS)}) == vmlife.MAX_SLOTS


def test_firecracker_runs_in_a_host_systemd_unit_outside_the_container(life, host):
    start(life, vcpu=4, mem_mib=4096)
    runs = [c for c in host.calls if "systemd-run" in c]
    assert len(runs) == 1
    c = runs[0]
    assert c[:len(HOST)] == HOST  # via PID 1's namespace: host systemd owns the process
    assert c[c.index("--unit") + 1] == "fcs-0"
    assert "cpu.max=400000 100000" in c
    assert f"memory.max={(4096 + vmlife.MEM_OVERHEAD_MIB) * 1048576}" in c
    assert c[c.index("--uid") + 1] == str(vmlife.UID_BASE)


def test_device_nodes_follow_udevadm_settle_on_the_host(life, host):
    start(life)
    # The last settle: making the guest drive (once, before the VM's disks)
    # settles too.
    settle = max(i for i, c in enumerate(host.calls) if c == HOST + ["udevadm", "settle"])
    assert settle > max(i for i, c in enumerate(host.calls) if c[:2] in (["zfs", "clone"], ["zfs", "create"]))
    assert settle < next(i for i, c in enumerate(host.calls) if "systemd-run" in c)


def test_stop_leaves_only_the_session_disk(life, host):
    rec = start(life)
    out = life.stop("s-a")
    assert out["kept"] == rec["disks"]["session"]
    assert rec["disks"]["session"] in host.datasets
    assert rec["disks"]["root"] not in host.datasets and rec["disks"]["scratch"] not in host.datasets
    assert not host.taps and not host.units
    assert life.leftovers(Slot(0)) == [] and life.records() == []


def test_restart_reattaches_the_kept_session_disk_with_a_fresh_scratch(life, host):
    start(life)
    life.stop("s-a")
    creates = len([c for c in host.calls if c[:2] == ["zfs", "create"] and DISK_A in c[-1]])
    rec = start(life)
    assert rec["disks"]["session"] in host.datasets
    assert len([c for c in host.calls if c[:2] == ["zfs", "create"] and DISK_A in c[-1]]) == creates
    assert rec["disks"]["scratch"] in host.datasets


def test_start_is_idempotent_per_running_session(life, host):
    a = start(life)
    again = start(life)
    assert again["already_running"] and again["vmid"] == a["vmid"]
    assert len([c for c in host.calls if "systemd-run" in c]) == 1


def test_a_dead_vm_is_cleared_before_a_new_start(life, host):
    start(life)
    host.units.clear()  # Firecracker exited on its own
    rec = start(life)
    assert "already_running" not in rec and "fcs-0" in host.units


def test_a_resume_whose_session_disk_is_gone_is_refused_and_creates_nothing(life, host):
    """auto-5khgz (design §9 Q4, D13): a resume reattaches the kept disk and
    never makes an empty one in its place."""
    with pytest.raises(HostError) as e:
        start(life, resume=True)
    assert e.value.code == "session-disk-lost"
    disk = f"data/fc/session/disk/{DISK_A}"
    assert disk not in host.datasets                     # never made, even once
    assert not any(c[:2] == ["zfs", "create"] and c[-1] == disk for c in host.calls)
    assert life.records() == [] and life.leftovers(Slot(0)) == []


def test_a_resume_reattaches_the_kept_session_disk(life, host):
    start(life)
    life.stop("s-a")
    host.calls.clear()
    rec = start(life, resume=True)
    assert rec["disks"]["session"] in host.datasets
    assert not any(c[:2] == ["zfs", "create"] and c[-1] == rec["disks"]["session"] for c in host.calls)


def test_session_disk_cannot_be_attached_twice(life):
    start(life)
    with pytest.raises(HostError) as e:
        start(life, session="s-b", disk=DISK_A)
    assert e.value.code == "session-disk-in-use"


def test_slots_are_reused_after_stop(life):
    start(life)
    start(life, session="s-b", disk=DISK_B)
    life.stop("s-a")
    assert start(life, session="s-c", disk="0b0c6a52-6a0e-4f43-9c4f-2f0c1e9b0a03")["slot"] == 0


def test_failed_start_cleans_up_but_keeps_session_disk(life, host):
    host.fail_on = lambda a: a[:1] == ["ip"] and a[1:3] == ["addr", "add"]
    with pytest.raises(HostError) as e:
        start(life)
    assert e.value.code == "start-failed"
    assert f"data/fc/session/disk/{DISK_A}" in host.datasets
    assert life.leftovers(Slot(0)) == [] and life.records() == []


def test_no_start_without_isolation_rules(life, host):
    host.rules_ok = False
    with pytest.raises(HostError) as e:
        start(life)
    assert e.value.code == "network-rules-missing"
    assert not host.taps and not any("systemd-run" in c for c in host.calls)


def test_sizes_are_the_grants_to_enforce(life, host):
    rec = start(life, vcpu=3, mem_mib=777, session_gib=1, scratch_gib=1)   # no ranges here
    assert config_of(life, rec)["machine-config"] == {"vcpu_count": 3, "mem_size_mib": 777}


def test_the_session_name_never_reaches_the_kernel_command_line(life):
    rec = start(life, session="auto-1106-230404")
    boot = config_of(life, rec)["boot-source"]["boot_args"]
    assert "auto-1106-230404" not in boot and boot.endswith("fc_name=fcs-0")


@pytest.mark.parametrize("table", ["raw", "mangle"])
def test_no_start_without_the_rules_tailscale_cannot_precede(life, host, table):
    host.missing_tables.add(table)    # e.g. fc-net-up from before the raw and mangle confinement
    with pytest.raises(HostError) as e:
        start(life)
    assert e.value.code == "network-rules-missing" and table in e.value.detail
    assert not host.taps and not any("systemd-run" in c for c in host.calls)


@pytest.mark.parametrize("table", ["raw", "filter"])
@pytest.mark.parametrize("cidr", microvm.PRIVATE_RANGES)
def test_no_start_when_any_private_range_drop_is_missing(life, host, table, cidr):
    host.missing_ranges.add((table, cidr))
    with pytest.raises(HostError) as e:
        start(life)
    assert e.value.code == "network-rules-missing" and cidr in e.value.detail
    assert not host.taps and not any("systemd-run" in c for c in host.calls)


def test_the_ranges_are_one_list_with_fc_net_up():
    assert microvm.PRIVATE_RANGES == ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",
                                      "100.64.0.0/10", "169.254.0.0/16")
    net_up = open(os.path.join(os.path.dirname(microvm.__file__), "..", "bin", "fc-net-up")).read()
    assert "lib/private-ranges" in net_up
    assert not any(cidr in net_up for cidr in microvm.PRIVATE_RANGES)   # no second copy


def test_a_failed_destroy_keeps_the_record_and_a_second_stop_finishes(life, host):
    rec = start(life)
    run_ds = f"data/fc/session/run/{rec['vmid']}"
    host.fail_on = lambda a: a[:2] == ["zfs", "destroy"] and a[-1] == run_ds
    with pytest.raises(HostError) as e:
        life.stop("s-a")
    assert e.value.code == "stop-incomplete" and run_ds in e.value.detail
    assert [r["session"] for r in life.records()] == ["s-a"]       # the slot stays held
    host.fail_on = None
    out = life.stop("s-a")                                          # a repeated stop tries again
    assert out["stopped"] and life.records() == [] and run_ds not in host.datasets


def test_halt_ends_the_vm_through_its_cgroup_never_a_pid_from_the_jail(life, host):
    rec = start(life)
    cg = os.path.join(life.cgroup_parent, rec["vmid"])
    os.makedirs(cg)
    bystander = subprocess.Popen(["sleep", "30"])
    try:
        # The jailed uid can write the jail: a pid it plants there is never signalled.
        jail_root = os.path.join(life.jail_base, "firecracker", rec["vmid"], "root")
        with open(os.path.join(jail_root, "firecracker.pid"), "w") as f:
            f.write(str(bystander.pid))
        # A real cgroup directory is removable with its control files in it;
        # this stand-in holds a plain cgroup.kill file, so it is reported left.
        with pytest.raises(HostError, match="cgroup"):
            life.stop("s-a")
        assert open(os.path.join(cg, "cgroup.kill")).read() == "1"
        assert bystander.poll() is None
    finally:
        bystander.kill()
        bystander.wait()


def test_one_unreadable_state_file_fails_only_its_own_vm(life, host):
    a, b = start(life, session="s-a", disk=DISK_A), start(life, session="s-b", disk=DISK_B)
    c = start(life, session="s-c", disk="0b0c6a52-6a0e-4f43-9c4f-2f0c1e9b0a03")
    bad = os.path.join(life.state_dir, f"{c['vmid']}.json")
    with open(bad, "w") as f:
        f.write('{"session": "s-c", "vmid": ')         # torn
    st = {v["vmid"]: v for v in life.status()}
    assert {st[a["vmid"]]["session"], st[b["vmid"]]["session"]} == {"s-a", "s-b"}
    assert st[c["vmid"]]["failed"] == "state-file-unreadable" and bad in st[c["vmid"]]["reason"]
    assert life.stop("s-a")["stopped"] and life.stop("s-b")["stopped"]
    d = start(life, session="s-d", disk=DISK_A)
    assert d["vmid"] != c["vmid"]                      # the unreadable VM's slot stays held


def test_concurrent_state_writes_leave_a_parseable_file(life):
    import threading
    rec = {"vmid": "fcs-9", "session": "s-x", "slot": 9, "pad": "x" * 4096}
    errors = []

    def writer(n):
        try:
            for i in range(40):
                life._write_state({**rec, "n": n, "i": i})
        except Exception as exc:      # noqa: BLE001 - any failure is the finding
            errors.append(exc)

    threads = [threading.Thread(target=writer, args=(n,)) for n in range(6)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert errors == []
    with open(os.path.join(life.state_dir, "fcs-9.json")) as f:
        assert json.load(f)["session"] == "s-x"


def test_no_start_without_the_source_address_check(life, host):
    host.missing_ranges.add(("raw", "rpfilter"))       # the rule fc-net-up adds per guest interface
    with pytest.raises(HostError) as e:
        start(life)
    assert e.value.code == "network-rules-missing" and "rpfilter" in e.value.detail
    assert not host.taps and not any("systemd-run" in c for c in host.calls)


def test_stop_unknown_session(life):
    with pytest.raises(HostError) as e:
        life.stop("nobody")
    assert e.value.code == "no-such-session"


# ---- microvm: read_only and patch_drive ---------------------------------------

def test_vm_config_honours_read_only():
    spec = microvm.Spec("j", "u", 1, 1, 128, (microvm.Drive("rootfs", "d/r", "Writeback", root=True),
                                              microvm.Drive("ro", "d/i", "Unsafe", read_only=True)),
                        microvm.Net("t", "10.0.0.2", "10.0.0.1", 30, "06:00:00:00:00:01"), 3, "h")
    assert [d["is_read_only"] for d in microvm.vm_config(spec)["drives"]] == [False, True]
    assert microvm.Drive("x", "d", "Unsafe").read_only is False


class ApiFC(FakeFC):
    def __init__(self, run, tmp, answer=(204, "")):
        super().__init__(run, tmp)
        self.requests, self.answer = [], answer

    def _api(self, sock, method, path, body):
        self.requests.append((sock, method, path, body))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def test_patch_drive_makes_the_node_in_the_jail_and_patches_over_api_sock(host, tmp_path):
    fc = ApiFC(host, tmp_path)
    jail = os.path.join(fc.jail_dir("fcs-3"), "root")
    os.makedirs(jail)
    clone = "data/fc/session/run/fcs-3/w-f-docs"
    host.datasets.add(clone)
    fc.patch_drive("fcs-3", "slot", "/w-f-docs", dataset=clone, uid=30003)
    assert fc.nodes[os.path.join(jail, "w-f-docs")] == (230, sorted(host.datasets).index(clone), 30003)
    assert fc.requests == [(os.path.join(jail, "api.sock"), "PATCH", "/drives/slot",
                            {"drive_id": "slot", "path_on_host": "/w-f-docs"})]
    assert host.calls.index(HOST + ["udevadm", "settle"]) == 0    # node made after settle


def test_patch_drive_back_replaces_an_existing_node(host, tmp_path):
    fc = ApiFC(host, tmp_path)
    jail = os.path.join(fc.jail_dir("fcs-3"), "root")
    os.makedirs(jail)
    open(os.path.join(jail, "slot"), "w").close()        # the node boot() made
    host.datasets.add("data/fc/session/run/fcs-3/slot")
    fc.patch_drive("fcs-3", "slot", "/slot", dataset="data/fc/session/run/fcs-3/slot", uid=30003)
    assert os.path.join(jail, "slot") in fc.nodes and fc.requests[0][2] == "/drives/slot"


@pytest.mark.parametrize("answer", [(400, '{"fault_message":"bad"}'), ConnectionRefusedError("no socket")])
def test_patch_drive_failure_is_typed(host, tmp_path, answer):
    fc = ApiFC(host, tmp_path, answer=answer)
    os.makedirs(os.path.join(fc.jail_dir("fcs-3"), "root"))
    host.datasets.add("d/clone")
    with pytest.raises(HostError) as e:
        fc.patch_drive("fcs-3", "slot", "/w", dataset="d/clone", uid=1)
    assert e.value.code == "patch-drive-failed"


@pytest.mark.parametrize("path", ["w", "/", "/a/b", "/..", "/../x"])
def test_patch_drive_node_is_one_name_at_the_jail_root(host, tmp_path, path):
    fc = ApiFC(host, tmp_path)
    with pytest.raises(HostError) as e:
        fc.patch_drive("fcs-3", "slot", path, dataset="d/clone", uid=1)
    assert e.value.code == "patch-drive-failed" and fc.requests == [] and fc.nodes == {}


def test_patch_drive_speaks_http_over_the_unix_socket(tmp_path):
    """The real _api against a Unix-socket server standing in for Firecracker."""
    import socket
    import threading
    sock_path = str(tmp_path / "api.sock")
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(sock_path)
    srv.listen(1)
    seen = {}

    def serve():
        conn, _ = srv.accept()
        data = b""
        while b"\r\n\r\n" not in data:
            data += conn.recv(4096)
        head, _, body = data.partition(b"\r\n\r\n")
        length = int([h for h in head.split(b"\r\n") if h.lower().startswith(b"content-length")][0].split(b":")[1])
        while len(body) < length:
            body += conn.recv(4096)
        seen["line"], seen["body"] = head.split(b"\r\n")[0], json.loads(body)
        conn.sendall(b"HTTP/1.1 204 No Content\r\n\r\n")
        conn.close()

    t = threading.Thread(target=serve)
    t.start()
    try:
        status, _ = microvm.Host()._api(sock_path, "PATCH", "/drives/slot", {"drive_id": "slot", "path_on_host": "/w"})
    finally:
        t.join(5)
        srv.close()
    assert status == 204 and seen["line"] == b"PATCH /drives/slot HTTP/1.1"
    assert seen["body"] == {"drive_id": "slot", "path_on_host": "/w"}


def test_stop_hands_the_vms_folder_drives_to_folders_released_once_its_record_is_gone(life, host):
    """A stopped VM no longer attaches its folder images: the folder volumes
    learn it at stop (graph://e76eed17-f80 §8.1.4), with the VM's record gone
    and the lifecycle lock released."""
    host.datasets.add(IMAGE)
    life.folder_image = lambda org, fid: IMAGE_AT if fid == "f-docs" else None
    rec = start(life, folders=FOLDERS)
    seen = []

    def released(folders):
        seen.append((folders, [r["session"] for r in life.records()]))
        with life.locked():                         # not held by stop
            pass

    life.folders_released = released
    assert life.stop("s-a")["stopped"] is True
    assert seen == [(rec["folders"], [])]


def test_drives_no_vm_uses_are_collected_and_the_current_and_used_ones_stay(life, host):
    """Every guest change and every commit the host runs makes a drive; the
    golden refresh's collect destroys those no running VM's record names and
    that are not the current ones. One being made (.building) stays."""
    a = start(life, session="s-a", disk=DISK_A)
    old_guest = a["disks"]["guest"]
    with open(os.path.join(vmlife.GUEST_DIR, "fc-guest-agent"), "w") as f:
        f.write("fc-guest-agent v2\n")
    b = start(life, session="s-b", disk="0" * 8 + "-0000-4000-8000-" + "0" * 12)
    assert b["disks"]["guest"] != old_guest
    host.datasets.add(f"{vmlife.GUEST_ROOT}/g-0123456789abcdef.building")
    assert life.collect_drives() == []                       # s-a still uses the old one
    life.stop("s-a")
    assert life.collect_drives() == [old_guest]
    assert old_guest not in host.datasets
    assert {b["disks"]["guest"], b["disks"]["platform"],
            f"{vmlife.GUEST_ROOT}/g-0123456789abcdef.building"} <= host.datasets
    life.stop("s-b")
    assert life.collect_drives() == []                       # the current ones stay
