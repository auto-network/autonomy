"""Launch one microVM session on one host (bead auto-is2mz, C1's member-
dashboard side; design graph://11b8d0f1-4b0 §3.4, §10.1, §10.4).

D2's placement (``_create_microvm_session``) orders the Firecracker hosts
that admit the chosen machine type and calls :func:`launch_on_host` once per
host until one accepts. One attempt:

1. the sign-ins are chosen (``choose_launch_signins``) and opened
   (``open_launch_signins``), as a container launch opens them: one that
   will not open refuses the launch here; the opened ones, with each
   resolved credential env value, are held in memory for D4's delivery
   (:func:`take_launch_secrets`);
2. the launch is prepared exactly as a container launch is
   (``prepare_launch``, the same workspace inputs the lifecycle worker
   passes) and packed into the launch bundle (``agents.launch_bundle``);
3. a launch grant naming that host is signed with the organization's
   serving key (``tools.network.session_grant``);
4. ``POST /api/session/create`` goes to the host as a multipart body
   (note v11 §10.1): a ``launch`` part, the create JSON with ``grant`` and
   ``bundle_sha256``, and a ``bundle`` part, the tar; a reply lost on the way is asked
   again once with the same operation id and the SAME grant, so the host's
   idempotency returns the VM that holds it (P9);
5. before the call, the session's record is written here: its row, its
   account selection, and its placement (backend, host, grant_id), which
   the session relay (D3) and the runtime-route forwarding (D1) read, so a
   VM that boots before the reply arrives is already recognised.

The reply is returned as ``remote_api.call_json`` gives it, so the caller
reads ``refusal``, ``check`` and the measured values of a refusal.
"""

from __future__ import annotations

import asyncio
import json
import os
import logging
import secrets
import tempfile
import threading
import time
import uuid
from datetime import datetime, timezone

from agents import machine_reach
from tools.data_paths import write_in_run_dir

logger = logging.getLogger(__name__)

#: Disk sizes for milestone 1 (§3.4's example; no requirement names others).
SESSION_GIB = 16
SCRATCH_GIB = 64
#: Refusals after which the far side may have acted and only the reply was
#: lost: asked once more with the same operation id and grant.
LOST_REPLY = ("reply-timeout", "handshake-timeout", "reply-lost")
#: The lost replies after which a create is sent again: the pair never
#: opened (handshake-timeout), or the connection carrying it was lost
#: (reply-lost), so the first request is not still running. A reply-timeout
#: is not one of them: its request may still be uploading (auto-rmwim).
NOT_DELIVERED = ("handshake-timeout", "reply-lost")
#: The host's answer to a bodiless repeat for an operation it never had
#: (tools/fleet/hostsvc/session_api.OPERATION_UNKNOWN).
OPERATION_UNKNOWN = "operation-unknown"

NOT_SERVING = "org-not-serving"
SIGNIN_UNAVAILABLE = "signin-unavailable"
REPO_REFUSED = "repo-bundle-refused"
UNKNOWN_PROJECT = "unknown-project"
LAUNCH_REFUSED = "launch-refused"


def _refused(status: int, code: str, detail: str) -> tuple[int, dict, dict]:
    """A refusal made here, before any host: ``at: local`` tells the
    placement loop it would repeat on every host, so it stops."""
    return status, {"error": detail, "refusal": code, "at": "local"}, {"v": 1, "ok": True}


def _where(host_machine_pub: str, org: str | None = None, launched_by: str = "local") -> dict:
    """The session's machine context (server._session_machine_context's
    shape): this dashboard's machine, which launched it (the
    operator's rule, auto-2otuh), and the host, by the label organization *org* gave it,
    only as one line of information (none for a host without a label)."""
    from tools.dashboard import fleet_machines, server, session_presence

    local = session_presence.local_machine()
    pub = local.machine_pub if local else ""
    label = fleet_machines.label_for(pub) if pub else ""
    where = {
        "machine": label,
        "machine_pub": pub,
        "home_machine": label,
        "home_machine_pub": pub,
        "launched_by": launched_by,
        "remote": False,
    }
    host = host_name(host_machine_pub, org)
    if host:
        where["placement"] = server.vm_placement(host)
    return where


