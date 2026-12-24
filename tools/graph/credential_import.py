"""``graph credentials import`` — the harness sign-ins found on this machine,
sealed into the operator's vault.

Design of record graph://5f2f5a49-00d v12 FR7a and v16 §10.9: the first step
in Getting Started is the harness sign-in. A deterministic scan of the
well-known locations on the operator's machine finds each harness's token
and brings it into the system, and a session starts with it; no browser
when a token exists on the machine.

The system's front door for a credential is the vault: a harness account is
one public row and one sealed credential keyed ``<harness>:<account_id>``,
named in :mod:`tools.graph.harness_credentials` and nowhere else. This scan writes an
imported sign-in into that record; the install command writes into the
same record; the launcher, the pollers and the usage probe read it.

Scanned, read-only, never modified:

* Claude: ``~/.claude/.credentials.json`` → the account keyed by the
  organization id the token validation returns
* Codex: ``~/.codex/auth.json`` → the account keyed by the ChatGPT account
  id (API-key mode stays in place: nothing to seal)
* Grok: ``~/.grok/auth.json`` → the account the file names, else ``default``

A personal audited row seals cold, so the scan runs from the command line
or inside the dashboard alike; opening a row needs the operator unlocked.
When the vault cannot be opened the freshness comparison is unavailable and
the on-disk sign-in is sealed as found.
"""
from __future__ import annotations

import argparse
import base64
import json
import logging
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable

from . import ops
from . import harness_credentials as hv


logger = logging.getLogger(__name__)


# The Claude client identity the import and the usage probe present (moved
# here unchanged when the hand-rolled OAuth module was deleted, auto-n9tdh).
# User-Agent matching Claude CLI's own ``C5()`` so we (a) bypass Cloudflare
# bot detection on platform.claude.com (the default Python urllib UA gets
# 403'd as Cloudflare error 1010) and (b) don't advertise the autonomy
# harness to Anthropic's logs.
#
# The version is detected at module load time. Sources tried in order:
#   1. resolve ``~/.local/bin/claude`` symlink, parse ``versions/<X.Y.Z>``
#      basename — single readlink syscall, no subprocess
#   2. run ``claude --version`` and parse — fallback for non-symlink installs
#   3. pinned constant — last-resort fallback so OAuth still attempts a call
#      even on hosts without Claude installed (test envs, etc.)
#
# Module-level constant means uvicorn's auto-reload picks up Claude updates
# the next time the file changes; we accept that long-running processes
# can fall behind a Claude self-update until restart.
_CLAUDE_VERSION_FALLBACK = "2.1.128"


def _detect_claude_version() -> str:
    import re
    import shutil
    import subprocess

    claude_bin = os.path.expanduser("~/.local/bin/claude")
    try:
        target = os.path.realpath(claude_bin)
        m = re.search(r"/versions/(\d+\.\d+\.\d+)$", target)
        if m:
            return m.group(1)
    except OSError:
        pass

    which = shutil.which("claude") or claude_bin
    try:
        out = subprocess.run(
            [which, "--version"],
            capture_output=True, text=True, timeout=5,
        )
        m = re.search(r"(\d+\.\d+\.\d+)", out.stdout)
        if m:
            return m.group(1)
    except (OSError, subprocess.SubprocessError):
        pass

    return _CLAUDE_VERSION_FALLBACK


CLAUDE_USER_AGENT = f"claude-cli/{_detect_claude_version()}"

CONSUMER_SCOPES = (
    "user:profile user:inference user:sessions:claude_code "
    "user:mcp_servers user:file_upload"
)


# The org every credential consumer reads from — mirror of
# ``agents/session_launcher._credentials_org`` and the refresh poller's
# ``_credentials_org``. Host-local secrets live in ``personal.db`` and are
# never shared cross-org, so we pin to it regardless of ambient GRAPH_ORG.
CREDENTIALS_ORG = "personal"

# Default source paths on the user's machine. Overridable via ``--home``
# so the whole flow is testable against a fixture home.
CLAUDE_CREDENTIALS_RELPATH = ".claude/.credentials.json"
CODEX_AUTH_RELPATH = ".codex/auth.json"
GROK_AUTH_RELPATH = ".grok/auth.json"

# Read-only authenticated no-op for a Claude consumer bundle. Returns the
# org identity (uuid / name / account email) we need to key + populate the
# credentials row, and a 2xx proves the access_token is live. Chosen over
# a refresh grant deliberately: a refresh would rotate the token and so
# invalidate the copy still sitting in the user's on-disk file — that is a
# transplant, not a consume. This GET mutates nothing.
CLAUDE_PROFILE_URL = "https://api.anthropic.com/api/oauth/profile"
CLAUDE_OAUTH_BETA_HEADER = "oauth-2025-04-20"


