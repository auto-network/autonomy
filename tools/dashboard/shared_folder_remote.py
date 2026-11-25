"""The lease host's calls to a microVM session's host
(graph://f7dc2e42-622 part B; graph://e76eed17-f80 §8.3).

A container session, its folder copy and its writer's copy are all on the
dashboard's machine, so :class:`shared_folder_host.LeaseHost` does every
step itself. A microVM session runs on a host: the copy, the writer's copy
and the commit pipeline are there, and the authority (the lease row, the
approval, the head row) stays on the session's dashboard. For those steps
the dashboard calls the host's control routes, over the connection it
already uses for that session (``remote_api``, the ``api`` operation). The
calls carry names, hashes and sizes, never folder bytes.

``/api/session/{session}/folder/{organization genesis id}/{folder_id}/{verb}``:
the organization is named by its genesis id, because a slug is a
machine-local name and a host holds none (auto-j1n2k).

==========  ======  ======================================================
verb        method  reply
==========  ======  ======================================================
copy        GET     ``{has_copy, manifest}``
grant       POST    ``{base, working_path}``; refuses ``not_at_manifest``
begin       POST    ``{commit_dir}``
prepare     POST    ``{commit_id, base, manifest, candidate_sha256,
                    candidate_bytes}`` (optionally ``folder_bytes``,
                    ``changed``, ``deleted``), or ``{no_changes: true}``
process     POST    ``{manifest_sha256, delta_sha256, delta_bytes,
                    folder_bytes}``, or a refusal
published   POST    ``{}``
abandon     POST    ``{}``
release     POST    ``{}``; refuses ``uncommitted_changes`` unless told to
                    discard
==========  ======  ======================================================

A refusal is a non-200 reply whose body names it: ``{"error": <code>,
"detail": <text>}``.
"""

from __future__ import annotations

from typing import Any

#: The host could not be asked, or did not answer.
UNREACHABLE = "host_unreachable"
#: The host's copy is not at the head the dashboard named; retried while the
#: host catches up (LeaseHost.sync_wait_s).
NOT_AT_MANIFEST = "not_at_manifest"

_METHODS = {"copy": "GET"}


class HostRefused(Exception):
    """The session's host refused a step, or could not be reached."""

    def __init__(self, code: str, message: str = "", status: int = 409):
        super().__init__(message or code)
        self.code, self.status = code, status


class HostCalls:
    """The eight calls, by verb. One instance per dashboard."""

    async def call(self, host: str, session: str, org: str, folder_id: str,
                   verb: str, body: dict | None = None) -> dict:
        from tools.dashboard import member_message_client, remote_api

        genesis = member_message_client.genesis_of(org)
        if not genesis:
            raise HostRefused("organization_unknown",
                              f"this machine holds no ledger for {org}", 409)
        method = _METHODS.get(verb, "POST")
        path = f"/api/session/{session}/folder/{genesis}/{folder_id}/{verb}"
        try:
            status, data, record = await remote_api.call_json(
                await remote_api.host_target(host, session), method, path,
                (body or {}) if method == "POST" else None)
        except Exception as exc:
            raise HostRefused(UNREACHABLE, f"the session's host could not be asked: {exc}",
                              503) from exc
        return reply(status, data, record)


def reply(status: int | None, data: Any, record: Any = None) -> dict:
    """The body of a 200 reply; anything else as :class:`HostRefused`."""
    if status is None:
        why = (record or {}).get("refusal") if isinstance(record, dict) else None
        raise HostRefused(UNREACHABLE, f"the session's host did not answer ({why or 'no reply'})",
                          503)
    if status != 200:
        body = data if isinstance(data, dict) else {}
        code = body.get("error") or body.get("refusal") or f"host_status_{status}"
        raise HostRefused(str(code), str(body.get("detail") or body.get("message") or code),
                          status if 400 <= status < 600 else 502)
    if not isinstance(data, dict):
        raise HostRefused("host_reply_malformed", "the host's reply is not an object", 502)
    return data
