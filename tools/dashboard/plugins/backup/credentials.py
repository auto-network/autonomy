"""Offsite backup credentials — vault-released, never file-plaintext.

Operator ruling (auto-uy896, 2026-09-06): credentials live in the VAULT,
audited tier — released unattended while the vault is warm, and "we
don't need to be running backups if we're not live: what's being
written?" — so a cold vault yields ``vault-cold`` and callers record a
skip, never an alarm.

The host cron run cannot open the vault, so the dashboard releases the
secrets into the host ramfs key cache on every unlock: three
``autonomy.host.release`` rows (tools/dashboard/host_release.py), which
tools/graph/backup-env.sh reads as files, its only source:

- ``backup:restic-password``    ← ``backup.restic-password``
- ``backup:b2-key-id``          ← ``backup.b2-key-id``
- ``backup:b2-application-key`` ← ``backup.b2-application-key``

Provider and bucket are configuration, not secrets: they come from
``backup.config`` (offsite_provider / offsite_bucket), and
:func:`release_offsite` writes them beside the secrets as ``offsite.env``.
"""
from __future__ import annotations

import logging
import re

from tools.dashboard import host_release

logger = logging.getLogger(__name__)

#: Statuses of this module's own; every other is host_release's.
STATUS_DISABLED = "disabled"
STATUS_UNCONFIGURED = "unconfigured"
STATUS_RELEASE_REFUSED = "release-refused"

#: Subdirectory of the key cache the cron run reads.
RELEASE_SUBDIR = "backup"
#: Non-secret configuration, released beside the secrets so backup-env.sh
#: needs no other source: provider and bucket.
RELEASE_CONFIG_FILE = "offsite.env"
#: What a released provider or bucket may contain. The host cron run reads
#: them into shell variables, so nothing that shell could interpret (a
#: newline, `$(...)`, quotes) is ever released.
_PLAIN_VALUE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,199}")


def _destination(config: dict | None) -> tuple[str, str, str]:
    """(provider, bucket, status) from ``backup.config``."""
    if config is None:
        from tools.dashboard.plugins.backup.entrypoints.api import _read_config
        config = _read_config()
    provider = (config.get("offsite_provider") or "").strip()
    bucket = (config.get("offsite_bucket") or "").strip()
    if not config.get("offsite_enabled", True):
        return provider, bucket, STATUS_DISABLED
    if not provider or not bucket:
        return provider, bucket, STATUS_UNCONFIGURED
    return provider, bucket, host_release.STATUS_OK


def status(config: dict | None = None) -> str:
    """The credential status, for the /backup page: ``disabled``,
    ``unconfigured``, or the release status of the backup's rows."""
    configured = _destination(config)[2]
    if configured != host_release.STATUS_OK:
        return configured
    return host_release.subdir_status(RELEASE_SUBDIR)


def release_offsite(config: dict | None = None, *, directory=None,
                    memory_check=None) -> str:
    """Write ``offsite.env`` beside the released secrets; the status.

    It follows the secrets: written only once they are released (``ok``),
    kept while there is nothing new to say (``vault-cold``, ``not-released``,
    ``no-rows``, ``release-failed``), and removed when offsite cannot run
    (``disabled``, ``unconfigured``, ``unsealed``, ``release-refused``),
    which makes the cron run skip. Never raises."""
    try:
        provider, bucket, outcome = _destination(config)
        if outcome == host_release.STATUS_OK:
            outcome = host_release.subdir_status(RELEASE_SUBDIR)
        if outcome == host_release.STATUS_OK and not (
                _PLAIN_VALUE.fullmatch(provider) and _PLAIN_VALUE.fullmatch(bucket)):
            logger.error("backup: the offsite provider or bucket is not a plain "
                         "name; not releasing it")
            outcome = STATUS_RELEASE_REFUSED
        directory = host_release.release_dir(RELEASE_SUBDIR) if directory is None else directory
        with host_release.RELEASE_LOCK:
            if outcome == host_release.STATUS_OK:
                host_release.write_files(directory, {RELEASE_CONFIG_FILE: (
                    f"BACKUP_PROVIDER={provider}\n"
                    f"BACKUP_BUCKET={bucket}\n").encode("utf-8")},
                    memory_check=memory_check)
            elif outcome in (STATUS_DISABLED, STATUS_UNCONFIGURED, STATUS_RELEASE_REFUSED,
                             host_release.STATUS_UNSEALED):
                host_release.clear_files(directory, (RELEASE_CONFIG_FILE,))
        return outcome
    except Exception:
        logger.exception("backup: offsite configuration release failed")
        return host_release.STATUS_RELEASE_FAILED


def release_now(config: dict | None = None) -> str:
    """Release the backup's vault rows and then ``offsite.env``, outside an
    unlock (a drill, a changed configuration); the status. Never raises.
    Decrypts: call off the event loop."""
    try:
        host_release.release_subdir(RELEASE_SUBDIR)
    except Exception:
        logger.exception("backup: release rows could not be read")
    return release_offsite(config)
