"""Drift control for the agent-first install primer (auto-2dt9b).

The primer at deploy/install/INSTALL.md instructs agents with concrete
commands and environment names. Those facts have owners elsewhere in the
repo — docker-compose.yml, DEPLOY.md, deploy/verify-image.sh,
tools/portability. This suite fails when the primer and its owners drift,
so the served instructions can never silently diverge from what the
checkout actually does.
"""

from __future__ import annotations

import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
INSTALL_DIR = REPO / "deploy" / "install"
PRIMER = (INSTALL_DIR / "INSTALL.md").read_text(encoding="utf-8")
COMPOSE = (REPO / "docker-compose.yml").read_text(encoding="utf-8")
DEPLOY_MD = (REPO / "DEPLOY.md").read_text(encoding="utf-8")


def test_env_names_exist_where_the_primer_says_they_do():
    for env in (
        "AUTONOMY_FIRST_ORG",
        "AUTONOMY_IMAGE",
        "AUTONOMY_BASE_IMAGE",
        "AUTONOMY_TAILWIND_URL",
        "DASHBOARD_TLS",
        "DASHBOARD_PORT",
    ):
        assert env in PRIMER, env
        assert env in COMPOSE, env
    # Compose does not pass AUTONOMY_INVITE through (auto-1orut tracks it), so no guide
    # tells a person to give it to an installation: it was lost without a word (SEEN
    # 2026-12-24). They paste the link in the set-up. When Compose passes it, both change.
    assert "AUTONOMY_INVITE" not in COMPOSE
    for guide in INSTALL_DIR.rglob("*.md"):
        assert not re.search(r"\bAUTONOMY_INVITE\b|--org-invite", guide.read_text(encoding="utf-8")), guide
    assert '"I have an invitation"' in PRIMER
    assert "<b>I have an invitation</b>" in (REPO / "tools/dashboard/templates/partials/welcome-walk.html").read_text(encoding="utf-8")
    assert "AUTONOMY_INVITE" in DEPLOY_MD
    assert "AUTONOMY_FLEET_INVITE" in PRIMER
    assert "AUTONOMY_FLEET_INVITE" in DEPLOY_MD
    assert "AUTONOMY_FLEET_INVITE" in COMPOSE
    assert "AUTONOMY_PERSONAL_PASSWORD_FILE" not in PRIMER
    assert "AUTONOMY_PERSONAL_PASSWORD_FILE" not in DEPLOY_MD


def test_referenced_scripts_and_tools_exist():
    assert "./deploy/verify-image.sh" in PRIMER
    assert (REPO / "deploy" / "verify-image.sh").is_file()
    assert "tools.portability snapshot" in PRIMER
    portability = (REPO / "tools" / "portability.py").read_text(encoding="utf-8")
    for sub in ("snapshot", "restore", "migrate-on-mount"):
        assert f'"{sub}"' in portability or f"'{sub}'" in portability


def test_mutual_exclusivity_claim_matches_deploy_md():
    assert "mutually exclusive" in PRIMER
    assert "mutually exclusive" in DEPLOY_MD


def test_every_install_link_in_the_primer_resolves():
    """Every /install/<doc> the primer links must exist in deploy/install/ —
    a served primer must never point an agent at a 404."""
    linked = set(re.findall(r"\]\(/install/([\w/.-]+\.md)\)", PRIMER))
    assert linked, "the primer links its sub-documents"
    for doc in sorted(linked):
        assert (INSTALL_DIR / doc).is_file(), f"primer links missing doc: {doc}"


def test_production_docs_do_not_advertise_a_server_side_password_handoff():
    assert "POST /api/identity/join" not in PRIMER
    assert "/api/identity/join" not in DEPLOY_MD