class CredentialImportError(RuntimeError):
    """A discovered credential could not be parsed or validated.

    Raised for malformed files or failed validation calls. The
    orchestrator catches it and turns it into a ``needs_sign_in`` result —
    a missing file (harness simply not authed) is *not* an error and is
    signalled by discovery returning ``None`` instead.

    ``http_status`` is set when a validation call answered with an HTTP
    error, so a caller for which that answer is expected (a setup token's
    403 on the profile call) can say so instead of reporting a failure.
    """

    def __init__(self, message: str, *, http_status: int | None = None) -> None:
        super().__init__(message)
        self.http_status = http_status


# ── result model ─────────────────────────────────────────────


# Terminal per-harness statuses. ``imported`` / ``unchanged`` describe a
# real substrate write (or a no-op because the row was already fresh);
# ``in_place`` means the credential is valid and already where the
# consumer reads it (Codex); ``would_import`` is the ``--dry-run`` echo;
# ``needs_sign_in`` covers absent / expired / invalid / unreachable.
STATUS_IMPORTED = "imported"
STATUS_UNCHANGED = "unchanged"
STATUS_IN_PLACE = "in_place"
STATUS_WOULD_IMPORT = "would_import"
STATUS_NEEDS_SIGN_IN = "needs_sign_in"


@dataclass
class HarnessResult:
    harness: str
    status: str
    detail: str
    account: str | None = None
    account_id: str | None = None        # the row it lies in, where one was found or written


@dataclass
class ImportReport:
    results: list[HarnessResult] = field(default_factory=list)

    def add(self, result: HarnessResult) -> None:
        self.results.append(result)


# ── Claude: discovery ────────────────────────────────────────


@dataclass
class ClaudeDiscovery:
    access_token: str
    refresh_token: str
    expires_at_ms: int
    scopes: list[str]
    subscription_type: str | None
    source_path: str


def discover_claude(home: str) -> ClaudeDiscovery | None:
    """Parse ``<home>/.claude/.credentials.json`` into a :class:`ClaudeDiscovery`.

    Returns ``None`` when the file is absent (harness simply not authed —
    report-and-skip, not an error). Raises :class:`CredentialImportError`
    when the file exists but is unreadable or its shape is unrecognized
    (e.g. the macOS keychain-backed variant, where the CLI keeps the
    bundle in the Keychain and the JSON on disk is a reference rather than
    the tokens — keychain extraction is deferred, so we surface a clear
    ``needs-sign-in``).
    """
    path = os.path.join(home, CLAUDE_CREDENTIALS_RELPATH)
    if not os.path.exists(path):
        return None
    try:
        with open(path, encoding="utf-8") as fh:
            raw = json.load(fh)
    except (OSError, json.JSONDecodeError) as exc:
        raise CredentialImportError(
            f"~/.claude/.credentials.json is present but unreadable: {exc}"
        ) from None
    bundle = raw.get("claudeAiOauth") if isinstance(raw, dict) else None
    if not isinstance(bundle, dict):
        raise CredentialImportError(
            "~/.claude/.credentials.json has no 'claudeAiOauth' bundle "
            "(keychain-backed logins are not yet importable)"
        )
    access_token = bundle.get("accessToken")
    refresh_token = bundle.get("refreshToken")
    expires_at = bundle.get("expiresAt")
    if not isinstance(access_token, str) or not access_token:
        raise CredentialImportError(
            "~/.claude/.credentials.json bundle missing 'accessToken'"
        )
    if not isinstance(refresh_token, str) or not refresh_token:
        raise CredentialImportError(
            "~/.claude/.credentials.json bundle missing 'refreshToken'"
        )
    if isinstance(expires_at, bool) or not isinstance(expires_at, int):
        raise CredentialImportError(
            "~/.claude/.credentials.json bundle missing integer 'expiresAt'"
        )
    scopes_raw = bundle.get("scopes")
    if isinstance(scopes_raw, list) and all(
        isinstance(s, str) and s for s in scopes_raw
    ) and scopes_raw:
        scopes = list(scopes_raw)
    else:
        # The bundle occasionally omits scopes; fall back to the known
        # consumer scope set so the schema's non-empty-list rule holds.
        scopes = [s for s in CONSUMER_SCOPES.split(" ") if s]
    subscription_type = bundle.get("subscriptionType")
    if not isinstance(subscription_type, str) or not subscription_type:
        subscription_type = None
    return ClaudeDiscovery(
        access_token=access_token,
        refresh_token=refresh_token,
        expires_at_ms=int(expires_at),
        scopes=scopes,
        subscription_type=subscription_type,
        source_path=path,
    )


# ── Claude: validation + identity ────────────────────────────


@dataclass
class ClaudeIdentity:
    org_uuid: str
    organization_name: str
    account_email: str


