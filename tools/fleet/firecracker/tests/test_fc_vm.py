"""fc-vm as a caller of microvm: its node and test-node VMs keep the jail,
unit, disk, network, config and output the bash fc-vm gave them."""
import importlib.machinery
import importlib.util
import json
import os
import subprocess

import pytest

from tools.fleet.firecracker.lib import microvm

BIN = os.path.join(os.path.dirname(__file__), "..", "bin", "fc-vm")


def _load_fc_vm():
    loader = importlib.machinery.SourceFileLoader("fc_vm", BIN)
    spec = importlib.util.spec_from_loader("fc_vm", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


fc_vm = _load_fc_vm()


class FakeRun:
    def __init__(self):
        self.calls = []
        self.datasets = {"data/fc/golden/g1@base"}
        self.taps = set()
        self.units = {}          # unit -> sub state

    def __call__(self, argv, check=True):
        a = list(argv)
        self.calls.append(a)
        rc, out = 0, ""
        if a[:2] == ["zfs", "list"]:
            rc = 0 if a[-1] in self.datasets else 1
        elif a[:2] == ["zfs", "clone"]:
            rc = 0 if a[-2] in self.datasets else 1
            if not rc:
                self.datasets.add(a[-1])
        elif a[:2] == ["zfs", "destroy"]:
            self.datasets.discard(a[-1])
        elif a[:3] == ["ip", "link", "show"]:
            rc = 0 if a[3] in self.taps else 1
        elif a[:3] == ["ip", "tuntap", "add"]:
            self.taps.add(a[4])
        elif a[:3] == ["ip", "link", "del"]:
            self.taps.discard(a[3])
        elif a[:1] == ["systemd-run"]:
            self.units[a[a.index("--unit") + 1]] = "running"
        elif a[:2] == ["systemctl", "is-active"]:
            rc = 0 if a[-1][:-8] in self.units else 3
        elif a[:2] == ["systemctl", "stop"]:
            self.units.pop(a[2][:-8], None)
        elif a[:2] == ["systemctl", "list-units"]:
            out = "".join(f"{u}.service loaded active {s} Firecracker\n" for u, s in sorted(self.units.items()))
        if check and rc:
            raise subprocess.CalledProcessError(rc, a, out, "fake failure")
        return subprocess.CompletedProcess(a, rc, out, "")


class FakeFC(microvm.Host):
    def __init__(self, run, tmp):
        super().__init__(run=run, jail_base=str(tmp / "jail"), cgroup_parent=str(tmp / "cg"),
                         sleep=lambda s: None)

    def _device(self, dataset):
        return (230, 0)

    def _mknod(self, path, major, minor, uid):
        open(path, "w").close()

    def _install_kernel(self, dst, uid):
        open(dst, "w").close()

    def _write_config(self, path, cfg, uid):
        with open(path, "w") as f:
            json.dump(cfg, f)


@pytest.fixture
def run():
    return FakeRun()


@pytest.fixture
def fc(run, tmp_path):
    return FakeFC(run, tmp_path)


def config(fc, jail_id):
    with open(os.path.join(fc.jail_dir(jail_id), "root", "vm.json")) as f:
        return json.load(f)


# The bash fc-vm's vm.json for a node VM (5) and a test node (1005), field for
# field; the only addition is the drive's cache_type, stated as the default it had.
OLD = {
    5: {"boot": "console=ttyS0 reboot=k panic=1 pci=off ip=10.200.0.15::10.200.0.1:255.255.0.0:vm5:eth0:off "
                "init=/sbin/fc-init fc_name=vm5",
        "mac": "06:00:0a:c8:00:05", "tap": "fctap5"},
    1005: {"boot": "console=ttyS0 reboot=k panic=1 pci=off ip=10.200.133.2::10.200.133.1:255.255.255.0:vm1005:"
                   "eth0:off init=/sbin/fc-init fc_name=vm1005",
           "mac": "06:00:0a:c8:03:ed", "tap": "fctn1005"},
}


@pytest.mark.parametrize("idx", sorted(OLD))
def test_up_writes_the_config_the_bash_fc_vm_wrote(fc, run, idx, capsys):
    assert fc_vm.main(["up", str(idx), "--golden", "g1", "--vcpu", "2", "--mem", "4096"], fc) == 0
    cfg = config(fc, f"vm{idx}")
    assert cfg == {
        "boot-source": {"kernel_image_path": "/vmlinux", "boot_args": OLD[idx]["boot"]},
        "drives": [{"drive_id": "rootfs", "path_on_host": "/rootfs", "is_root_device": True,
                    "is_read_only": False, "cache_type": "Unsafe"}],
        "machine-config": {"vcpu_count": 2, "mem_size_mib": 4096},
        "network-interfaces": [{"iface_id": "eth0", "guest_mac": OLD[idx]["mac"], "host_dev_name": OLD[idx]["tap"]}],
        "vsock": {"guest_cid": 3, "uds_path": "/v.sock"},
    }
    ip = fc_vm.ip_of(idx)
    assert capsys.readouterr().out == f"vm{idx} up: {ip} (vcpu=2 mem=4096MiB disk=data/fc/vm/vm{idx})\n"
    assert sorted(os.listdir(os.path.join(fc.jail_dir(f"vm{idx}"), "root"))) == ["rootfs", "vm.json", "vmlinux"]


def test_up_clones_once_and_runs_the_same_jailer_unit(fc, run):
    fc_vm.main(["up", "5", "--golden", "g1", "--vcpu", "2", "--mem", "4096"], fc)
    assert ["zfs", "clone", "data/fc/golden/g1@base", "data/fc/vm/vm5"] in run.calls
    (unit,) = [c for c in run.calls if c[:1] == ["systemd-run"]]   # on the host itself, no nsenter
    assert unit == ["systemd-run", "--quiet", "--unit", "fc-vm5", "--collect", "-p", "KillMode=mixed",
                    "/opt/firecracker/current/jailer", "--id", "vm5",
                    "--exec-file", "/opt/firecracker/current/firecracker", "--uid", "20005", "--gid", "20005",
                    "--chroot-base-dir", "/srv/jailer", "--cgroup-version", "2",
                    "--cgroup", "cpu.max=200000 100000", "--cgroup", f"memory.max={(4096 + 256) * 1048576}",
                    "--", "--config-file", "/vm.json", "--api-sock", "/api.sock"]
    run.units.clear()
    fc_vm.main(["up", "5", "--golden", "g1"], fc)
    assert len([c for c in run.calls if c[:2] == ["zfs", "clone"]]) == 1    # the kept disk is reused


def test_bridge_port_and_routed_test_node_taps(fc, run):
    fc_vm.main(["up", "5", "--golden", "g1"], fc)
    fc_vm.main(["up", "1005", "--golden", "g1"], fc)
    nets = [c for c in run.calls if c[:1] in (["ip"], ["bridge"], ["sysctl"]) and c[:3] != ["ip", "link", "show"]]
    assert nets == [
        ["ip", "tuntap", "add", "dev", "fctap5", "mode", "tap", "user", "20005", "group", "20005"],
        ["ip", "link", "set", "fctap5", "master", "fcbr0"],
        ["bridge", "link", "set", "dev", "fctap5", "isolated", "on"],
        ["ip", "link", "set", "fctap5", "up"],
        ["ip", "tuntap", "add", "dev", "fctn1005", "mode", "tap", "user", "21005", "group", "21005"],
        ["sysctl", "-qw", "net.ipv6.conf.fctn1005.disable_ipv6=1"],
        ["ip", "addr", "add", "10.200.133.1/24", "dev", "fctn1005"],
        ["ip", "link", "set", "fctn1005", "up"],
    ]


def test_device_nodes_are_found_after_udevadm_settle(fc, run):
    fc_vm.main(["up", "5", "--golden", "g1"], fc)
    settle = run.calls.index(["udevadm", "settle"])
    assert settle > run.calls.index(["zfs", "clone", "data/fc/golden/g1@base", "data/fc/vm/vm5"])
    assert settle < next(i for i, c in enumerate(run.calls) if c[:1] == ["systemd-run"])


def test_up_of_a_running_vm_says_so_and_changes_nothing(fc, run, capsys):
    run.units["fc-vm7"] = "running"
    assert fc_vm.main(["up", "7", "--golden", "g1"], fc) == 0
    assert capsys.readouterr().out == "vm7 already running (10.200.0.17)\n"
    assert not any(c[:1] in (["systemd-run"], ["zfs"]) or c[:3] == ["ip", "tuntap", "add"] for c in run.calls)


def test_up_with_a_leftover_tap_replaces_it(fc, run):
    run.taps.add("fctap5")
    fc_vm.main(["up", "5", "--golden", "g1"], fc)
    assert run.calls.index(["ip", "link", "del", "fctap5"]) < run.calls.index(
        ["ip", "tuntap", "add", "dev", "fctap5", "mode", "tap", "user", "20005", "group", "20005"])


def test_down_keeps_the_disk_unless_destroy(fc, run, capsys):
    fc_vm.main(["up", "5", "--golden", "g1"], fc)
    capsys.readouterr()
    assert fc_vm.main(["down", "5"], fc) == 0
    assert capsys.readouterr().out == "vm5 down\n"
    assert "data/fc/vm/vm5" in run.datasets and not run.taps and not run.units
    assert not os.path.exists(fc.jail_dir("vm5"))
    assert fc_vm.main(["down", "5", "--destroy"], fc) == 0
    assert capsys.readouterr().out == "vm5 disk destroyed\nvm5 down\n"
    assert "data/fc/vm/vm5" not in run.datasets


def test_list_and_ip_print_what_they_printed(fc, run, capsys):
    run.units.update({"fc-vm3": "running", "fc-vm1005": "running", "fc-vm12": "exited"})
    assert fc_vm.main(["list"], fc) == 0
    assert capsys.readouterr().out == "vm1005 10.200.133.2 running\nvm12 10.200.0.22 exited\nvm3 10.200.0.13 running\n"
    assert fc_vm.main(["ip", "400"], fc) == 0 and capsys.readouterr().out == "10.200.2.10\n"
    assert fc_vm.main(["ip", "1127"], fc) == 0 and capsys.readouterr().out == "10.200.255.2\n"


def test_refusals_exit_2(fc, run, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(fc_vm, "GOLDEN_DEFAULT_FILE", str(tmp_path / "none"))
    assert fc_vm.main(["up", "5"], fc) == 2
    assert "no golden image" in capsys.readouterr().err
    assert fc_vm.main(["up", "5", "--nope"], fc) == 2
    assert capsys.readouterr().err == "bad arg --nope\n"
    assert fc_vm.main(["frob"], fc) == 2
    assert run.calls == []


def test_a_failed_command_exits_1_with_its_error(fc, run, capsys):
    assert fc_vm.main(["up", "5", "--golden", "missing"], fc) == 1
    assert "zfs clone data/fc/golden/missing@base" in capsys.readouterr().err