def host_name(host_machine_pub: str, org: str | None = None) -> str | None:
    """The host by the label organization *org* gave it, or None when it has
    none: the placement, kept apart from the machine context, which names the
    launching dashboard."""
    from tools.dashboard import fleet_machines

    return fleet_machines.host_label(org, host_machine_pub)


def _run_dir(name: str):
    """The session's run directory here, where its transcript copy lands
    (C3): one per session, reused when a placement tries another host."""
    from tools.dashboard import server

    from tools.dashboard.session_monitor import current_run_dir

    base = server.DATA_ROOT / "agent-runs"
    existing = current_run_dir(base, name)
    if existing is not None:
        return existing
    ts = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    path = base / f"{name}-{ts}"
    path.mkdir(parents=True, exist_ok=True)
    return path


class RepoRefused(Exception):
    """The workspace's repositories could not be bundled (E1): a refusal of
    the launch itself, made before any host is tried."""


def _add_repository(project: str, *, session: str, org: str | None,
                    host_folders: dict | None = None, resume: bool = False):
    """E1's hook (``microvm_launch_repo.add_base_bundle``); its refusals
    become :class:`RepoRefused`."""
    from tools.dashboard import microvm_launch_repo

    def add(tar):
        try:
            return microvm_launch_repo.add_base_bundle(tar, project, session=session, org=org,
                                                       host_folders=host_folders, resume=resume)
        except KeyError as exc:
            raise RepoRefused(f"unknown workspace {exc}") from exc
        except Exception as exc:
            if type(exc).__name__ == "RepoBundleError":
                raise RepoRefused(str(exc)) from exc
            raise

    return add


def build_bundle(proj, launch: dict, choice: dict, where: dict,
                 host_folders: dict | None = None, resume: bool = False):
    """``(bundle file, sha256, prep)`` for *launch* of workspace *proj*
    (the bundle in an anonymous temporary file, which the caller closes),
    from the workspace inputs the lifecycle worker's start passes to
    launch_session (server._run_project_session_start), less what a VM
    gets otherwise (the worktree: E1's bundle). ``launch["archive"]``: a
    resume booted only to be archived (auto-gpenb). Blocking."""
    from agents import launch_bundle, session_launcher, workspace_settings
    from agents.primer_renderer import render_workspace_primer
    from tools.dashboard import server
    from tools.dashboard.plugins.getting_started.first import is_first

    name = launch["session"]
    harness = launch.get("harness") or proj.harness or "claude"
    meta: dict = {"tmux_session": name, "project": proj.id, "org": proj.graph_project}
    if proj.default_tags:
        meta["graph_tags"] = list(proj.default_tags)
    extra_env: dict[str, str] = dict(proj.env) if proj.env else {}
    server._apply_env_from_host(proj.env_from_host, extra_env,
                                context=f"workspace {proj.id}")
    extra_env.update(server._machine_env(where))
    run_dir = _run_dir(name)
    primer_path = write_in_run_dir(run_dir, ".claude_md", render_workspace_primer(
        proj, where=where, microvm=True, first_session=is_first(proj.id, name)))
    startup_script = workspace_settings.materialize_startup_script(proj, run_dir)
    launch_message = None
    if server._first_message_at_launch(harness):
        launch_message, _ = server._render_worker_first_message(
            tmux_name=name, proj=proj, primer_url=launch.get("primer"),
            primer_text=launch.get("primer_text"))
    prep = session_launcher.prepare_launch(
        session_type="terminal", name=name, prompt=None, detach=False,
        image=proj.image, initial_message=launch_message, mounts=None,
        metadata=meta, harness=harness,
        model=launch.get("model") or proj.model or None,
        account_id=choice.get("account_id"), extra_env=extra_env or None,
        output_dir=str(run_dir), global_claude_md=primer_path,
        startup_script=startup_script, needs_nested_docker=proj.needs_nested_docker,
        runtime=proj.session_runtime, working_dir=proj.working_dir or "/workspace/repo",
        capabilities=proj.capabilities, vault_links=getattr(proj, "vault_links", ()),
        credential_group=getattr(proj, "audience", None),
        github_repos=session_launcher.fetch_origin_repos(
            getattr(proj, "repos", ()), getattr(proj, "graph_project", None)),
        github_alias_hosts=tuple({
            r.host for r in getattr(proj, "repos", ())
            if server.github_host(r.host or "") and r.host.lower() != "github.com"}),
        signin_choice=choice,
        # A resume or retry continues the harness's own transcript, which is
        # on the kept session disk, as a container resume does (E4).
        resume_uuid=launch.get("resume_uuid") or None,
        host_env_names=frozenset(n for n in (proj.env_from_host or ())
                                 if n in extra_env),
    )
    if prep is None:
        raise RuntimeError(f"the launch of {proj.id} could not be prepared")
    # Its Docker and its rights are the VM's own. What it can get of this
    # machine is what is packed for it.
    machine_reach.require(proj, ["docker", "run", proj.image], prep.plan.specs())
    bundle = tempfile.TemporaryFile(prefix="microvm-launch-")
    try:
        sha = launch_bundle.build(prep, bundle, session_type="terminal", name=name,
                                  graph_tags=meta.get("graph_tags"),
                                  add_repository=_add_repository(
                                      proj.id, session=name, org=proj.graph_project,
                                      host_folders=host_folders, resume=resume),
                                  archive=launch.get("archive") is True)
    except BaseException:
        bundle.close()
        raise
    return bundle, sha, prep


