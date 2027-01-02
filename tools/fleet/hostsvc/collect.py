"""Cruft collectors: one per kind of space a host accumulates, each with a
written rule and a tier (auto-tvqio; plan "Host utilization + reclaim" 3b,
inventory /api/session/auto-1106-230404/output/cruft-inventory.md).

- **safe**: nothing can use it again. Collected on its own: when the host
  service starts (so after every software update), every COLLECT_INTERVAL_S,
  at the end of every golden refresh (success or failure) and at the end of
  every software update (success or failure).
- **standard**: something could use it again, at a known cost (a rebuild).
  Collected only by the reclaim action (auto-gpenb), after its preview.
- **aggressive**: the same, at a higher cost. Reclaim action only.

:meth:`Collectors.plan` is the preview (what would go, its size, why);
:meth:`Collectors.run` collects a tier and records what it freed per rule in
``collect.json`` beside the other host state (its last RUNS_KEPT runs; the
history in Settings is auto-c6byu). Nothing is destroyed that anything
depends on: an image whose @base has a clone stays, whatever its rule.

Golden images are built under fc-golden-builder's and fc-testnode's lock
(/opt/firecracker/golden.lock): the image collectors take it without waiting
and skip, recorded, while a build holds it, so a builder or test-node image
being made is never taken for an unused one.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import logging
import os
import re
import time
from dataclasses import dataclass
from datetime import datetime

from tools.fleet.hostsvc.usage import GOLDEN, docker_bytes
from tools.fleet.hostsvc.vmlife import HOST

logger = logging.getLogger(__name__)

TIERS = ("safe", "standard", "aggressive")
STATE_DIR = "/var/lib/autonomy-hostsvc"
STATE = "collect.json"
#: One run at a time on a host: the service's, a refresh's and an update's
#: runs are separate processes, and each rewrites collect.json.
RUN_LOCK = "collect.lock"
RUNS_KEPT = 50
GOLDEN_LOCK = "/opt/firecracker/golden.lock"
GOLDEN_STATE = "golden.json"
SOURCE_ROOT = "/opt/firecracker/src"
SOURCE_MARKER = "/opt/firecracker/SOURCE"
#: Safe collection on a schedule, beside the starts, refreshes and updates.
COLLECT_INTERVAL_S = 3600.0
#: An upload's bundle part older than this belongs to no upload in flight.
UPLOAD_STALE_S = 6 * 3600.0
_GENESIS = re.compile(r"^[0-9a-f]{64}$")
_VERSION = re.compile(r"^(?P<workspace>.+)-[0-9a-f]{12}$")
#: Images the session builder is made from (fc-golden-builder's BASES): never
#: removed, or the next update builds a new builder and every workspace image.
#: What marks an image as made for this installation (docker_own_dangling):
#: build.sh's label, which every workspace image built on those has too, and
#: Compose's on what it builds here; else the name it was fetched under.
OWN_LABELS = ("autonomy.built-from", "com.docker.compose.project=autonomy")
OWN_IMAGES = ("autonomy-node", "autonomy-service-gateway", "autonomy-session", "autonomy-session-platform",
              "autonomy-session-dind", "autonomy-host-terminal")
#: How long such an image has to have been seen unused before it goes: until
#: then it may be what an update has just fetched, or a build has just made.
DANGLING_AGE_S = 24 * 3600.0
DANGLING_SEEN = "docker-dangling.json"
ROLLBACK_AGE_S = 3 * 86400
LATEST_ROLLBACK_AGE_S = 14 * 86400
_ROLLBACK_TAG = re.compile(r"(?P<current>.+)-pre-[0-9a-f]{7,40}")
DOCKER_KEEP = ("autonomy-session", "autonomy-session-platform", "autonomy-session-dind")


@dataclass(frozen=True)
class Rule:
    name: str
    tier: str
    kind: str          # the usage.py kind (or directory) whose space it frees
    rule: str          # what is cruft, written down
    cost: str          # what collecting it costs


RULES = (
    Rule("expired_builders", "safe", "builder_images",
         "A session builder other than the current one (the last successful golden refresh's), "
         "with no clone of its @base.",
         "None: workspace images are built only in the current builder."),
    Rule("expired_workspace_images", "safe", "workspace_images",
         "A workspace image version older than that workspace's newest, with no clone of its "
         "@base (no VM runs from it).",
         "None: new starts and resumes clone the newest version."),
    Rule("unused_drives", "safe", "drives",
         "A guest or platform drive that is neither the current one nor named by a VM's record.",
         "None: a VM start makes the drive it needs."),
    Rule("orphaned_builds", "safe", "run",
         "A build VM and its disk whose build lock no process holds (its driver died).",
         "None: the next golden refresh builds it again."),
    Rule("docker_own_dangling", "safe", "docker",
         "An untagged image made for this installation that no container has used for "
         f"{int(DANGLING_AGE_S // 3600)} h, except those of the installed release and of the one "
         "before it. Nothing else of the Docker it shares with the computer's owner; "
         "an untagged image that somebody built on one of ours counts as ours.",
         "None: nothing names it."),
    Rule("docker_old_rollbacks", "safe", "docker",
         "An unused rollback tag on a managed image, three days after replacement "
         "or fourteen days for the latest rollback.",
         "Expired rollback tags are removed."),
    Rule("interrupted_uploads", "safe", "spools",
         f"A session bundle upload part older than {int(UPLOAD_STALE_S // 3600)} h (no upload "
         "lasts that long).",
         "None."),
    Rule("old_source_trees", "safe", "source_trees",
         "A tree under /opt/firecracker/src other than the installed commit's (SOURCE); "
         "software updates install from the checkout.",
         "None."),
    Rule("dead_records", "safe", "records",
         "A stopped session's record whose kept disk no longer exists (it can never resume), "
         "and an operation answer older than its 24 h replay window.",
         "None."),
    Rule("unused_node_images", "standard", "node_images",
         "A test-node image (node-*) with no clone of its @base: no test node runs from it.",
         "A test node of that commit or release builds it again (minutes)."),
    Rule("unused_workspace_images", "standard", "workspace_images",
         "Every version of a workspace this host no longer serves (its organization's recipes "
         "here do not name it, or it predates per-organization images), with no clone.",
         "A session of that workspace builds its image again before it starts."),
    Rule("docker_build_cache", "standard", "docker",
         "All of host Docker's build cache no build is using.",
         "The next image builds run without cache (slower)."),
    Rule("docker_unused_images", "aggressive", "docker",
         "Every host Docker image no container uses, except the session builder's base images.",
         "The next software update rebuilds the images it needs."),
)
RULES_BY_NAME = {r.name: r for r in RULES}


class Collectors:
    """The collectors of one host. *life* runs commands (zfs on the host;
    ``HOST`` + argv through its mount namespace) and knows the VMs;
    *served* returns the organizations whose workspaces this host serves,
    *recipes(genesis)* their ``[(workspace, recipe)]``; *sessions_dir* is
    the session service's state (records, op answers, bundle parts)."""

    def __init__(self, life, *, state_dir: str = STATE_DIR, sessions_dir: str | None = None,
                 served=None, recipes=None, golden_lock: str = GOLDEN_LOCK,
                 source_root: str = SOURCE_ROOT, source_marker: str = SOURCE_MARKER,
                 reap=None, clock=time.time, rules=None, prefix=None, record=None,
                 image_store=None, keep_images=None, owns_rollback=None):
        """*rules*: the names of the rules this machine has (all by default; a
        dashboard node has only Docker's, node_collect.py). *prefix*: how a
        command reaches the machine's own namespace (HOST, nsenter, from the
        host service's container; nothing where the process already runs
        there). *record(run)*: where a run is kept (collect.json by default).
        *image_store()*: a context that says whether Docker's images may be
        cleaned now, and holds back the builds meanwhile. *keep_images()*:
        the digests of images that stay whatever else holds. *owns_rollback(repo)*:
        whether the node manages this repository's rollback tags."""
        self.life, self.state_dir, self.clock = life, state_dir, clock
        self.rules = tuple(r for r in RULES if rules is None or r.name in rules)
        self.prefix = list(HOST if prefix is None else prefix)
        self.record = record
        self.image_store = image_store or (lambda: contextlib.nullcontext(True))
        self.keep_images = keep_images or frozenset
        self.owns_rollback = owns_rollback
        self.sessions_dir = sessions_dir or os.path.join(state_dir, "sessions")
        if served is None or recipes is None:
            from tools.fleet.hostsvc import golden_refresh
            from tools.fleet.hostsvc.fleet_runtime import FLEET_ORGS_DIR

            served = served or (lambda: golden_refresh.served_orgs(FLEET_ORGS_DIR))
            recipes = recipes or golden_refresh._org_recipes
        self.served, self.recipes = served, recipes
        self.golden_lock, self.source_root, self.source_marker = golden_lock, source_root, source_marker
        self.reap = reap

    # ---- the preview -----------------------------------------------------
    def plan(self, tiers=("safe",), org: str | None = None) -> list[dict]:
        """What collecting *tiers* would take: ``[{rule, tier, kind, target,
        bytes, why}]`` (*bytes* None where only the run can tell). With *org*
        (a genesis id), only the host's own items and that organization's:
        another organization's workspace images are neither shown nor taken."""
        snaps = self._snapshots()
        used = self._used()
        out = []
        for rule in self.rules:
            if rule.tier not in tiers:
                continue
            try:
                items = getattr(self, f"_plan_{rule.name}")(snaps, used)
            except Exception as exc:          # one collector's failure is its own
                logger.warning("collect: planning %s failed: %s", rule.name, exc)
                items = [{"target": None, "bytes": None, "why": f"plan failed: {exc}", "error": True}]
            out += [{"rule": rule.name, "tier": rule.tier, "kind": rule.kind, **i} for i in items]
        if org is not None:
            out = [i for i in out if _owner_org(i.get("target")) in (None, org)]
        return out

    # ---- collecting ------------------------------------------------------
    def run(self, tiers=("safe",), *, trigger: str = "schedule", org: str | None = None) -> dict:
        """Collect *tiers*; the run's record, also appended to collect.json:
        ``{at, trigger, tiers, freed: {rule: bytes}, items, skipped, errors}``."""
        os.makedirs(self.state_dir, exist_ok=True)
        with open(os.path.join(self.state_dir, RUN_LOCK), "a") as run_lock:
            fcntl.flock(run_lock, fcntl.LOCK_EX)
            return self._run(tiers, trigger, org)

    def _run(self, tiers, trigger: str, org: str | None) -> dict:
        record = {"at": self.clock(), "trigger": trigger, "tiers": list(tiers), "org": org, "freed": {},
                  "items": [], "skipped": [], "errors": []}
        with self._golden_lock() as (golden_held, golden_why), self.image_store() as images_free:
            for item in self.plan(tiers, org):
                rule = item["rule"]
                if item.get("error"):
                    record["errors"].append({"rule": rule, "detail": item["why"]})
                    continue
                if item["kind"] in ("builder_images", "workspace_images", "node_images") \
                        and not golden_held:
                    record["skipped"].append({"rule": rule, "target": item["target"],
                                              "why": golden_why})
                    continue
                if item["kind"] == "docker" and not images_free:
                    record["skipped"].append({"rule": rule, "target": item["target"],
                                              "why": "an image is being built"})
                    continue
                try:
                    freed = self._apply(item)
                except Exception as exc:
                    record["errors"].append({"rule": rule, "target": item["target"],
                                             "detail": f"{type(exc).__name__}: {exc}"})
                    continue
                if freed is None:
                    continue
                record["freed"][rule] = record["freed"].get(rule, 0) + freed
                record["items"].append({"rule": rule, "target": item["target"], "bytes": freed})
        record["finished_at"] = self.clock()
        (self.record or self._record)(record)
        return record

    def status(self) -> dict:
        """collect.json: the rules and the last runs."""
        state = self._read()
        return {"rules": [r.__dict__ for r in self.rules], "runs": state.get("runs", [])}

    # ---- the rules -------------------------------------------------------
    def _plan_expired_builders(self, snaps, used):
        golden = self._read_json(os.path.join(self.state_dir, GOLDEN_STATE)) or {}
        current = golden.get("builder") or (golden.get("base") or {}).get("builder")
        if not current:
            return []                        # no successful refresh yet: nothing is known expired
        return [self._image(name, used, f"superseded by {current}")
                for name, snap in sorted(snaps.items())
                if name.startswith("session-builder-") and name != current and not snap["clones"]]

    def _plan_expired_workspace_images(self, snaps, used):
        newest: dict[tuple, tuple] = {}
        for name, snap in snaps.items():
            key = _workspace_of(name)
            if key is not None and (key not in newest or snap["creation"] > newest[key][1]):
                newest[key] = (name, snap["creation"])
        return [self._image(name, used, f"older than {newest[key][0]}")
                for name, snap in sorted(snaps.items())
                if (key := _workspace_of(name)) is not None and name != newest[key][0]
                and not snap["clones"]]

    def _plan_unused_drives(self, snaps, used):
        keep = {self.life.guest_drive_name(), self.life.platform_drive_name()}
        for rec in self.life.records():
            disks = rec.get("disks") or {}
            keep |= {disks.get("guest"), disks.get("platform")}
        return [{"target": ds, "bytes": size, "why": "no VM uses it", "action": ("zfs", ds)}
                for ds, size in sorted(used.items())
                if ds.startswith(("data/fc/guest/", "data/fc/platform/")) and ds.count("/") == 3
                and ds not in keep and not ds.endswith(".building")]

    def _plan_orphaned_builds(self, snaps, used):
        # reap_orphans finds and stops them in one step; its result is the item.
        return [{"target": "build VMs no process drives", "bytes": None,
                 "why": "their build lock is free", "action": ("reap",)}]

    def _plan_docker_own_dangling(self, snaps, used):
        def untagged(*more):
            return [line.split("\t") for line in self._docker(
                "image", "ls", "--no-trunc", "--filter", "dangling=true", *more,
                "--format", "{{.ID}}\t{{.Repository}}\t{{.Size}}").splitlines() if line.count("\t") == 2]

        own = {image: size for label in OWN_LABELS for image, _repo, size in untagged("--filter", f"label={label}")}
        own.update((image, size) for image, repo, size in untagged() if repo.rsplit("/", 1)[-1] in OWN_IMAGES)
        containers = self._docker("ps", "-aq").split() if own else []
        inuse = set(self._docker("inspect", "--format", "{{.Image}}", *containers).split()) if containers else set()
        kept = set(self.keep_images()) if own else set()
        looked = self._docker("image", "inspect", "--format", "{{.Id}}\t{{join .RepoDigests \" \"}}", *sorted(own)) if own else ""
        idle = {}
        for line in looked.splitlines():
            image, _, digests = line.partition("\t")
            if image in own and image not in inuse \
                    and not kept & {image, *(d.rpartition("@")[2] for d in digests.split())}:
                idle[image] = own[image]
        path, now = os.path.join(self.state_dir, DANGLING_SEEN), self.clock()
        before = self._read_json(path) or {}
        seen = {image: min(before.get(image, now), now) for image in idle}
        if seen != before:
            os.makedirs(self.state_dir, exist_ok=True)
            with open(path + ".tmp", "w") as f:
                json.dump(seen, f)
            os.replace(path + ".tmp", path)
        out = []
        for image, size in sorted(idle.items()):
            if now - seen[image] >= DANGLING_AGE_S:
                try:
                    size = docker_bytes(size)
                except ValueError:
                    size = None
                out.append({"target": f"docker image {image}", "bytes": size, "why": "untagged, no container uses it",
                            "action": ("docker", ["image", "rm", image])})
        return out

    def _docker(self, *args) -> str:
        r = self.life.run(self.prefix + ["docker", *args], check=False)
        if r.returncode != 0:
            raise RuntimeError((r.stderr or "").strip() or f"docker {args[0]} rc={r.returncode}")
        return r.stdout or ""

    def _plan_docker_old_rollbacks(self, snaps, used):
        if self.owns_rollback is None:
            return []
        references = {}
        for line in self._docker("image", "ls", "--no-trunc", "--format",
                                 "{{.Repository}}\t{{.Tag}}\t{{.ID}}").splitlines():
            repo, tag, image = line.split("\t")
            references[repo, tag] = image
        groups = {}
        for (repo, tag), image in references.items():
            rollback = _ROLLBACK_TAG.fullmatch(tag)
            if not rollback:
                continue
            current = rollback["current"]
            if current != "local" and (repo, current) in references and self.owns_rollback(repo):
                groups.setdefault((repo, current), []).append((tag, image))
        if not groups:
            return []
        images = {image for tags in groups.values() for _tag, image in tags}
        images.update(references[key] for key in groups)
        inspected = self._docker("image", "inspect", "--format",
                                 '{{.Id}}\t{{.Created}}\t{{join .RepoDigests " "}}', *sorted(images))
        kept = set(self.keep_images())
        created, protected = {}, set()
        for line in inspected.splitlines():
            image, at, digests = line.split("\t")
            created[image] = datetime.fromisoformat(at).timestamp()
            if kept & {image, *(digest.rpartition("@")[2] for digest in digests.split())}:
                protected.add(image)
        containers = self._docker("ps", "-aq").split()
        in_use = set(self._docker("inspect", "--format", "{{.Image}}", *containers).split()) if containers else set()
        now = self.clock()
        result = []
        for key, tags in groups.items():
            repo, _current = key
            current_at = created[references[key]]
            timeline = sorted({created[image] for _tag, image in tags if created[image] < current_at})
            successor = dict(zip(timeline, [*timeline[1:], current_at]))
            for tag, image in tags:
                replaced_at = successor.get(created[image])
                keep_for = LATEST_ROLLBACK_AGE_S if replaced_at == current_at else ROLLBACK_AGE_S
                if replaced_at is not None and now - replaced_at >= keep_for and image not in in_use | protected:
                    reference = f"{repo}:{tag}"
                    result.append({"target": reference, "bytes": None,
                                   "why": "older rollback tag, no container uses its image",
                                   "action": ("docker-rollback", reference, image)})
        return result

    def _plan_interrupted_uploads(self, snaps, used):
        root = os.path.join(self.sessions_dir, "bundle")
        now, out = self.clock(), []
        for name in _listdir(root):
            path = os.path.join(root, name)
            if name.endswith(".part"):
                st = os.stat(path)
                if now - st.st_mtime > UPLOAD_STALE_S:
                    out.append({"target": path, "bytes": st.st_size, "why": "an interrupted upload",
                                "action": ("unlink", path)})
        return out

    def _plan_old_source_trees(self, snaps, used):
        try:
            with open(self.source_marker) as f:
                installed = (f.read().split() or [""])[0]
        except FileNotFoundError:
            installed = ""
        out = []
        for name in _listdir(self.source_root):
            if installed and installed.startswith(name):
                continue
            path = os.path.join(self.source_root, name)
            out.append({"target": path, "bytes": self._du(path), "why": f"not the installed commit {installed or '(none recorded)'}",
                        "action": ("rm", path)})
        return out

    def _plan_dead_records(self, snaps, used):
        out = []
        records = os.path.join(self.sessions_dir, "session")
        for name in _listdir(records):
            path = os.path.join(records, name)
            record = self._read_json(path) or {}
            stopped = record.get("stopped") or {}
            kept = stopped.get("kept")
            if stopped and (not kept or kept not in used):
                out.append({"target": path, "bytes": os.path.getsize(path),
                            "why": "stopped, and its disk is gone", "action": ("unlink", path)})
        ops = os.path.join(self.sessions_dir, "ops")
        for name in _listdir(ops):
            path = os.path.join(ops, name)
            answer = self._read_json(path) or {}
            if self.clock() - answer.get("at", 0) > 24 * 3600:
                out.append({"target": path, "bytes": os.path.getsize(path),
                            "why": "past its replay window", "action": ("unlink", path)})
        return out

    def _plan_unused_node_images(self, snaps, used):
        return [self._image(name, used, "no test node runs from it")
                for name, snap in sorted(snaps.items())
                if name.startswith("node-") and "/" not in name and not snap["clones"]]

    def _plan_unused_workspace_images(self, snaps, used):
        served = {}
        for genesis in self.served():
            served[genesis] = {workspace for workspace, _recipe in self.recipes(genesis)}
        out = []
        if not served:
            # No organization read as served (none joined, or the read
            # failed): no organization's image is called unused.
            return [self._image(name, used, "predates per-organization images")
                    for name, snap in sorted(snaps.items())
                    if "/" not in name and not snap["clones"]
                    and not name.startswith(("session-builder-", "node-"))]
        for name, snap in sorted(snaps.items()):
            if snap["clones"] or name.startswith(("session-builder-", "node-")):
                continue
            key = _workspace_of(name)
            if key is None and "/" not in name:
                out.append(self._image(name, used, "predates per-organization images"))
            elif key is not None and key[1] not in served.get(key[0], set()):
                out.append(self._image(name, used, "this host no longer serves its workspace"))
        return out

    def _plan_docker_build_cache(self, snaps, used):
        return [{"target": "docker build cache", "bytes": self._docker_reclaimable("Build Cache"),
                 "why": "no build is using it", "action": ("docker", ["builder", "prune", "-a", "-f"])}]

    def _plan_docker_unused_images(self, snaps, used):
        r = self.life.run(self.prefix + ["docker", "image", "ls", "--format",
                                  "{{.Repository}}\t{{.ID}}\t{{.Size}}"], check=False)
        inuse = set(self.life.run(self.prefix + ["docker", "ps", "-a", "--format", "{{.Image}}"],
                                  check=False).stdout.split())
        sizes: dict[str, int | None] = {}
        for line in r.stdout.splitlines():
            repo, image_id, size = (line.split("\t") + ["", ""])[:3]
            if repo in DOCKER_KEEP or repo in inuse or image_id in inuse:
                continue
            try:
                sizes[image_id] = docker_bytes(size)
            except ValueError:
                sizes[image_id] = None
        # An image's size counts the layers it shares: what removing it frees
        # is at most that.
        return [{"target": f"docker image {i}", "bytes": sizes[i], "why": "no container uses it",
                 "action": ("docker", ["image", "rm", i])} for i in sorted(sizes)]

    # ---- helpers ---------------------------------------------------------
    def _image(self, name: str, used: dict, why: str) -> dict:
        ds = f"{GOLDEN}/{name}"
        return {"target": ds, "bytes": used.get(ds), "why": why, "action": ("zfs-r", ds)}

    def _apply(self, item: dict) -> int | None:
        """Carry out one item; the bytes it freed (None: nothing went)."""
        action = item["action"]
        if action[0] in ("zfs", "zfs-r"):
            argv = ["zfs", "destroy", *(["-r"] if action[0] == "zfs-r" else []), action[1]]
            r = self.life.run(argv, check=False)
            if r.returncode != 0:
                raise RuntimeError((r.stderr or "").strip() or f"zfs destroy rc={r.returncode}")
            return item["bytes"] or 0
        if action[0] == "docker-rollback":
            _, reference, image = action
            if self._docker("image", "inspect", "--format", "{{.Id}}", reference).strip() != image:
                return None
            if self._docker("ps", "-aq", "--filter", f"ancestor={image}").strip():
                return None
            self._docker("image", "rm", "--no-prune", reference)
            return 0  # The image size includes shared layers. Docker gives no reclaimed byte count.
        if action[0] == "docker":
            r = self.life.run(self.prefix + ["docker", *action[1]], check=False)
            if r.returncode != 0:
                raise RuntimeError((r.stderr or "").strip() or f"docker rc={r.returncode}")
            # image/volume prune say "Total reclaimed space: X", builder prune "Total: X".
            m = re.search(r"Total(?: reclaimed space)?:\s*(\S+)", r.stdout or "")
            return docker_bytes(m.group(1)) if m else (item["bytes"] or 0)
        if action[0] == "rm":
            r = self.life.run(self.prefix + ["rm", "-rf", "--one-file-system", action[1]], check=False)
            if r.returncode != 0:
                raise RuntimeError((r.stderr or "").strip() or f"rm rc={r.returncode}")
            return item["bytes"] or 0
        if action[0] == "unlink":
            try:
                os.unlink(action[1])
            except FileNotFoundError:
                return None                  # gone since the plan: nothing freed here
            return item["bytes"] or 0
        if action[0] == "reap":
            if self.reap is None:
                return None
            reaped = self.reap()
            return 0 if reaped else None
        raise ValueError(f"unknown action {action[0]}")

    def _snapshots(self) -> dict[str, dict]:
        """``{name under GOLDEN: {creation, clones}}`` of every golden @base."""
        try:
            r = self.life.run(["zfs", "list", "-Hp", "-t", "snapshot", "-o", "name,creation,clones",
                               "-r", GOLDEN], check=False)
        except OSError:
            return {}                            # no ZFS on this machine
        out = {}
        for line in r.stdout.splitlines():
            name, creation, clones = (line.split("\t") + ["", ""])[:3]
            if not name.endswith("@base") or not name.startswith(GOLDEN + "/"):
                continue
            out[name[len(GOLDEN) + 1:-len("@base")]] = {
                "creation": int(creation) if creation.isdigit() else 0,
                "clones": [c for c in clones.split(",") if c and c != "-"]}
        return out

    def _used(self) -> dict[str, int]:
        try:
            r = self.life.run(["zfs", "list", "-Hp", "-o", "name,used", "-r", "data/fc"], check=False)
        except OSError:
            return {}
        out = {}
        for line in r.stdout.splitlines():
            name, _, size = line.partition("\t")
            if size.strip().isdigit():
                out[name] = int(size)
        return out

    def _du(self, path: str) -> int | None:
        r = self.life.run(self.prefix + ["du", "-sb", path], check=False)
        first = r.stdout.split()
        return int(first[0]) if r.returncode == 0 and first and first[0].isdigit() else None

    def _docker_reclaimable(self, kind: str) -> int | None:
        r = self.life.run(self.prefix + ["docker", "system", "df", "--format", "{{.Type}}\t{{.Reclaimable}}"],
                          check=False)
        for line in r.stdout.splitlines():
            name, _, reclaimable = line.partition("\t")
            if name == kind:
                return docker_bytes(reclaimable)
        return None

    def _golden_lock(self):
        """Hold the golden lock without waiting, as ``(held, why not)``. It is
        opened read-only: the host service container mounts /opt/firecracker
        read-only, and a shared lock file needs no write to be locked."""
        collectors = self

        class Held:
            def __enter__(self):
                self.f = None
                try:
                    self.f = open(collectors.golden_lock)
                except FileNotFoundError:
                    return True, None        # nothing has ever built here
                except OSError as exc:
                    return False, f"the golden lock cannot be opened: {exc}"
                try:
                    fcntl.flock(self.f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    return False, "a build holds the golden lock"
                return True, None

            def __exit__(self, *exc):
                if self.f is not None:
                    self.f.close()        # releases the lock
                return False

        return Held()

    def _read(self) -> dict:
        return self._read_json(os.path.join(self.state_dir, STATE)) or {}

    def _record(self, record: dict) -> None:
        state = self._read()
        state["runs"] = (state.get("runs", []) + [record])[-RUNS_KEPT:]
        path = os.path.join(self.state_dir, STATE)
        tmp = f"{path}.{os.getpid()}.tmp"
        with open(tmp, "w") as f:
            json.dump(state, f)
        os.replace(tmp, path)

    @staticmethod
    def _read_json(path: str):
        try:
            with open(path) as f:
                return json.load(f)
        except (FileNotFoundError, ValueError):
            return None


def _owner_org(target) -> str | None:
    """The organization an item belongs to (a per-organization workspace
    image's genesis), None for the host's own."""
    parts = str(target or "").split("/")
    if len(parts) >= 5 and "/".join(parts[:3]) == GOLDEN and _GENESIS.match(parts[3]):
        return parts[3]
    return None


def _workspace_of(name: str) -> tuple[str, str] | None:
    """``(genesis, workspace)`` of a per-organization workspace image version
    (``<genesis>/<workspace>-<inputs12>``), else None."""
    genesis, _, rest = name.partition("/")
    m = _VERSION.match(rest) if _GENESIS.match(genesis) else None
    return (genesis, m.group("workspace")) if m else None


def _listdir(path: str) -> list[str]:
    try:
        return sorted(os.listdir(path))
    except FileNotFoundError:
        return []
