"""Every place that starts git by itself says which repository it runs in.

A copy that a session can write goes through ``agents.git_safe``, mostly by
``workspace_manager.git_at``. Whoever starts git directly stands in the list
below, under the kind of repository it is for. A new place that isn't there
fails this test.
"""
from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

PLACES = {
    "the way for copies itself": """
        agents/git_safe.py:_command agents/git_safe.py:_setting
        agents/workspace_manager.py:git_at agents/workspace_manager.py:_git_prepared""",
    "a copy as git_safe.lent shows it, or a scratch repository": """
        tools/dashboard/commit_verify.py:_git tools/dashboard/git_fetch.py:advertisement
        tools/dashboard/git_fetch.py:_upload_pack tools/disclosure/batches.py:_characters
        tools/disclosure/scan_key.py:_git tools/disclosure/verdicts.py:_git""",
    "a repository this process has just made": """
        agents/workspace_manager.py:_plain_git agents/workspace_manager.py:_bounded_patch tools/code_bundles.py:_git
        tools/dashboard/microvm_worktrees.py:_own tools/dashboard/microvm_worktrees.py:_origin_bundle
        tools/fleet/acceptance/node/s2_verify.py:""",
    "no repository": """
        agents/workspace_manager.py:_pending_patch_ids agents/workspace_manager.py:_who_commits tools/dashboard/microvm_worktrees.py:_branch_name
        tools/parity/probe.py:push_signed""",
    "the platform's own checkout": """
        agents/backfill_runs.py:_git_commit_epoch agents/dispatch_db.py:_git_diff_stats
        agents/dispatch_db.py:_git_commit_message agents/dispatch_db.py:_git_diff_stats_range
        agents/dispatcher.py:_git_here
        agents/git_status.py:_plain agents/launch_bundle.py:_tracked_files agents/platform_checkout.py:_config
        tools/dashboard/backfill_worktree_merges.py:get_shortstat
        tools/dashboard/backfill_worktree_merges.py:get_full_message
        tools/dashboard/backfill_worktree_merges.py:walk_master
        tools/dashboard/plugins/summary/asked.py:_git tools/dashboard/plugins/summary/overview.py:when
        tools/dashboard/plugins/summary/overview.py:provenance tools/dashboard/plugins/summary/projects.py:_resolver
        tools/dashboard/plugins/summary/projects.py:landed tools/dashboard/server.py:_code_at_start
        tools/dashboard/server.py:_current_headline_context tools/dashboard/server.py:_git
        tools/dashboard/server.py:_get_merge_health tools/dashboard/server.py:api_dispatch_trace
        tools/dashboard/software_update.py:_git tools/landing/routes.py:_master tools/landing/watch.py:_git
        tools/network/build_version.py:_git_rev tools/network/build_version.py:_git_commit_date""",
    "the host service's own checkout": """
        tools/fleet/hostsvc/software.py:_git tools/fleet/hostsvc/software.py:fetch
        tools/fleet/hostsvc/software.py:build""",
    "a command somebody runs in their own checkout, or a session or job in its container": """
        agents/capabilities/github/bin/worktree_repo.py:repo_name
        agents/librarians/disclosure_scanner/verify_commit.py:_git
        tools/agent_test/environment.py:workspace_fingerprint tools/agent_test/environment.py:_git_out
        tools/agent_test/environment.py:is_ancestor tools/agent_test/planning.py:changed_lines
        tools/agent_test/store.py:repository_root tools/agent_test/timing.py:_git
        tools/dashboard/plugins/summary/entrypoints/cli.py:_patch
        tools/fleet/acceptance/node/s1_scan.py:scan_git tools/git_mirror/refresh.py:git
        tools/graph/disclosure_cmd.py:git tools/graph/dispatch_cmd.py:_is_merged
        tools/graph/ingest.py:parse_git_log tools/graph/landing_cmd.py:git tools/graph/software_cmd.py:_git
        tools/graph/worktree_cmd.py:_git tools/parity/probe.py:land""",
}

#: Calls whose first word "git" starts nothing.
_NO_START = {"get", "which", "add_parser"}


def _starts(tree: ast.AST, name: str = ""):
    """The function (or "") around each command line that begins with git."""
    for node in ast.iter_child_nodes(tree):
        here = node.name if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) else name
        words = []
        if isinstance(node, (ast.List, ast.Tuple)):
            words = node.elts
        elif isinstance(node, ast.Call) and getattr(node.func, "attr", getattr(node.func, "id", "")) not in _NO_START:
            words = node.args
        if len(words) > 1 and isinstance(words[0], ast.Constant) and words[0].value == "git":
            yield here
        yield from _starts(node, here)


def test_every_place_that_starts_git_is_known():
    found = set()
    for top in ("agents", "tools"):
        for path in (ROOT / top).rglob("*.py"):
            rel = path.relative_to(ROOT)
            if "tests" not in rel.parts and not path.name.startswith(("test_", "conftest")):
                found |= {f"{rel}:{name}" for name in _starts(ast.parse(path.read_text()))}
    known = {place for places in PLACES.values() for place in places.split()}
    assert not found - known, "git started directly: use workspace_manager.git_at or agents.git_safe, or say where it runs"
    assert not known - found, "no longer there: take it out of the list"