def parse_claude_identity(body: Any) -> ClaudeIdentity:
    """Parse a ``GET /api/oauth/profile`` body into a :class:`ClaudeIdentity`.

    The profile response nests ``organization`` and ``account`` objects —
    the same shape the token endpoint returns. Missing required identity
    raises :class:`CredentialImportError` so the credential is reported
    ``needs-sign-in`` rather than written with a bogus key.
    """
    if not isinstance(body, dict):
        raise CredentialImportError(
            f"profile response is not a JSON object: {type(body).__name__}"
        )
    org = body.get("organization") or {}
    acct = body.get("account") or {}
    org_uuid = org.get("uuid") if isinstance(org, dict) else None
    if not isinstance(org_uuid, str) or not org_uuid:
        raise CredentialImportError(
            "profile response missing 'organization.uuid'"
        )
    # The PROFILE endpoint returns "email"; "email_address" belongs to the
    # TOKEN endpoint's payload — the two are not the same
    # shape. Accept both, preferring the profile's own field, so this parser
    # is honest about the endpoint it actually calls (host incident
    # 2026-08-14: the fixture had been written to match the code, so the
    # test confirmed the code agreed with itself).
    account_email = None
    if isinstance(acct, dict):
        account_email = acct.get("email") or acct.get("email_address")
    if not isinstance(account_email, str) or not account_email:
        raise CredentialImportError(
            "profile response missing 'account.email'"
        )
    org_name = org.get("name") if isinstance(org, dict) else None
    if not isinstance(org_name, str) or not org_name:
        # Name is display-only; keep the row writable even if the profile
        # omits it by falling back to the email's domain.
        domain = account_email.split("@", 1)[-1]
        org_name = domain or org_uuid
    return ClaudeIdentity(
        org_uuid=org_uuid,
        organization_name=org_name,
        account_email=account_email,
    )


