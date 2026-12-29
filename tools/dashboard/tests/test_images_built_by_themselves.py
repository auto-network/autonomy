"""Whose image recipes a computer builds by itself (image_builder.sweep)."""
import subprocess

import pytest

from agents import image_builder, organization_trust
from tools.graph import org_ops, settings_ops
from tools.graph.tests.settings_signing_harness import ORG, founded_org  # noqa: F401
from tools.graph.tests.test_organization_secret_authority import world  # noqa: F401


@pytest.fixture
def built(world, monkeypatch, tmp_path):  # noqa: F811
    """``built(who, full)``: *who* signs a recipe; what this computer, member
    A's, then builds by itself. *full*: the word for the organization, or an
    exception."""
    monkeypatch.setattr(image_builder, "too_little_space", lambda *a, **k: None)
    monkeypatch.setattr(org_ops, "persona_pub_for_org", lambda genesis: world.a.public_hex)

    def run(who, full):
        world.act_as(getattr(world, who), getattr(world, f"{who}_del"))
        settings_ops.write_by_key("autonomy.workspace.provision", 1, "tools",
                                  {"dockerfile": "FROM autonomy-session\nRUN true\n"}, org=ORG)
        world.act_as(world.a, world.a_del)

        def is_full(org):
            if isinstance(full, Exception):
                raise full
            return full
        monkeypatch.setattr(organization_trust, "is_full", is_full)
        commands = []

        def docker(command, **_):
            if command[:2] == ["docker", "build"] and "--help" not in command:
                commands.append(command)
            return subprocess.CompletedProcess(command, 0, stdout="sha256:" + "1" * 64 + "\n", stderr="")
        image_builder.sweep(repo_root=tmp_path, runner=docker, background=True, beside_tests=True)
        return len(commands)
    return run


@pytest.mark.parametrize("who, full, builds", [
    ("a", True, 1),
    ("b", True, 0),
    ("a", False, 0),
    ("b", False, 0),
    ("a", organization_trust.CantTell(ORG), 0),
])
def test_only_ones_own_recipe_of_a_trusted_organization(built, who, full, builds):
    assert built(who, full) == builds
