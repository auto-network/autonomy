"""Global, deliberately low-value file dropbox for operator screenshots."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import tempfile
import time
import uuid

from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, StreamingResponse
from starlette.routing import Route

from tools.data_paths import resolve_store
from tools.dashboard import api_auth, remote_api
from tools.dashboard.approval_service import ApprovalServiceError


MAX_UPLOAD_BYTES = 25 * 1024 * 1024
MAX_ENROLLMENT_BODY_BYTES = 8 * 1024
MAX_LIST_LIMIT = 100
MAX_PENDING_ENROLLMENTS = 8
ENROLLMENTS_PER_MINUTE = 10
#: How long a read waits for another machine of the fleet before leaving it
#: out (listed under ``unreachable``).
PEER_TIMEOUT_S = 8.0
_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_PREFIX_RE = re.compile(r"^[0-9a-f]{8,32}$")
_enrollment_attempts: dict[str, list[float]] = {}


def _root() -> Path:
    return resolve_store("dropbox")


def _safe_original_filename(value: str | None) -> str | None:
    if not value:
        return None
    name = value.replace("\\", "/").rsplit("/", 1)[-1]
    name = "".join(ch for ch in name if ch >= " " and ch != "\x7f").strip()
    return name[:200] or None


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace(
        "+00:00", "Z"
    )


def _write_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".tmp-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except FileNotFoundError:
            pass
        raise


def store_object(
    data: bytes, *, content_type: str, original_filename: str | None,
) -> dict:
    item_id = uuid.uuid4().hex
    root = _root()
    relative = f"objects/{item_id}"
    object_path = root / relative
    metadata = {
        "id": item_id,
        "original_filename": _safe_original_filename(original_filename),
        "content_type": content_type,
        "size": len(data),
        "created_at": _utc_now(),
        "storage_path": relative,
        "sha256": hashlib.sha256(data).hexdigest(),
    }
    _write_atomic(object_path, data)
    _write_atomic(
        root / "metadata" / f"{item_id}.json",
        (json.dumps(metadata, sort_keys=True, separators=(",", ":")) + "\n").encode(),
    )
    return metadata


def _read_metadata(path: Path) -> dict | None:
    try:
        row = json.loads(path.read_text())
    except (OSError, ValueError, TypeError):
        return None
    item_id = row.get("id") if isinstance(row, dict) else None
    if not isinstance(item_id, str) or not _ID_RE.fullmatch(item_id):
        return None
    expected = _root() / "objects" / item_id
    if row.get("storage_path") != f"objects/{item_id}" or not expected.is_file():
        return None
    required = {"content_type", "size", "created_at", "sha256"}
    if not required.issubset(row):
        return None
    return row


def list_objects(limit: int) -> list[dict]:
    metadata_dir = _root() / "metadata"
    if not metadata_dir.is_dir():
        return []
    rows = [
        row for path in metadata_dir.glob("*.json")
        if (row := _read_metadata(path)) is not None
    ]
    rows.sort(key=lambda row: (row["created_at"], row["id"]), reverse=True)
    return rows[:limit]


def get_object(identifier: str) -> tuple[dict, Path]:
    if not _PREFIX_RE.fullmatch(identifier):
        raise FileNotFoundError(identifier)
    metadata_dir = _root() / "metadata"
    matches = list(metadata_dir.glob(f"{identifier}*.json")) if metadata_dir.is_dir() else []
    if len(matches) != 1:
        if len(matches) > 1:
            raise ValueError("dropbox id prefix is ambiguous")
        raise FileNotFoundError(identifier)
    row = _read_metadata(matches[0])
    if row is None:
        raise FileNotFoundError(identifier)
    return row, _root() / row["storage_path"]


def _session_read_error(request: Request) -> JSONResponse | None:
    principal = api_auth.principal_from_request(request)
    if principal.kind in {
        api_auth.ApiPrincipalKind.LOCAL_SESSION,
        api_auth.ApiPrincipalKind.ORG_SESSION,
        # Another machine of the operator's fleet reading for a session of
        # its own (the route admits only a fleet caller without an org).
        api_auth.ApiPrincipalKind.REMOTE_MACHINE,
    }:
        return None
    return JSONResponse({"error": "authenticated Autonomy session required"}, status_code=401)


# ── the fleet's dropbox ─────────────────────────────────────────────────────
#
# The phone uploads to one dashboard (Home), and each machine keeps what it
# received. A session on any machine of the operator's fleet reads them all:
# its dashboard asks every other active roster machine, as itself, and only
# for that machine's own items (a forwarded read is never sent on). Org
# runners are not fleet machines and are never asked.


def _forwarded(request: Request) -> bool:
    return (getattr(request, "scope", None) or {}).get(remote_api.SCOPE_KEY) is not None


def _peers() -> dict[str, str]:
    """machine_pub -> display name of every OTHER active roster machine."""
    from tools.dashboard import session_address

    return session_address.peers()


def _local_name() -> str | None:
    from tools.dashboard import session_presence

    local = session_presence.local_machine()
    return session_presence._machine_names().get(local.machine_id) if local else None


async def _peer_list(pub: str, limit: int) -> list[dict] | None:
    try:
        status, data, _record = await asyncio.wait_for(remote_api.call_json(
            (remote_api.FLEET, pub), "GET", "/api/dropbox", query=f"limit={limit}"),
            PEER_TIMEOUT_S)
    except Exception:
        return None
    if status != 200 or not isinstance(data, dict) or not isinstance(data.get("items"), list):
        return None
    return [row for row in data["items"] if isinstance(row, dict)
            and isinstance(row.get("id"), str) and _ID_RE.fullmatch(row["id"])
            and isinstance(row.get("created_at"), str)]


async def _peer_get(pub: str, identifier: str):
    """``(record, pieces)`` of a 200 from *pub*, or None (pieces cancelled)."""
    try:
        record, pieces = await asyncio.wait_for(remote_api.call(
            (remote_api.FLEET, pub), "GET", f"/api/dropbox/{identifier}"), PEER_TIMEOUT_S)
    except Exception:
        return None
    status = int((record.get("result") or {}).get("status") or 0) if record.get("ok") else 0
    if status == 200 and pieces is not None:
        return record, pieces
    if pieces is not None:
        await pieces.cancel()
    return None


def _peer_file(record: dict, pieces) -> StreamingResponse:
    """A peer's file as this dashboard's reply: the forwarder's safe headers,
    plus the receipt id and sha256 the CLI verifies the download against."""
    headers = (record.get("result") or {}).get("headers") or {}
    lowered = {str(k).lower(): str(v) for k, v in headers.items()} if isinstance(headers, dict) else {}
    out = remote_api._reply_headers(headers, "/api/dropbox")
    if _ID_RE.fullmatch(lowered.get("x-autonomy-dropbox-id", "")):
        out["X-Autonomy-Dropbox-Id"] = lowered["x-autonomy-dropbox-id"]
    if re.fullmatch(r"[0-9a-f]{64}", lowered.get("x-autonomy-sha256", "")):
        out["X-Autonomy-SHA256"] = lowered["x-autonomy-sha256"]

    async def body():
        async for piece, _end in pieces:
            yield piece

    return StreamingResponse(body(), status_code=200, headers=out)


def _enrollment_rate_limited(request: Request) -> bool:
    now = time.monotonic()
    key = request.client.host if request.client else "unknown"
    recent = [t for t in _enrollment_attempts.get(key, []) if now - t < 60]
    if len(recent) >= ENROLLMENTS_PER_MINUTE:
        _enrollment_attempts[key] = recent
        return True
    recent.append(now)
    _enrollment_attempts[key] = recent
    return False


def _enrollment_desk():
    from tools.dashboard import attention_routes
    desk = attention_routes.approval_runtime().enrollment_desk
    if desk is None:
        raise RuntimeError("the enrollment desk is not composed")
    return desk


async def create_enrollment(request: Request) -> JSONResponse:
    """Open a Central approval for an Autonomy Capture device.

    The returned ``id`` is the device's poll secret: it never leaves this
    machine except in this response (only its hash is kept, in auth.db).
    ``sourceApprovalId`` is the public Central approval id, which authorizes
    nothing."""
    if _enrollment_rate_limited(request):
        return JSONResponse({"error": "too many enrollment requests"}, status_code=429)
    desk = _enrollment_desk()
    await asyncio.to_thread(desk.prune)
    if await asyncio.to_thread(desk.pending_count) >= MAX_PENDING_ENROLLMENTS:
        return JSONResponse({"error": "too many pending enrollment requests"}, status_code=429)
    raw_body = bytearray()
    try:
        async for chunk in request.stream():
            raw_body.extend(chunk)
            if len(raw_body) > MAX_ENROLLMENT_BODY_BYTES:
                return JSONResponse(
                    {"error": "enrollment request exceeds 8 KiB"},
                    status_code=413,
                )
        body = json.loads(raw_body or b"{}")
    except (UnicodeDecodeError, ValueError, TypeError):
        return JSONResponse({"error": "valid JSON object required"}, status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"error": "JSON object required"}, status_code=400)
    poll_secret = secrets.token_urlsafe(24)
    label = body.get("label")
    try:
        approval_id = await asyncio.to_thread(
            desk.open, "dropbox", poll_secret, {
                "label": label.strip() if isinstance(label, str) and label.strip()
                else "External device",
                "requested_ttl_seconds": body.get("requested_ttl_seconds", 365 * 24 * 60 * 60),
            },
        )
    except ApprovalServiceError as exc:
        if exc.code == "invalid_request":
            return JSONResponse({"error": "invalid enrollment request"}, status_code=400)
        return JSONResponse({"error": "enrollment is unavailable"}, status_code=503)
    return JSONResponse({
        "id": poll_secret,
        "sourceApprovalId": approval_id,
        "status": "pending",
    }, status_code=202)


#: How often a held poll re-reads the approval.
POLL_RECHECK_SECONDS = 1.0


async def wait_enrollment(request: Request) -> JSONResponse:
    """The device's poll, by its poll secret. An unknown secret and a wrong
    one are the same 404. The bearer is in the minting response only."""
    desk = _enrollment_desk()
    approval_id = await asyncio.to_thread(desk.approval_for, request.path_params["id"])
    if approval_id is None:
        return JSONResponse({"error": "not found"}, status_code=404)
    try:
        wait = min(float(request.query_params.get("wait", "0")), 60.0)
    except ValueError:
        wait = 0.0
    request.state.held_ms = max(0.0, wait) * 1000
    deadline = time.monotonic() + max(0.0, wait)
    while True:
        answer = await asyncio.to_thread(desk.collect, approval_id)
        if answer["status"] != "pending" or time.monotonic() >= deadline:
            return JSONResponse({"id": request.path_params["id"], **answer},
                                headers={"Cache-Control": "no-store"})
        await asyncio.sleep(min(POLL_RECHECK_SECONDS, max(0.0, deadline - time.monotonic())))


async def upload(request: Request) -> JSONResponse:
    principal = api_auth.principal_from_request(request)
    if (
        principal.kind is not api_auth.ApiPrincipalKind.EXTERNAL_SERVICE
        or not principal.allows_api("POST", "/api/dropbox")
    ):
        return JSONResponse({"error": "invalid or revoked upload token"}, status_code=401)
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if not (content_type.startswith("image/") or content_type == "application/octet-stream"):
        return JSONResponse(
            {"error": "content-type must be image/* or application/octet-stream"},
            status_code=400,
        )
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_UPLOAD_BYTES:
            return JSONResponse({"error": "upload exceeds 25 MiB"}, status_code=413)
        chunks.append(chunk)
    if size == 0:
        return JSONResponse({"error": "upload body is empty"}, status_code=400)
    metadata = await asyncio.to_thread(
        store_object,
        b"".join(chunks),
        content_type=content_type,
        original_filename=request.headers.get("x-autonomy-filename"),
    )
    return JSONResponse({"ok": True, **metadata}, status_code=201)


@remote_api.remote(remote_api.FLEET)
async def list_dropbox(request: Request) -> JSONResponse:
    if (error := _session_read_error(request)) is not None:
        return error
    try:
        limit = int(request.query_params.get("limit", "3"))
    except ValueError:
        return JSONResponse({"error": "limit must be an integer"}, status_code=400)
    if limit < 1 or limit > MAX_LIST_LIMIT:
        return JSONResponse(
            {"error": f"limit must be between 1 and {MAX_LIST_LIMIT}"},
            status_code=400,
        )
    if _forwarded(request):
        return JSONResponse({"items": await asyncio.to_thread(list_objects, limit)})
    rows, unreachable = await everywhere(limit)
    return JSONResponse({"items": rows, "unreachable": unreachable})


async def everywhere(limit: int) -> tuple[list[dict], list[str]]:
    """The newest *limit* items of all the operator's machines, and the names
    of those that didn't answer. The caller has checked who asks."""
    rows = await asyncio.to_thread(list_objects, limit)
    here = await asyncio.to_thread(_local_name)
    rows = [{**row, "machine": here} if here else row for row in rows]
    peers = await asyncio.to_thread(_peers)
    answers = await asyncio.gather(*(_peer_list(pub, limit) for pub in peers))
    unreachable = []
    for (pub, name), items in zip(peers.items(), answers):
        if items is None:
            unreachable.append(name)
        else:
            rows += [{**row, "machine": name} for row in items]
    rows.sort(key=lambda row: (row["created_at"], row["id"]), reverse=True)
    return rows[:limit], sorted(unreachable)