def folder_plan(proj) -> list[dict]:
    """The create's ``folders`` (auto-xdfmq; graph://e76eed17-f80 §8.2): one
    ``{org, folder_id, path, working_path}`` per shared_folder mount the
    workspace declares, in container_path order, *org* the organization's
    genesis id (the host's folder copies are keyed by it). The host attaches
    each folder's current image (or an empty placeholder) as a read-only
    drive and mounts it at *path* before the bundle is applied; the
    working path is where a lease holder's writable copy appears, as in a
    container (shared_folders.paths.working_container_path). The mirror of
    each of the workspace's repositories its organization keeps (a shared
    folder with ``git_mirror``) is attached too, read-only at its mirror path,
    with no mount row of the workspace's (operator, 2026-11-30). Empty when
    there are none."""
    from tools.dashboard import member_message_client
    from tools.dashboard.microvm_launch_repo import workspace_mirrors
    from tools.network.shared_folders.paths import working_container_path

    mounts = sorted((m.payload.container_path, m.payload.shared_folder)
                    for m in proj.mounts.values() if m.payload.shared_folder)
    mounted = {folder for _path, folder in mounts}
    mounts = sorted(mounts + [(path, folder) for folder, path in workspace_mirrors(proj).values()
                              if folder not in mounted])
    if not mounts:
        return []
    genesis = member_message_client.genesis_of(proj.graph_project)
    if not genesis:
        raise RuntimeError(f"no genesis known for {proj.graph_project}: its shared folders "
                           "cannot be named")
    return [{"org": genesis, "folder_id": folder, "path": path,
             "working_path": working_container_path(path)} for path, folder in mounts]


#: The bundle crosses in pieces of this size (the peer layer bounds each
#: chunk of a streamed request body itself).
BUNDLE_PIECE_BYTES = 1024 * 1024
#: How often a launch asks its host how much of the bundle has arrived, and
#: publishes it (auto-d5d6g).
UPLOAD_PROGRESS_S = 1.0


