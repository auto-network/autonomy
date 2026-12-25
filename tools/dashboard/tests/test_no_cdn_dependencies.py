"""Self-contained UI guard: no CDN in any dashboard load path (H5 review).

The sovereign-distribution stance (DEPLOY.md) promises a fresh install
serves its whole UI from the deployment itself — offline-capable, no
third-party origin in the CSP. Libraries belong in
``tools/dashboard/static/vendor/`` (see VENDOR.md there), never behind
a CDN URL.
"""

from __future__ import annotations

import re
from pathlib import Path

DASHBOARD = Path(__file__).resolve().parents[1]

CDN_HOSTS = re.compile(
    r"cdn\.jsdelivr\.net|unpkg\.com|cdnjs\.cloudflare\.com|"
    r"fonts\.googleapis\.com|ajax\.googleapis\.com",
)

# Runtime UI surfaces: what the server sends to browsers.
SCAN_ROOTS = ("templates", "static", "plugins", "server.py")

# Documentation of the vendoring itself may name the source URLs.
# jsPDF 2.5.2 carries a cdnjs pdfobject URL used only by its
# output('pdfobjectnewwindow') mode; no dashboard code uses that mode, which
# test_jspdf_cdn_output_modes_are_never_used pins, so the string is dormant.
ALLOWED = {"static/vendor/VENDOR.md", "static/vendor/jspdf-2.5.2.min.js"}


def _scan_files():
    for root in SCAN_ROOTS:
        path = DASHBOARD / root
        if path.is_file():
            yield path
            continue
        for f in path.rglob("*"):
            if f.is_file() and f.suffix in (
                ".html", ".js", ".css", ".py", ".md", ".json",
            ):
                yield f


def test_no_cdn_hosts_in_dashboard_surfaces():
    offenders = []
    for f in _scan_files():
        rel = str(f.relative_to(DASHBOARD))
        if rel in ALLOWED:
            continue
        try:
            text = f.read_text(errors="ignore")
        except OSError:
            continue
        for i, line in enumerate(text.splitlines(), 1):
            if CDN_HOSTS.search(line):
                offenders.append(f"{rel}:{i}: {line.strip()[:100]}")
    assert not offenders, (
        "CDN reference(s) in dashboard surfaces — vendor into "
        "static/vendor/ instead (see VENDOR.md):\n" + "\n".join(offenders)
    )


def test_vendored_libs_present_and_nonempty():
    vendor = DASHBOARD / "static" / "vendor"
    for name in (
        "marked-15.0.12.min.js", "xterm-5.5.0.min.js", "xterm-5.5.0.min.css",
        "addon-fit-0.11.0.min.js", "addon-clipboard-0.2.0.min.js", "purify-3.4.12.min.js",
        "alpine-3.15.12.min.js", "html2canvas-1.4.1.min.js", "tailwind-browser-4.3.3.min.js",
    ):
        f = vendor / name
        assert f.is_file() and f.stat().st_size > 1000, name


def test_csp_has_no_third_party_origins():
    from tools.dashboard import server

    for csp in (server._CSPMiddleware._CSP, server._CSPMiddleware._CSP_FRAMEABLE, server._CSPMiddleware._CSP_FRONT_PAGE):
        for directive in csp.split(";"):
            directive = directive.strip()
            if not directive.startswith(("script-src", "style-src", "default-src")):
                continue
            for source in directive.split()[1:]:
                assert source.startswith("'") or source in ("data:",), (
                    f"third-party origin {source!r} in CSP directive {directive!r}"
                )


def test_jspdf_cdn_output_modes_are_never_used():
    """The one CDN URL allowed in a vendored file is jsPDF's pdfobject
    loader, reached only through output('pdfobjectnewwindow' / 'pdfjsnewwindow').
    No dashboard surface may call those modes."""
    offenders = []
    for f in _scan_files():
        rel = f.relative_to(DASHBOARD).as_posix()
        if rel.startswith("static/vendor/") or rel == "tests" or "/tests/" in rel:
            continue
        text = f.read_text(errors="replace")
        if re.search(r"pdfobjectnewwindow|pdfjsnewwindow", text):
            offenders.append(rel)
    assert not offenders, f"jsPDF CDN-loading output modes used in: {offenders}"