@remote_api.remote(remote_api.FLEET)
async def get_dropbox(request: Request):
    if (error := _session_read_error(request)) is not None:
        return error
    return await one(request.path_params["id"], only_here=_forwarded(request))


async def one(identifier: str, only_here: bool = False):
    """The file *identifier* from the machine that has it, as a reply. The
    caller has checked who asks."""
    try:
        metadata, path = await asyncio.to_thread(get_object, identifier)
    except FileNotFoundError:
        if only_here or not _PREFIX_RE.fullmatch(identifier):
            return JSONResponse({"error": "dropbox object not found"}, status_code=404)
        # Not here: the machine that received it answers.
        peers = await asyncio.to_thread(_peers)
        found = [hit for hit in await asyncio.gather(
            *(_peer_get(pub, identifier) for pub in peers)) if hit is not None]
        if len(found) == 1:
            return _peer_file(*found[0])
        for _record, pieces in found:
            await pieces.cancel()
        if found:
            return JSONResponse({"error": "dropbox id prefix is ambiguous"}, status_code=409)
        return JSONResponse({"error": "dropbox object not found"}, status_code=404)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=409)
    filename = metadata.get("original_filename") or f"{metadata['id']}.bin"
    return FileResponse(
        path,
        media_type=metadata["content_type"],
        filename=filename,
        headers={
            "X-Autonomy-Dropbox-Id": metadata["id"],
            "X-Autonomy-SHA256": metadata["sha256"],
        },
    )


ROUTES = [
    Route("/api/dropbox/enrollments", create_enrollment, methods=["POST"]),
    Route("/api/dropbox/enrollments/{id}", wait_enrollment, methods=["GET"]),
    Route("/api/dropbox", upload, methods=["POST"]),
    Route("/api/dropbox", list_dropbox, methods=["GET"]),
    Route("/api/dropbox/{id}", get_dropbox, methods=["GET"]),
]