def multipart(launch_doc: dict, bundle, boundary: str | None = None):
    """``(content type, pieces)`` of the create body (note v11 §10.1): a
    multipart form whose ``launch`` part is the create JSON (with the grant
    and ``bundle_sha256``) and whose ``bundle`` part is the tar, streamed as
    it is, never base64. *bundle* is bytes or a seekable binary file, read
    from its start in pieces each time ``pieces()`` is iterated."""
    boundary = boundary or f"autonomy-launch-{secrets.token_hex(12)}"
    head = (f"--{boundary}\r\n"
            'Content-Disposition: form-data; name="launch"\r\n'
            "Content-Type: application/json\r\n\r\n").encode()
    head += json.dumps(launch_doc).encode() + b"\r\n"
    if bundle is None:
        # A repeat asks by operation only (auto-rmwim): the launch part, no bundle.
        only = head + f"--{boundary}--\r\n".encode()

        async def launch_only():
            yield only

        return f"multipart/form-data; boundary={boundary}", launch_only
    head += (f"--{boundary}\r\n"
             'Content-Disposition: form-data; name="bundle"; filename="launch-bundle.tar"\r\n'
             "Content-Type: application/x-tar\r\n\r\n").encode()
    tail = f"\r\n--{boundary}--\r\n".encode()

    async def pieces():
        yield head
        if isinstance(bundle, (bytes, bytearray)):
            for at in range(0, len(bundle), BUNDLE_PIECE_BYTES):
                yield bundle[at:at + BUNDLE_PIECE_BYTES]
        else:
            await asyncio.to_thread(bundle.seek, 0)
            while piece := await asyncio.to_thread(bundle.read, BUNDLE_PIECE_BYTES):
                yield piece
        yield tail

    return f"multipart/form-data; boundary={boundary}", pieces


class _UploadProgress:
    """The upload phase's progress, as the session's lifecycle shows it
    (auto-d5d6g): the bytes of the bundle the host has received and its size,
    the throughput and the time left, through the registry's phase_progress
    (SessionMonitor.update_phase, the path "Preparing workspace N/M" takes)."""

    def __init__(self, name: str, clock=time.monotonic):
        self.name, self.clock = name, clock
        self.started = clock()

    async def __call__(self, sent: int, total: int) -> None:
        now = self.clock()
        took = max(now - self.started, 1e-6)
        rate = sent / took
        eta = (total - sent) / rate if rate > 0 else None
        await self._publish({"upload": {"sent": sent, "total": total, "bytes_per_s": round(rate),
                                        "eta_s": None if eta is None else round(eta, 1)}})

    async def follow(self, target, name: str, total: int) -> None:
        """Publish what the host has received of the bundle, every
        UPLOAD_PROGRESS_S, until cancelled at the host's answer. The host's
        count (its /vm received_bytes), not the bytes handed to the network:
        those run hundreds of MB ahead through the hops' buffers (Home,
        2026-12-02: "100% at 745 MB" while the host had 293 MB)."""
        from urllib.parse import quote

        from tools.dashboard import remote_api

        while True:
            await asyncio.sleep(UPLOAD_PROGRESS_S)
            try:
                status, vm, _record = await remote_api.call_json(
                    target, "GET", f"/api/session/{quote(name, safe='')}/vm", timeout=10.0)
            except Exception:
                continue
            received = (vm or {}).get("received_bytes") if status == 200 else None
            if isinstance(received, int):
                await self(min(received, total), total)

    async def clear(self) -> None:
        await self._publish({})

    async def _publish(self, progress: dict) -> None:
        try:
            from tools.dashboard import server

            monitor = getattr(server, "session_monitor", None)
            if monitor is not None:
                await monitor.update_phase(self.name, progress=progress)
        except Exception:
            logger.debug("upload progress for %s not shown", self.name, exc_info=True)


def _size(bundle) -> int:
    """The bundle's size: bytes, or a seekable file (read again from its start)."""
    return len(bundle) if isinstance(bundle, (bytes, bytearray)) else bundle.seek(0, 2)


