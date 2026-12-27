"""The librarian's render loop, supervised by the plugin substrate: it runs
while the plugin is enabled, and restarts with backoff if it crashes."""
from __future__ import annotations

WORKERS = 2


def tasks():
    from tools.dashboard.plugins.summary import librarian

    svc = librarian.service()
    from tools.dashboard.plugins.summary.entrypoints.api import ask_librarian_loop, document_review_loop, tell_auto_loop
    return [svc.worker for _ in range(WORKERS)] + [ask_librarian_loop, tell_auto_loop, document_review_loop]
