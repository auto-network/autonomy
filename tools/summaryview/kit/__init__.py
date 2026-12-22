"""The shared summary kit: stylesheet, runtime script, primer, and the
sandboxed document every generated page is shown in."""
from __future__ import annotations

import hashlib
import secrets
from functools import lru_cache
from html import escape
from pathlib import Path

from tools.summaryview import vocabulary

KIT_DIR = Path(__file__).resolve().parent


@lru_cache(maxsize=1)
def _files() -> tuple[str, str, str]:
    return ((KIT_DIR / "kit.css").read_text(),
            (KIT_DIR / "kit.js").read_text(),
            (KIT_DIR / "primer.md").read_text())


def css() -> str:
    return _files()[0]


def script() -> str:
    return _files()[1]


def primer() -> str:
    return _files()[2]


def _h(*parts: str) -> str:
    h = hashlib.sha256()
    for p in parts:
        h.update(p.encode())
        h.update(b"\0")
    return h.hexdigest()[:12]


def kit_version() -> str:
    """Changes whenever the stylesheet, the script or the vocabulary does."""
    c, j, _ = _files()
    return "kit-" + _h(c, j, vocabulary.vocabulary_fingerprint())


def primer_version() -> str:
    return "primer-" + _h(primer())


#: The page may run only the kit script (by nonce), may load nothing over the
#: network, may not submit forms or navigate via <base>. Inline styles are
#: allowed because the kit script sets widths; model output has none (the
#: sanitizer drops every style attribute).
CSP_TEMPLATE = ("default-src 'none'; script-src 'nonce-{nonce}'; style-src 'unsafe-inline'; "
                "img-src data:; font-src 'none'; connect-src 'none'; media-src 'none'; "
                "object-src 'none'; frame-src 'none'; child-src 'none'; worker-src 'none'; "
                "manifest-src 'none'; form-action 'none'; base-uri 'none'")

#: The iframe attribute the viewer must use. No allow-same-origin: the page
#: runs in an opaque origin with no access to the dashboard's cookies, storage
#: or DOM. No popups, no top navigation, no forms, no modals.
IFRAME_SANDBOX = "allow-scripts"


def document(page_html: str, *, nonce: str | None = None, title: str = "Session summary") -> str:
    """Wrap sanitized page markup in the sandboxed kit document.

    The kit is applied at READ time, so a kit change restyles every stored
    page without regenerating any of them. The markup is sanitized again
    here: the stored page is trusted only as far as this call re-checks it.
    """
    nonce = nonce or secrets.token_urlsafe(18)
    safe, _ = vocabulary.sanitize(page_html)
    csp = CSP_TEMPLATE.format(nonce=nonce)
    return (
        "<!doctype html><html><head><meta charset=\"utf-8\">"
        f"<meta http-equiv=\"Content-Security-Policy\" content=\"{escape(csp)}\">"
        "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1,viewport-fit=cover\">"
        "<meta name=\"referrer\" content=\"no-referrer\">"
        f"<title>{escape(title)}</title><style>{css()}</style></head><body>"
        f"{safe}<script nonce=\"{nonce}\">{script()}</script></body></html>"
    )