async def _create(target, launch_doc: dict, bundle):
    """``POST /api/session/create`` on the host with the multipart body:
    ``(status, data, record)`` as ``remote_api.call_json`` shapes it."""
    from tools.dashboard import remote_api

    content_type, pieces = multipart(launch_doc, bundle)
    record, reply = await remote_api.call(
        target, "POST", "/api/session/create", body=pieces(),
        headers={"content-type": content_type})
    if not record.get("ok") or reply is None:
        if reply is not None:
            await reply.cancel()
        if record.get("ok"):
            record = {"v": 1, "ok": False, "refusal": remote_api.REPLY_NOT_STREAMED,
                      "at": "peer"}
        return None, None, record
    out = bytearray()
    async for piece, _end in reply:
        out += piece
    try:
        data = json.loads(out) if out else None
    except ValueError:
        data = None
    return int((record.get("result") or {}).get("status") or 502), data, record


#: The secrets each launch opened, held in this process's memory only until
#: D4 has delivered them sealed (held_launch_secrets, then
#: discard_launch_secrets), or the row leaves LAUNCHING. A dashboard restart
#: loses them, as a container launch's undelivered sign-ins are lost.
_SECRETS: dict[str, dict[str, bytes]] = {}
_SECRETS_LOCK = threading.Lock()


def _hold(name: str, secrets_: dict[str, bytes]) -> None:
    with _SECRETS_LOCK:
        _SECRETS[name] = dict(secrets_)       # a later host attempt's hold wins


def take_launch_secrets(name: str) -> dict[str, bytes] | None:
    """The secrets *name*'s launch opened: the chosen account's sign-ins and
    an ``env.<NAME>`` file for each credential env binding that resolved,
    ``{filename: content}``, exactly what the VM's argv prefix waits for.
    Taken once (D4 at guest.ready); None when nothing is held."""
    with _SECRETS_LOCK:
        return _SECRETS.pop(name, None)


def held_launch_secrets(name: str) -> dict[str, bytes] | None:
    """What *name*'s launch holds, left held: D4 discards it only once a
    delivery succeeded, so a failed or missed one is tried again (the
    reconcile on reconnect, §10.1). None when nothing is held."""
    with _SECRETS_LOCK:
        held = _SECRETS.get(name)
        return None if held is None else dict(held)


def discard_launch_secrets(name: str) -> None:
    """Drop what *name*'s launch holds (no host took it); nothing when
    nothing is held."""
    with _SECRETS_LOCK:
        _SECRETS.pop(name, None)


async def _record(name: str, proj, harness: str, choice: dict, where: dict,
                  host: dict, grant: dict, operation_id: str,
                  credential_env: list) -> None:
    """The session's record before the create is sent; for a resume or retry
    (a row in ENDED or FAILED) register_pending is its entry into LAUNCHING
    through the transition authority."""
    from tools.dashboard import server
    from tools.dashboard.dao import dashboard_db

    await server.session_monitor.register_pending(
        name, session_type="container", project=proj.id, harness=harness)
    await asyncio.to_thread(
        dashboard_db.set_launch_provenance, name, launched_by=where["launched_by"],
        home_machine=where["home_machine_pub"], launch_op_id=operation_id)
    # The selection also names the credential env bindings that resolved at
    # preparation: exactly the env.<NAME> files the VM waits for, which D4
    # delivers sealed at guest.ready without deciding the set again.
    selection = {**(choice.get("selection") or {}), "credential_env": list(credential_env)}
    await asyncio.to_thread(dashboard_db.set_account_selection, name, selection)
    account = choice.get("account_id")
    if account:
        # Each start chooses anew: from here on its calls are this account's.
        from tools.dashboard.token_ledger import launch_time
        await asyncio.to_thread(dashboard_db.note_session_account, name, account, since=launch_time(selection))
    await asyncio.to_thread(
        dashboard_db.set_session_placement, name, backend=dashboard_db.BACKEND_MICROVM,
        # The host's own name: the placement, never the machine context
        # (which names this dashboard, auto-2otuh).
        host=await asyncio.to_thread(host_name, host["machine_pub"], proj.graph_project),
        host_machine_pub=host["machine_pub"],
        host_persona_pub=host["persona_pub"], grant_id=grant["grant_id"],
        session_disk_id=grant["disk"]["session_disk_id"], size=grant["size"])