def _http_fetch_claude_identity(access_token: str) -> ClaudeIdentity:
    """Live ``GET /api/oauth/profile`` with the consumer access token.

    The read-only no-op that validates liveness and returns the org
    identity. Never logs the bearer token. Any HTTP / network / parse
    failure raises :class:`CredentialImportError` (the credential is
    reported ``needs-sign-in``).
    """
    req = urllib.request.Request(
        CLAUDE_PROFILE_URL,
        headers={
            "Accept": "application/json",
            "Authorization": f"Bearer {access_token}",
            "anthropic-beta": CLAUDE_OAUTH_BETA_HEADER,
            "Content-Type": "application/json",
            "User-Agent": CLAUDE_USER_AGENT,
        },
        method="GET",
    )
    logger.info("credential import: GET %s (Bearer auth)", CLAUDE_PROFILE_URL)
    started = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            body_bytes = resp.read()
            status = getattr(resp, "status", 200)
    except urllib.error.HTTPError as exc:
        # Whether an HTTP error is a failure is the caller's call: a sign-in
        # that cannot fetch its profile is; a setup token's 403 is not.
        elapsed_ms = (time.monotonic() - started) * 1000
        logger.info(
            "credential import: profile GET HTTP %d in %.1fms",
            exc.code, elapsed_ms,
        )
        raise CredentialImportError(
            f"Claude validation failed: profile endpoint returned HTTP {exc.code}",
            http_status=exc.code,
        ) from None
    except urllib.error.URLError as exc:
        elapsed_ms = (time.monotonic() - started) * 1000
        logger.error(
            "credential import: profile GET UNREACHABLE in %.1fms: %s",
            elapsed_ms, exc.reason,
        )
        raise CredentialImportError(
            f"Claude validation failed: profile endpoint unreachable: {exc.reason}"
        ) from None
    elapsed_ms = (time.monotonic() - started) * 1000
    try:
        body = json.loads(body_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        logger.error(
            "credential import: profile GET HTTP %s returned invalid JSON in %.1fms",
            status, elapsed_ms,
        )
        raise CredentialImportError(
            "Claude validation failed: profile endpoint returned invalid JSON"
        ) from None
    identity = parse_claude_identity(body)
    logger.info(
        "credential import: profile OK HTTP %s in %.1fms org=%s",
        status, elapsed_ms, identity.org_uuid,
    )
    return identity


# ── Claude: payload build + import ───────────────────────────


#: Begins the id of an account whose owner Anthropic didn't name: only its
#: token is known, so it can't be compared with another.
UNKNOWN_ACCOUNT = "setup-"
CLAUDE_SETUP_TOKEN_RELPATH = ".claude/.setup-token"


def read_claude_setup_token(home: str) -> str | None:
    """The long-lived Claude setup token at ``~/.claude/.setup-token``, or None.

    ``deploy/quickstart.sh --claude-token-file`` installs it there, and an
    operator can drop one there by hand (``claude setup-token`` prints it).
    Only an ``sk-ant-oat`` token is accepted; anything else is ignored.
    """
    path = os.path.join(home, CLAUDE_SETUP_TOKEN_RELPATH)
    try:
        with open(path, encoding="utf-8") as fh:
            token = fh.read().strip()
    except OSError:
        return None
    if not token.startswith("sk-ant-oat") or len(token) < 40 or any(c.isspace() for c in token):
        return None
    return token


#: The one-token request whose response headers name the token's Anthropic
#: organization (``anthropic-organization-id``); the dashboard's usage probe
#: makes the same call.
CLAUDE_ORG_PROBE_URL = "https://api.anthropic.com/v1/messages"
CLAUDE_ORG_PROBE_MODEL = "claude-haiku-4-5-20251001"


def _http_fetch_claude_org_id(token: str) -> str | None:
    """The Anthropic organization a setup token belongs to, from the headers
    of a one-token request (HTTP 200, or 429 when capped), else None. A setup
    token is inference-only, so the profile endpoint refuses it; this is how
    its account is keyed by organization, like an interactive sign-in, so a
    renewed token replaces the same account (macOS run, 2026-12-04)."""
    import json as _json
    from urllib import error as urllib_error
    from urllib import request as urllib_request

    body = _json.dumps({"model": CLAUDE_ORG_PROBE_MODEL, "max_tokens": 1,
                        "messages": [{"role": "user", "content": "."}]}).encode("utf-8")
    req = urllib_request.Request(CLAUDE_ORG_PROBE_URL, data=body, method="POST", headers={
        "Authorization": f"Bearer {token}", "anthropic-beta": "oauth-2025-04-20",
        "anthropic-version": "2023-06-01", "Content-Type": "application/json",
        "User-Agent": CLAUDE_USER_AGENT,
    })
    try:
        with urllib_request.urlopen(req, timeout=15) as resp:
            headers = {k.lower(): v for k, v in resp.headers.items()}
    except urllib_error.HTTPError as exc:
        if exc.code != 429:
            return None
        headers = {k.lower(): v for k, v in exc.headers.items()}
    except Exception:
        return None
    org = (headers.get("anthropic-organization-id") or "").strip()
    return org or None


def _import_claude_setup_token(
    home: str,
    token: str,
    *,
    alias_override: str | None,
    dry_run: bool,
    fetch_identity: Callable[[str], ClaudeIdentity],
    org: str | None = None,
    fetch_org_id: Callable[[str], str | None] = _http_fetch_claude_org_id,
) -> HarnessResult:
    """Seal a setup token found on disk into a Claude account record.

    The record is keyed by the Anthropic organization when the profile call
    accepts the token; a setup token may be inference-only, so otherwise the
    key is a hash of the token (stable, reveals nothing). The launcher's
    picker starts sessions from a fresh ``setup`` part on its own.
    """
    import hashlib
    from datetime import datetime, timezone

    try:
        identity: ClaudeIdentity | None = fetch_identity(token)
    except CredentialImportError as exc:
        identity = None
        if exc.http_status == 403:
            # The expected answer: a setup token carries only the inference
            # scope, so the profile call refuses it (auto-gksaw).
            logger.info(
                "credential import: the setup token is inference-only "
                "(profile HTTP 403); keyed by token hash",
            )
        else:
            logger.error(
                "credential import: setup token profile check failed (%s); "
                "keyed by token hash", exc,
            )
    label = identity.account_email if identity is not None else None
    shown = label or "Claude subscription"
    if identity is None:
        # Already sealed under any key: found by the token itself, without a
        # network call.
        here = next((a for a in hv.list_accounts("claude", org=org) if a.get("setup") == token), None)
        if here is not None:
            return HarnessResult(
                "claude", STATUS_UNCHANGED, f"setup token already sealed ({shown})", label, here.id,
            )
    if dry_run:
        # A scan never spends the token: no organization probe (a billed
        # one-token request) before the person picks this assistant
        # (the operator's rule: found credentials are not used without
        # asking).
        if identity is not None:
            existing = hv.read_account("claude", identity.org_uuid, org=org)
            if existing is not None and existing.get("setup") == token:
                return HarnessResult(
                    "claude", STATUS_UNCHANGED, f"setup token already sealed ({shown})", label,
                )
        return HarnessResult(
            "claude", STATUS_WOULD_IMPORT, f"would seal the setup token ({shown})", label,
        )
    if identity is not None:
        account_id = identity.org_uuid
    else:
        # No email for an inference-only token. Key by the Anthropic
        # organization its requests answer for, so a renewed token replaces
        # this account; never show "setup token" as the person's name.
        account_id = fetch_org_id(token) or (UNKNOWN_ACCOUNT + hashlib.sha256(token.encode()).hexdigest()[:16])
    existing = hv.read_account("claude", account_id, org=org)
    if existing is not None and existing.get("setup") == token:
        return HarnessResult(
            "claude", STATUS_UNCHANGED, f"setup token already sealed ({shown})", label, account_id,
        )
    try:
        mtime = os.stat(os.path.join(home, CLAUDE_SETUP_TOKEN_RELPATH)).st_mtime
    except OSError:
        mtime = time.time()
    parts: dict[str, str | None] = {
        "setup": token,
        # The token's year is counted from when it landed on disk: never
        # later than its real minting, so freshness errs toward re-minting.
        "setup_minted_at": datetime.fromtimestamp(mtime, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        # What was wrong with the sign-in before says nothing about this one.
        "error": None,
    }
    if identity is not None:
        parts["email"] = identity.account_email
        parts["org_name"] = identity.organization_name
    if existing is None or existing.get("alias") is None:
        parts["alias"] = alias_override or (
            identity.account_email.split("@", 1)[0] if identity is not None else "claude"
        )
    hv.write_account("claude", account_id, parts, org=org)
    logger.info("credential import: claude setup token sealed account=%s", account_id)
    return HarnessResult("claude", STATUS_IMPORTED, f"sealed the setup token ({shown})", label, account_id)


def import_claude(
    home: str,
    *,
    alias_override: str | None = None,
    dry_run: bool = False,
    fetch_identity: Callable[[str], ClaudeIdentity] = _http_fetch_claude_identity,
    fetch_org_id: Callable[[str], str | None] = _http_fetch_claude_org_id,
    org: str | None = None,
) -> HarnessResult:
    """Discover → validate → seal the local Claude sign-in into the account
    record keyed by the organization id the validation returns (record v16
    §10.9). The bundle and labels are sealed; a setup token, if the account
    has one from install, is left as it is. Freshness rule: a sealed bundle
    the refresh poller has rotated ahead of the on-disk copy is never
    regressed; when the vault cannot be opened (cold) the comparison is
    unavailable and the on-disk bundle is sealed as found. The alias is set
    only when the account has none (``alias_override``, else the email's
    local part).
    """
    try:
        disc = discover_claude(home)
    except CredentialImportError as exc:
        return HarnessResult("claude", STATUS_NEEDS_SIGN_IN, str(exc))
    if disc is None:
        token = read_claude_setup_token(home)
        if token is not None:
            return _import_claude_setup_token(
                home, token, alias_override=alias_override,
                dry_run=dry_run, fetch_identity=fetch_identity, org=org,
                fetch_org_id=fetch_org_id,
            )
        return HarnessResult(
            "claude", STATUS_NEEDS_SIGN_IN,
            "no ~/.claude/.credentials.json or ~/.claude/.setup-token — "
            "run `claude` to sign in",
        )
    try:
        identity = fetch_identity(disc.access_token)
    except CredentialImportError as exc:
        logger.error("credential import: Claude sign-in validation failed: %s", exc)
        return HarnessResult("claude", STATUS_NEEDS_SIGN_IN, str(exc))
    existing = hv.read_account("claude", identity.org_uuid, org=org)
    sealed_exp = existing.expires_ms() if existing is not None else None
    if sealed_exp is not None and sealed_exp >= disc.expires_at_ms:
        return HarnessResult(
            "claude", STATUS_UNCHANGED,
            f"already sealed and current for {identity.account_email} "
            f"(org {identity.organization_name})",
            identity.account_email,
        )
    if dry_run:
        return HarnessResult(
            "claude", STATUS_WOULD_IMPORT,
            f"would seal {identity.account_email} (org {identity.organization_name})",
            identity.account_email,
        )
    parts: dict[str, str | None] = {
        "access": disc.access_token,
        "refresh": disc.refresh_token,
        "expires": str(disc.expires_at_ms),
        "scopes": hv.scopes_text(disc.scopes),
        "email": identity.account_email,
        "org_name": identity.organization_name,
        "error": None,
    }
    if existing is None or existing.get("alias") is None:
        parts["alias"] = alias_override or identity.account_email.split("@", 1)[0]
    hv.write_account("claude", identity.org_uuid, parts, org=org)
    logger.info(
        "credential import: claude sealed org=%s account=%s",
        identity.org_uuid, identity.account_email,
    )
    return HarnessResult(
        "claude", STATUS_IMPORTED,
        f"sealed {identity.account_email} (org {identity.organization_name})",
        identity.account_email,
    )


@dataclass
class CodexDiscovery:
    auth_mode: str | None
    account_id: str | None
    email: str | None
    id_token_exp_ms: int | None
    access_token: str | None
    refresh_token: str | None
    id_token: str | None
    has_api_key: bool
    source_path: str

    @property
    def has_access_token(self) -> bool:
        return bool(self.access_token)

    @property
    def has_refresh_token(self) -> bool:
        return bool(self.refresh_token)


def _decode_jwt_claims(token: str) -> dict[str, Any]:
    """Best-effort decode of a JWT payload segment (no signature check).

    Codex's ``id_token`` is a standard JWT; we only read its ``exp`` /
    identity claims, never trust it for authorization. Returns ``{}`` on
    any structural problem.
    """
    parts = token.split(".")
    if len(parts) < 2:
        return {}
    segment = parts[1]
    padding = "=" * (-len(segment) % 4)
    try:
        decoded = base64.urlsafe_b64decode(segment + padding)
        claims = json.loads(decoded)
    except (ValueError, json.JSONDecodeError):
        return {}
    return claims if isinstance(claims, dict) else {}


def discover_codex(home: str) -> CodexDiscovery | None:
    """Parse ``<home>/.codex/auth.json`` into a :class:`CodexDiscovery`.

    Returns ``None`` when absent (not authed — report-and-skip). Raises
    :class:`CredentialImportError` on a present-but-unreadable file.
    """
    path = os.path.join(home, CODEX_AUTH_RELPATH)
    if not os.path.exists(path):
        return None
    try:
        with open(path, encoding="utf-8") as fh:
            raw = json.load(fh)
    except (OSError, json.JSONDecodeError) as exc:
        raise CredentialImportError(
            f"~/.codex/auth.json is present but unreadable: {exc}"
        ) from None
    if not isinstance(raw, dict):
        raise CredentialImportError(
            "~/.codex/auth.json is not a JSON object"
        )
    tokens = raw.get("tokens") if isinstance(raw.get("tokens"), dict) else {}
    api_key = raw.get("OPENAI_API_KEY")
    id_token = tokens.get("id_token") if isinstance(tokens, dict) else None
    claims = _decode_jwt_claims(id_token) if isinstance(id_token, str) else {}
    exp = claims.get("exp")
    exp_ms = int(exp) * 1000 if isinstance(exp, int) else None
    email = claims.get("email")
    access_token = tokens.get("access_token") if isinstance(tokens, dict) else None
    refresh_token = tokens.get("refresh_token") if isinstance(tokens, dict) else None
    return CodexDiscovery(
        auth_mode=raw.get("auth_mode") if isinstance(raw.get("auth_mode"), str) else None,
        account_id=tokens.get("account_id") if isinstance(tokens, dict) else None,
        email=email if isinstance(email, str) and email else None,
        id_token_exp_ms=exp_ms,
        access_token=access_token if isinstance(access_token, str) and access_token else None,
        refresh_token=refresh_token if isinstance(refresh_token, str) and refresh_token else None,
        id_token=id_token if isinstance(id_token, str) and id_token else None,
        has_api_key=bool(isinstance(api_key, str) and api_key),
        source_path=path,
    )


def validate_codex(disc: CodexDiscovery, *, now_ms: int) -> tuple[bool, str]:
    """Validate a discovered Codex credential. Returns ``(ok, detail)``.

    Codex is consumed differently from Claude: the launcher mounts
    ``auth.json`` read-only and Codex **self-refreshes its access token on
    launch** using the file's ``refresh_token``. So the true liveness gate
    is *refresh capability*, not the id_token's ``exp`` — an expired
    id_token on an account with a live refresh_token still authenticates a
    fresh session. We therefore validate on refresh capability and treat
    the id_token ``exp`` as informational (a stale one just means the
    session token refreshes on next launch).

    * API-key mode (``OPENAI_API_KEY``) → valid; the key proves itself
      when a session calls the API.
    * A ``refresh_token`` present → valid (auto-refresh on launch), with a
      note if the id_token has lapsed.
    * Only an access token, and its id_token has expired, with no refresh
      path → ``needs-sign-in``.
    * No tokens at all → ``needs-sign-in``.

    A network no-op against the OpenAI API would tighten this to true
    liveness; it is deferred (see the module docstring).
    """
    if disc.has_api_key and disc.auth_mode != "chatgpt":
        return True, "OPENAI_API_KEY present"
    if not disc.has_access_token and not disc.has_refresh_token:
        return False, "auth.json has no session tokens — run `codex login`"
    id_token_stale = (
        disc.id_token_exp_ms is not None and disc.id_token_exp_ms <= now_ms
    )
    who = disc.email or disc.account_id or "codex account"
    if disc.has_refresh_token:
        if id_token_stale:
            return True, f"session for {who} (token refreshes on next launch)"
        return True, f"valid session for {who}"
    # access token only, no refresh path
    if id_token_stale:
        return False, "id_token expired and no refresh token — run `codex login`"
    return True, f"valid session for {who}"


def _codex_row_is_writable(disc: CodexDiscovery) -> bool:
    """True when a discovered Codex credential is a keyable OAuth bundle.

    The substrate surface is keyed by ``account_id`` and stores the OAuth
    token triple, so a row is only writable when the ChatGPT-mode bundle
    carries all of them plus the id_token's derived expiry. API-key-mode
    credentials (no ``account_id``, no OAuth tokens) have nothing to store
    on this surface and stay ``in_place`` with no write.
    """
    return bool(
        disc.account_id
        and disc.access_token
        and disc.refresh_token
        and disc.id_token
        and disc.id_token_exp_ms is not None
    )


def import_codex(
    home: str,
    *,
    now_ms: int | None = None,
    dry_run: bool = False,
    org: str | None = None,
) -> HarnessResult:
    """Discover → validate → seal the local Codex sign-in into the account
    record keyed by the ChatGPT account id (record v16 §10.9). Same
    freshness rule as Claude. API-key-mode credentials are consumed in
    place: no OAuth tokens, nothing to seal.
    """
    now = now_ms if now_ms is not None else int(time.time() * 1000)
    try:
        disc = discover_codex(home)
    except CredentialImportError as exc:
        return HarnessResult("codex", STATUS_NEEDS_SIGN_IN, str(exc))
    if disc is None:
        return HarnessResult(
            "codex", STATUS_NEEDS_SIGN_IN,
            "no ~/.codex/auth.json — run `codex login` to sign in",
        )
    ok, detail = validate_codex(disc, now_ms=now)
    account = disc.email or disc.account_id
    if not ok:
        return HarnessResult("codex", STATUS_NEEDS_SIGN_IN, detail, account)
    if not _codex_row_is_writable(disc):
        return HarnessResult(
            "codex", STATUS_IN_PLACE,
            f"{detail}; consumed in place from ~/.codex/auth.json",
            account,
        )
    existing = hv.read_account("codex", disc.account_id, org=org)
    sealed_exp = existing.expires_ms() if existing is not None else None
    if sealed_exp is not None and sealed_exp >= disc.id_token_exp_ms:
        return HarnessResult(
            "codex", STATUS_UNCHANGED,
            f"already sealed and current for {account} (account {disc.account_id})",
            account,
        )
    if dry_run:
        return HarnessResult(
            "codex", STATUS_WOULD_IMPORT,
            f"would seal {account} (account {disc.account_id})", account,
        )
    hv.write_account("codex", disc.account_id, org=org, parts={
        "id": disc.id_token,
        "access": disc.access_token,
        "refresh": disc.refresh_token,
        "expires": str(disc.id_token_exp_ms),
        "email": disc.email,
        "error": None,
    })
    logger.info("credential import: codex sealed account=%s", disc.account_id)
    return HarnessResult(
        "codex", STATUS_IMPORTED,
        f"sealed {account} (account {disc.account_id})", account,
    )


# ── Grok ─────────────────────────────────────────────────────
#
# Grok Build keeps its stored sign-in at ``~/.grok/auth.json`` (graph note
# 7d172e94-4f3). The file is sealed verbatim as the account's ``auth`` part
# and rebuilt per session. The account id is the first identifier the file
# names; a file naming none is the machine's one account, ``default``.

_GROK_ID_FIELDS = ("accountId", "account_id", "userId", "user_id", "sub", "email", "user")


def grok_account_id(raw: dict[str, Any]) -> str:
    for name in _GROK_ID_FIELDS:
        v = raw.get(name)
        if isinstance(v, str) and v.strip():
            v = v.strip().replace(".", "_").replace(":", "_")
            return v[:64]
    return "default"


def import_grok(home: str, *, dry_run: bool = False, org: str | None = None) -> HarnessResult:
    path = os.path.join(home, GROK_AUTH_RELPATH)
    if not os.path.isfile(path):
        return HarnessResult(
            "grok", STATUS_NEEDS_SIGN_IN,
            "no ~/.grok/auth.json — run `grok login` to sign in",
        )
    try:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
        raw = json.loads(text)
    except (OSError, ValueError) as exc:
        return HarnessResult(
            "grok", STATUS_NEEDS_SIGN_IN,
            f"~/.grok/auth.json is present but unreadable: {exc}",
        )
    if not isinstance(raw, dict) or not raw:
        return HarnessResult(
            "grok", STATUS_NEEDS_SIGN_IN, "~/.grok/auth.json holds no sign-in",
        )
    account_id = grok_account_id(raw)
    existing = hv.read_account("grok", account_id, org=org)
    if existing is not None and existing.get("auth") == text:
        return HarnessResult("grok", STATUS_UNCHANGED, f"already sealed and current ({account_id})", account_id)
    if dry_run:
        return HarnessResult("grok", STATUS_WOULD_IMPORT, f"would seal the stored sign-in ({account_id})", account_id)
    hv.write_account("grok", account_id, {"auth": text}, org=org)
    logger.info("credential import: grok stored sign-in sealed account=%s", account_id)
    return HarnessResult("grok", STATUS_IMPORTED, f"sealed the stored sign-in ({account_id})", account_id)


HARNESSES = ("claude", "codex", "grok")


def run_import(
    home: str,
    *,
    alias_override: str | None = None,
    dry_run: bool = False,
    org: str | None = None,
    harnesses: frozenset[str] | set[str] | None = None,
) -> ImportReport:
    """Scan the three harnesses, seal what can be sealed, and report per
    harness (record v16 §10.9). With *org*, the accounts go to that
    organization's shared set instead of the operator's vault (auto-26e8a).
    With *harnesses*, only those are scanned and sealed: onboarding imports
    the one sign-in the person chose, never everything found (the
    operator's rule: what was found is used only after asking)."""
    wanted = HARNESS_NAMES if harnesses is None else frozenset(harnesses)
    report = ImportReport()
    if "claude" in wanted:
        report.add(import_claude(
            home, alias_override=alias_override, dry_run=dry_run, org=org,
        ))
    if "codex" in wanted:
        report.add(import_codex(home, dry_run=dry_run, org=org))
    if "grok" in wanted:
        report.add(import_grok(home, dry_run=dry_run, org=org))
    return report


HARNESS_NAMES = frozenset({"claude", "codex", "grok"})
#: Where each harness keeps a sign-in in a home directory: a file present
#: there is "found", whether or not it is still usable.
SIGN_IN_FILES = {
    "claude": (".claude/.credentials.json", CLAUDE_SETUP_TOKEN_RELPATH),
    "codex": (".codex/auth.json",),
    "grok": (".grok/auth.json",),
}


def sign_in_found(home: str, harness: str) -> bool:
    return any(os.path.isfile(os.path.join(home, rel)) for rel in SIGN_IN_FILES.get(harness, ()))


USABLE_STATUSES = frozenset({STATUS_IMPORTED, STATUS_UNCHANGED, STATUS_IN_PLACE, STATUS_WOULD_IMPORT})


def report_to_dict(report: ImportReport) -> dict[str, Any]:
    """The report as data: per-harness rows and the harnesses a session can
    launch with, for the Getting Started surfaces."""
    rows = [
        {
            "harness": r.harness,
            "status": r.status,
            "detail": r.detail,
            "account": r.account,
            "usable": r.status in USABLE_STATUSES,
        }
        for r in report.results
    ]
    return {
        "harnesses": rows,
        "usable": [r["harness"] for r in rows if r["usable"]],
    }


def operator_home() -> str:
    """The operator's home directory as this process sees it: on a Compose
    node the read-only mount at /host-home (tools.data_paths.HOST_HOME_MOUNT);
    elsewhere this process's own home."""
    from tools.data_paths import HOST_HOME_MOUNT

    if HOST_HOME_MOUNT.is_dir():
        return str(HOST_HOME_MOUNT)
    return os.path.expanduser("~")


# ── CLI ──────────────────────────────────────────────────────


def _format_report(report: ImportReport) -> str:
    lines = []
    for r in report.results:
        marker = {
            STATUS_IMPORTED: "✓",
            STATUS_UNCHANGED: "=",
            STATUS_IN_PLACE: "✓",
            STATUS_WOULD_IMPORT: "·",
            STATUS_NEEDS_SIGN_IN: "○",
        }.get(r.status, "-")
        lines.append(f"  {marker} {r.harness:<6} {r.status:<13} {r.detail}")
    return "\n".join(lines)


def cmd_credentials_import(args: argparse.Namespace) -> None:
    home = os.path.expanduser(args.home) if args.home else operator_home()
    org = getattr(args, "org", None)
    report = run_import(
        home, alias_override=args.alias, dry_run=args.dry_run, org=org,
    )
    print("Credential import" + (f" into {org}'s shared accounts" if org else "")
          + (" (dry run)" if args.dry_run else "") + ":")
    print(_format_report(report))


def attach_credentials_subparser(sub: Any) -> None:
    """Wire ``graph credentials import`` onto the ``graph`` parser."""
    p_cred = sub.add_parser(
        "credentials",
        help=(
            "Layer-0: import the machine's existing Claude/Codex auth into "
            "the substrate credential Settings (outer-agent install step)"
        ),
    )
    cred_sub = p_cred.add_subparsers(dest="credentials_subcmd", required=True)

    p_import = cred_sub.add_parser(
        "import",
        help=(
            "Discover, validate, and copy-import local Claude/Codex "
            "credentials. Consume-only: originals are never modified; no "
            "secret is ever prompted for."
        ),
    )
    p_import.add_argument(
        "--alias",
        default=None,
        help=(
            "Operator-friendly name for the imported Claude account "
            "(defaults to the account email's local-part; an existing "
            "row's alias is never clobbered)."
        ),
    )
    p_import.add_argument(
        "--home",
        default=None,
        help="Override the home directory scanned (default: /host-home when mounted, else $HOME).",
    )
    p_import.add_argument(
        "--dry-run",
        action="store_true",
        help="Report what would be imported without writing anything.",
    )
    p_import.add_argument(
        "--org",
        default=None,
        help=("Seal the accounts into this organization's shared account set "
              "(any member may launch on them) instead of your own vault."),
    )
    p_import.set_defaults(func=cmd_credentials_import)