async def launch_on_host(request, launch: dict, host: dict, size: dict,
                         resume: dict | None = None, host_folders: dict | None = None):
    """One launch attempt on the organization host *host* (``{org,
    persona_pub, machine_pub}``, fleet_machines.org_hosts; *machine_pub* its
    serving key), called in its organization: ``(status, data, record)``
    as ``remote_api.call_json`` returns it, or a refusal made here
    (``status`` set, ``data.refusal``) before anything reached the host.

    *launch*: ``{session, project, operation_id, harness?, model?, account?,
    primer?, primer_text?, resume_uuid?}``; *session* and *operation_id* are
    the caller's (one session name per launch, one operation id per host).
    *resume*: ``{resume_of, session_disk_id}`` for a resume or retry of a VM
    session (graph://c3bb7668-cbf task 1): the grant names the previous grant
    and the kept disk, so the host reattaches it. *host_folders*: the host's
    status ``folders`` (the folder versions whose image it holds), so a
    repository whose mirror it holds ships no bundle (auto-ge2s4)."""
    from agents import session_launcher, workspace_settings
    from tools.dashboard import org_sync_channels, remote_api
    from tools.network import session_grant

    name = launch["session"]
    host_machine_pub = host["machine_pub"]
    operation_id = launch.get("operation_id") or secrets.token_hex(16)
    try:
        proj = await asyncio.to_thread(lambda: workspace_settings.get_workspace(
            launch["project"], **({"org": launch["org"]} if launch.get("org") else {})))
    except KeyError:
        return _refused(400, UNKNOWN_PROJECT, f"unknown project {launch['project']!r}")
    harness = launch.get("harness") or proj.harness or "claude"
    # A capability secret file would travel in the bundle's plaintext
    # (register P4): refused by name, as a carried launch refuses it.
    refusals = session_launcher.secret_file_refusals(
        getattr(proj, "capabilities", ()), where="this dashboard into a VM bundle")
    if refusals:
        return _refused(409, LAUNCH_REFUSED, "; ".join(refusals))
    channel = await asyncio.to_thread(lambda: org_sync_channels.provider()().get(proj.graph_project))
    if channel is None:
        return _refused(503, NOT_SERVING,
                        f"this dashboard holds no serving key for {proj.graph_project}")
    # An organization-shared account (account_org) is opened and sealed as a
    # personal one is, from this machine's replica of that vault (auto-81ddf).
    account_org = launch.get("account_org")
    if launch.get("archive") is True:
        # An archive boot starts no harness (auto-gpenb): no sign-in to open.
        chosen = (None, [], None)
    else:
        chosen = await asyncio.to_thread(session_launcher.choose_launch_signins, harness,
                                         launch.get("account"), account_org)
    if isinstance(chosen, str):
        return _refused(409, LAUNCH_REFUSED, chosen)
    account_id, filenames, selection = chosen
    choice = {"account_id": account_id, "signins": list(filenames), "selection": selection}
    # The chosen account's sign-ins are opened here, as a container launch
    # opens them, and a launch whose sign-in will not open is refused before
    # any host is asked ("refusing to launch" when signins is None).
    payloads: dict[str, bytes] = {}
    if account_id and filenames:
        opened = await asyncio.to_thread(session_launcher.open_launch_signins, harness,
                                         account_id, account_org)
        if isinstance(opened, str):
            return _refused(409, SIGNIN_UNAVAILABLE, opened)
        payloads = opened
    where = await asyncio.to_thread(_where, host_machine_pub, proj.graph_project,
                                    launch.get("launched_by") or "local")
    bundle = None
    try:
        bundle, sha, prep = await asyncio.to_thread(build_bundle, proj, launch, choice, where,
                                                    host_folders, resume=resume is not None)
        grant = session_grant.build(
            channel.machine_key, channel.persona_cert, session=name,
            host_machine_pub=host_machine_pub, workspace=proj.id, image=proj.image,
            size=size, disk={"session_gib": SESSION_GIB,
                             "session_disk_id": (resume or {}).get("session_disk_id")
                             or str(uuid.uuid4()),
                             "scratch_gib": SCRATCH_GIB},
            resume_of=(resume or {}).get("resume_of"))
    except session_grant.GrantRefused as exc:
        bundle.close()
        return _refused(400, exc.code, exc.detail)
    except RepoRefused as exc:
        return _refused(409, REPO_REFUSED, str(exc))
    except Exception as exc:
        if bundle is not None:
            bundle.close()
        logger.warning("microvm launch %s: not prepared", name, exc_info=True)
        # A typed preparation refusal (launch_bundle.BundleError) keeps its code.
        return _refused(500, getattr(exc, "code", None) or LAUNCH_REFUSED,
                        str(exc) or type(exc).__name__)
    from agents.session_launcher import _carried_env_files

    try:
        body = {"session": name, "project": proj.id, "harness": harness,
                "model": launch.get("model"), "operation_id": operation_id, "size": size,
                "grant": grant, "bundle_sha256": sha}
        if launch.get("named"):
            # The operator pinned this host: it admits by the named rule.
            body["named"] = True
        folders = await asyncio.to_thread(folder_plan, proj)
        if folders:
            body["folders"] = folders
        from tools.dashboard import microvm_launch_repo

        if microvm_launch_repo.wants_platform(proj):
            # The host mounts its platform drive there (vmlife.platform_drive).
            body["platform"] = {"mount": microvm_launch_repo.PLATFORM_MOUNT}
        # The opened sign-ins, the workspace's vault links (vault.<entry>,
        # opened by the preparation), and each resolved credential env value
        # as its env.<NAME> file go to D4's guest.ready delivery in memory:
        # exactly the files launch.json's argv prefix waits for, nothing
        # opened or resolved again.
        credentials = {k: v for k, v, secret in (prep.env if prep is not None else []) if secret}
        _hold(name, {**payloads, **(getattr(prep, "vault_payloads", None) or {}),
                     **_carried_env_files(credentials)})
        # The record first: the VM may call the relay as soon as it boots, and
        # the relay accepts only the grant the record holds. A host that then
        # refuses leaves a placement no VM holds; the next host's attempt
        # overwrites it, and a launch no host takes is failed by the caller.
        await _record(name, proj, harness, choice, where, host, grant, operation_id,
                      prep.credential_env if prep is not None else [])
        target = (remote_api.ORG, {k: host[k] for k in ("org", "persona_pub", "machine_pub")})
        started = time.monotonic()
        # The create call IS the upload (auto-typ0k): the row is in the upload
        # phase until the host answers, and preparing_workspace begins at the
        # host's 2xx. The call is the clock: the upload has no reaper budget.
        from tools.dashboard import microvm_lifecycle

        await asyncio.to_thread(microvm_lifecycle.upload_started, name)
        progress = _UploadProgress(name)
        follow = asyncio.create_task(progress.follow(target, name, await asyncio.to_thread(_size, bundle)))
        try:
            status, data, record = await _create(target, body, bundle)
        finally:
            follow.cancel()
            await progress.clear()
        if status is None and record.get("refusal") in NOT_DELIVERED:
            # Asked again once, and only when the first request provably is
            # not running on (a reply-timeout's may still be uploading). Asked
            # by operation, with no bundle (auto-rmwim): the host answers what
            # it remembers for (grant, operation), or the in-flight upload's
            # answer when it waits on one. Only when it never had the
            # operation is the bundle sent again, once.
            status, data, record = await _create(target, {**body, "repeat": True}, None)
            if status == 409 and isinstance(data, dict) \
                    and data.get("refusal") == OPERATION_UNKNOWN:
                status, data, record = await _create(target, body, bundle)
        if status is not None and 200 <= status < 300:
            await asyncio.to_thread(microvm_lifecycle.upload_accepted, name)
        logger.info("microvm launch %s on %s: %s in %.1fs", name, host_machine_pub[:12],
                    status if status is not None else record.get("refusal"),
                    time.monotonic() - started)
        return status, data, record
    finally:
        bundle.close()
