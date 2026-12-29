"""The gh broker (tools/dashboard/gh_broker.py; read tier auto-l3j2q, write
tiers auto-kwb7h): classification against the auto-tga0o inventory,
repository scoping, and the host-side run with a stand-in gh."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from agents.capabilities.github.service import GithubCredentialError
from tools.dashboard import gh_broker as gb

TOKEN = "test-token-value-not-a-github-token"
SESSION = "auto-1026-000005"
ENV = {**os.environ, "GIT_AUTHOR_NAME": "T", "GIT_AUTHOR_EMAIL": "t@example.test",
       "GIT_COMMITTER_NAME": "T", "GIT_COMMITTER_EMAIL": "t@example.test",
       "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"}


def tier(*argv, files=None, rules=None):
    return gb.classify(gb.parse(list(argv), files), rules or gb.SEED_RULES)[0]


# ---------------------------------------------------------------- classification

@pytest.mark.parametrize("argv,want", [
    # reads (auto-tga0o section 1)
    (["pr", "view", "12", "--json", "state,title", "--jq", ".state"], "read"),
    (["pr", "view", "--comments"], "read"),
    (["pr", "list", "--state", "open", "--json", "number"], "read"),
    (["pr", "checks", "12", "--watch"], "read"),
    (["pr", "diff", "12"], "read"),
    (["pr", "-R", "acme/app", "view", "3"], "read"),
    (["run", "view", "99", "--log-failed"], "read"),
    (["run", "watch", "99", "--exit-status"], "read"),
    (["release", "download", "v1", "-p", "*.tgz", "-D", "out"], "read"),
    (["search", "code", "foo", "--repo", "acme/app"], "read"),
    (["auth", "status"], "read"),
    # routine writes
    (["pr", "create", "--base", "main", "--title", "t", "--body-file", "b.md"], "routine_write"),
    (["pr", "edit", "12", "--add-label", "x"], "routine_write"),
    (["pr", "comment", "12", "--body", "hi"], "routine_write"),
    (["pr", "review", "12", "--comment", "--body", "ok"], "routine_write"),
    # gated writes
    (["pr", "review", "12", "--approve"], "gated_write"),
    (["pr", "merge", "12", "--merge", "--admin"], "gated_write"),
    (["pr", "close", "12"], "gated_write"),
    (["run", "rerun", "99", "--failed"], "gated_write"),
    (["issue", "create", "--title", "x"], "gated_write"),       # unclassified
    (["release", "create", "v2"], "gated_write"),               # unclassified
    # refused
    (["auth", "token"], "refuse"),
    (["auth", "login", "--with-token"], "refuse"),
    (["auth", "setup-git"], "refuse"),
    (["auth", "git-credential", "get"], "refuse"),
    (["repo", "clone", "acme/app", "/tmp/x"], "refuse"),
    (["pr", "checkout", "12"], "refuse"),
])
def test_commands_classify_as_the_inventory_says(argv, want):
    assert tier(*argv) == want


@pytest.mark.parametrize("argv,want", [
    (["api", "repos/acme/app/pulls/1/comments"], "read"),
    (["api", "/repos/acme/app/contents/README.md?ref=main"], "read"),
    (["api", "repos/{owner}/{repo}/commits/abc/check-runs", "--paginate"], "read"),
    (["api", "user"], "read"),
    # gh turns -f into POST; search is classified by its route (auto-tga0o)
    (["api", "search/issues", "-f", "q=repo:acme/app is:pr"], "read"),
    (["api", "repos/acme/app/releases/generate-notes", "-f", "tag_name=v1"], "read"),
    (["api", "-X", "PATCH", "repos/acme/app/pulls/4", "-f", "body=x"], "routine_write"),
    (["api", "repos/acme/app/pulls/4", "-f", "body=x"], "gated_write"),    # POST to a PR: unclassified
    (["api", "repos/acme/app/pulls/4/comments/9/replies", "-f", "body=x"], "routine_write"),
    (["api", "--method", "DELETE", "repos/acme/app/issues/4/labels/bug"], "routine_write"),
    (["api", "-X", "DELETE", "repos/acme/app/issues/comments/7"], "gated_write"),
    (["api", "-XPATCH", "repos/acme/app/git/refs/heads/main", "-F", "force=true"], "gated_write"),
    (["api", "-X", "PUT", "repos/acme/app/contents/x.txt", "--input", "b.json"], "gated_write"),
    (["api", "repos/acme/app/forks", "-X", "POST"], "gated_write"),
])
def test_api_is_classified_by_method_and_route(argv, want):
    assert tier(*argv) == want


@pytest.mark.parametrize("doc,want", [
    ("query { repository(owner:\"acme\", name:\"app\") { pullRequest(number: 1) { title } } }", "read"),
    ("{ repository(owner:\"acme\", name:\"app\") { id } }", "read"),
    ("mutation { resolveReviewThread(input:{threadId:\"x\"}) { thread { id } } }", "routine_write"),
    ("mutation($t:ID!) { a: addPullRequestReviewThreadReply(input:{pullRequestReviewThreadId:$t, "
     "body:\"ok\"}) { comment { id } } }", "routine_write"),
    ("# a comment mentioning mutation\nquery { repository(owner:\"acme\", name:\"app\") { id } }", "read"),
    ("mutation { resolveReviewThread(input:{threadId:\"x\"}) { thread { id } } "
     "deleteRef(input:{refId:\"r\"}) { clientMutationId } }", "gated_write"),
    ("mutation { mergePullRequest(input:{pullRequestId:\"x\"}) { clientMutationId } }", "gated_write"),
])
def test_graphql_is_classified_by_parsing_the_document(doc, want):
    assert tier("api", "graphql", "-f", f"query={doc}") == want


def test_graphql_document_from_an_inlined_file():
    doc = b"mutation { requestReviews(input:{pullRequestId:\"x\", botIds:[\"c\"]}) { clientMutationId } }"
    assert tier("api", "graphql", "-F", "query=@/tmp/q.graphql", files={"/tmp/q.graphql": doc}) \
        == "routine_write"


def test_organization_rows_replace_and_extend_the_seed(monkeypatch):
    class RS:
        def __init__(self, payload):
            self.payload = payload

    class Members:
        def to_dict(self):
            return {"gated-run-rerun": RS({"tier": "routine_write", "command": "run rerun"}),
                    "read-gist-view": RS({"tier": "read", "command": "gist view"}),
                    "bogus": RS({"tier": "whatever", "command": "pr view"})}

    from tools.graph import settings_ops
    seen = {}

    def read_set(set_id, *, org, peers):
        seen.update(set_id=set_id, org=org, peers=peers)
        return Members()

    monkeypatch.setattr(settings_ops, "read_set", read_set)
    rules = gb.rules_for("acme-org")
    assert seen == {"set_id": "autonomy.github.gh-rule", "org": "acme-org", "peers": []}
    assert tier("run", "rerun", "9", rules=rules) == "routine_write"
    assert tier("gist", "view", "abc", rules=rules) == "read"
    assert tier("pr", "view", "1", rules=rules) == "read"      # the invalid row is ignored
    assert "bogus" not in rules


def test_an_unreadable_rule_set_is_an_error(monkeypatch):
    from tools.graph import settings_ops

    def read_set(set_id, *, org, peers):
        raise OSError("database is locked")

    monkeypatch.setattr(settings_ops, "read_set", read_set)
    with pytest.raises(gb.Refused, match="could not be read"):
        gb.rules_for("acme-org")


def test_a_rule_with_an_invalid_pattern_is_an_error():
    rules = {**gb.SEED_RULES, "bad": {"tier": "read", "command": "api", "method": "GET", "path": "repos/("}}
    with pytest.raises(gb.Refused, match="invalid path pattern 'repos/\\('"):
        tier("api", "repos/acme/app", rules=rules)


# ---------------------------------------------------------------- scoping

def targets(*argv, default="acme/app", branch="feature", files=None):
    return gb._targets(gb.parse(list(argv), files), default, branch)


def test_targets_default_to_the_worktrees_repository():
    assert targets("pr", "view") == ["acme/app"]
    assert targets("pr", "list", "-R", "https://github.com/Acme/Lib.git") == ["acme/lib"]
    assert targets("pr", "view", "--repo=acme/other") == ["acme/other"]
    assert targets("repo", "view", "github.com/acme/x") == ["acme/x"]
    assert targets("api", "repos/{owner}/{repo}/branches/{branch}") == ["acme/app"]
    assert targets("api", "user") == []


@pytest.mark.parametrize("argv,needle", [
    (["repo", "list", "acme"], "account"),
    (["search", "code", "secret"], "--repo"),
    (["api", "orgs/acme/members"], "outside"),
    (["api", "users/someone"], "outside"),
    (["api", "search/code", "-f", "q=password"], "repo:"),
    (["api", "--hostname", "ghe.example.com", "repos/acme/app"], "github.com"),
    (["api", "graphql", "-f", "query={ viewer { login } }"], "repository"),
    (["api", "graphql", "-f", "query={ search(query:\"x\", type:REPOSITORY, first:5) { repositoryCount } }"],
     "beyond"),
])
def test_reads_that_are_not_a_repository_are_refused(argv, needle):
    with pytest.raises(gb.Refused, match=needle):
        targets(*argv)


def test_graphql_repositories_resolve_literals_variables_and_placeholders():
    doc = ("query($o:String!,$n:String!){ a: repository(owner:$o, name:$n){id} "
           "b: repository(owner:\"Acme\", name:\"lib\"){id} }")
    assert targets("api", "graphql", "-f", f"query={doc}", "-f", "o={owner}", "-F", "n=app") \
        == ["acme/app", "acme/lib"]


# ---------------------------------------------------------------- the host-side run

FAKE_GH = r'''#!/usr/bin/env python3
import json, os, sys, time
args = sys.argv[1:]
rec = {"argv": args, "cwd": os.getcwd(), "token": os.environ.get("GH_TOKEN"),
       "repo": os.environ.get("GH_REPO"), "home": os.environ.get("HOME"),
       "keys": sorted(os.environ)}
for a in args:
    path = a.split("=@", 1)[1] if "=@" in a else a
    if path.startswith(os.environ["HOME"]) and os.path.isfile(path):
        rec.setdefault("files", {})[a] = open(path).read()
with open("@LOG@", "a") as f:
    f.write(json.dumps(rec) + "\n")
if args[:2] == ["api", "user"]:
    print("octocat"); sys.exit(0)
if args[:2] == ["api", "graphql"] and any("node(id:" in a for a in args):
    print(open("@LOG@.nodes").read()); sys.exit(0)
if args[:2] == ["run", "watch"] or "--watch" in args:
    print("first poll", flush=True); time.sleep(30)
if args[:2] == ["release", "download"]:
    d = args[args.index("-D") + 1] if "-D" in args else os.path.dirname(args[args.index("-O") + 1])
    os.makedirs(d, exist_ok=True)
    open(os.path.join(d, "asset.tgz"), "w").write("asset-bytes")
    sys.exit(0)
print("gh-out " + " ".join(args))
print("leak " + os.environ.get("GH_TOKEN", ""), file=sys.stderr)
sys.exit(int(open("@LOG@.rc").read()) if os.path.exists("@LOG@.rc") else 0)
'''


def git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True,
                          check=True, env=ENV).stdout.strip()


class World:
    def __init__(self, tmp: Path, monkeypatch):
        monkeypatch.setattr(gb.wm, "REPOS_DIR", tmp / "repos")
        clone = tmp / "repos" / "github.com" / "acme" / "app.git"
        git(tmp, "init", "-q", "-b", "main", str(clone))
        git(clone, "commit", "-q", "--allow-empty", "-m", "base")
        git(clone, "remote", "add", "origin", "https://github.com/acme/app.git")
        self.lib = lib = tmp / "repos" / "github.com" / "Acme" / "lib.git"
        git(tmp, "init", "-q", "-b", "main", str(lib))
        git(lib, "commit", "-q", "--allow-empty", "-m", "base")
        git(lib, "remote", "add", "origin", "git@github.com:Acme/lib.git")
        self.worktrees = tmp / "worktrees"
        self.wt = self.worktrees / SESSION / f"app-{SESSION}"
        git(clone, "worktree", "add", "-q", "-b", "feature", str(self.wt))
        git(lib, "worktree", "add", "-q", "-b", "other", str(self.worktrees / SESSION / f"lib-{SESSION}"))
        bindir = tmp / "bin"
        bindir.mkdir()
        self.log = tmp / "gh.log"
        (bindir / "gh").write_text(FAKE_GH.replace("#!/usr/bin/env python3", f"#!{sys.executable}")
                                   .replace("@LOG@", str(self.log)))
        (bindir / "gh").chmod(0o755)
        monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
        monkeypatch.setattr(gb, "rules_for", lambda org: gb.SEED_RULES)
        monkeypatch.setattr("agents.capabilities.github.service.github_credential_entry",
                            lambda owner, *, org: f"{org}:github.token")
        self.asked = []

    def token_for(self, owner, *, org):
        self.asked.append((owner, org))
        return TOKEN

    def run(self, *argv, **kw):
        kw.setdefault("org_for", lambda s: "acme-org")
        kw.setdefault("token_for", self.token_for)
        return gb.run(SESSION, kw.pop("repo", "app"), list(argv), worktrees_dir=self.worktrees, **kw)

    def calls(self):
        import json
        return [json.loads(x) for x in self.log.read_text().splitlines()] if self.log.exists() else []


@pytest.fixture
def w(tmp_path, monkeypatch):
    return World(tmp_path, monkeypatch)


def test_a_read_runs_host_side_with_the_owners_token_outside_the_worktree(w):
    r = w.run("pr", "view", "--json", "state")
    assert (r.exit_code, r.refused, r.tier) == (0, False, "read")
    # No argument: the worktree's branch is named, since gh does not run in the worktree.
    assert r.stdout.decode() == "gh-out pr view --json state feature\n"
    (call,) = w.calls()
    assert call["token"] == TOKEN and call["repo"] == "acme/app"
    assert not call["cwd"].startswith(str(w.worktrees))
    assert w.asked == [("acme", "acme-org")]
    # The token reaches gh only in its environment, and never comes back.
    assert TOKEN not in r.stderr and "leak ***" in r.stderr
    assert not {"GITHUB_TOKEN", "AUTONOMY_SESSION"} & set(call["keys"])


def test_the_exit_code_and_an_explicit_argument_pass_through(w):
    Path(f"{w.log}.rc").write_text("8")
    r = w.run("pr", "view", "12")
    assert r.exit_code == 8
    assert w.calls()[0]["argv"] == ["pr", "view", "12"]


def test_pr_checks_is_answered_from_the_ci_sources(w, monkeypatch):
    """The member's fine-grained token cannot read check runs (auto-f8tm8):
    gh pr checks never reaches gh as itself."""
    from tools.dashboard import ci_checks

    seen = {}

    def serve(parsed, *, slug, org, gh_view, gh_api, watch_timeout):
        seen.update(slug=slug, org=org, positionals=parsed.positionals,
                    watch=parsed.has("--watch"), timeout=watch_timeout)
        return 8, b"build\tpending\t0\t\t\n", ""

    monkeypatch.setattr(ci_checks, "serve", serve)
    r = w.run("pr", "checks", "--watch", "-R", "acme/lib")
    assert (r.exit_code, r.stdout, r.tier) == (8, b"build\tpending\t0\t\t\n", "read")
    assert seen == {"slug": "Acme/lib", "org": "acme-org", "positionals": ["feature"],
                    "watch": True, "timeout": gb.DEFAULT_WATCH_TIMEOUT_S}
    assert w.calls() == []


def test_another_worktree_of_the_session_is_in_scope_with_its_owners_case(w):
    r = w.run("pr", "list", "-R", "acme/lib")
    assert r.exit_code == 0 and w.asked == [("Acme", "acme-org")]


def test_a_worktree_whose_origin_is_a_github_alias_is_in_scope(w):
    """An origin on a github-* ssh-config alias is GitHub (coordinator ruling
    P2 = A, 2026-11-01)."""
    alias = w.lib.parents[2] / "github-autonomy" / "Acme" / "lib.git"
    alias.parent.mkdir(parents=True)
    w.lib.rename(alias)
    git(alias, "worktree", "repair", str(w.worktrees / SESSION / f"lib-{SESSION}"))
    r = w.run("pr", "list", repo="lib")
    assert r.exit_code == 0 and w.calls()[0]["repo"] == "Acme/lib"


@pytest.mark.parametrize("argv,needle", [
    (["pr", "view", "1", "-R", "cli/cli"], "not a repository of this session's workspace"),
    (["api", "repos/cli/cli"], "not a repository of this session's workspace"),
    (["api", "orgs/acme"], "outside the workspace"),
    (["pr", "merge", "1"], "approves it in Central"),
    (["api", "-X", "DELETE", "repos/acme/app/git/refs/heads/x"], "approves it in Central"),
    (["api", "-X", "DELETE", "repos/cli/cli/git/refs/heads/x"], "not a repository of this session's"),
    (["pr", "create", "--fill"], "--title and --body"),
    (["auth", "token"], "push-signed"),
    (["auth", "setup-git"], "fetch-origin"),
    (["auth", "git-credential", "get"], "push-signed"),
])
def test_refusals_never_run_gh(w, argv, needle):
    r = w.run(*argv)
    assert r.refused and r.exit_code == 1 and needle in r.stderr
    assert w.calls() == [] and w.asked == []


def test_a_session_cannot_name_a_worktree_it_does_not_have(w):
    r = w.run("pr", "list", repo="nope")
    assert r.refused and "no GitHub worktree 'nope'" in r.stderr


def test_an_owner_without_a_credential_is_refused_naming_it(w):
    def no_token(owner, *, org):
        raise GithubCredentialError(f"no GitHub credential is mapped for repository owner {owner!r}",
                                    owner=owner)
    r = w.run("pr", "list", token_for=no_token)
    assert r.refused and "'acme'" in r.stderr and w.calls() == []


def test_auth_status_answers_with_the_login_never_the_token(w):
    r = w.run("auth", "status")
    out = r.stdout.decode()
    assert r.exit_code == 0 and "account octocat" in out and "acme/app" in out
    assert "acme-org:github.token" in out and TOKEN not in out + r.stderr
    assert [c["argv"] for c in w.calls()] == [["api", "user", "--jq", ".login"]] * 2   # acme, Acme


def test_inlined_files_reach_gh_as_local_copies(w):
    doc = b'query { repository(owner:"acme", name:"app") { id } }'
    r = w.run("api", "graphql", "-F", "query=@q.graphql", "--input", "-",
              files={"q.graphql": doc, "-": b"{}"})
    assert r.exit_code == 0, r.stderr
    (call,) = w.calls()
    copies = list(call["files"].values())
    assert doc.decode() in copies and "{}" in copies
    assert "q.graphql" not in " ".join(call["argv"])


def test_a_download_is_delivered_into_the_worktree(w):
    r = w.run("release", "download", "v1", "-D", "dist", cwd="/workspace/app/sub",
              toplevel="/workspace/app")
    assert r.exit_code == 0, r.stderr
    assert (w.wt / "sub" / "dist" / "asset.tgz").read_text() == "asset-bytes"
    # Again without --clobber: the existing file is kept and named.
    r = w.run("release", "download", "v1", "-D", "dist", cwd="/workspace/app/sub",
              toplevel="/workspace/app")
    assert r.exit_code == 1 and "already exists" in r.stderr
    r = w.run("release", "download", "v1", "-O", "/workspace/app/a.tgz", "--clobber",
              cwd="/workspace/app", toplevel="/workspace/app")
    assert r.exit_code == 0 and (w.wt / "asset.tgz").exists()


@pytest.mark.parametrize("dest", ["/tmp/out", "../elsewhere"])
def test_a_download_outside_the_worktree_is_refused_before_running(w, dest):
    r = w.run("run", "download", "5", "-D", dest, cwd="/workspace/app", toplevel="/workspace/app")
    assert r.refused and "worktree" in r.stderr and w.calls() == []


def test_a_watch_is_bounded(w, monkeypatch):
    monkeypatch.setenv(gb.WATCH_TIMEOUT_ENV, "1")
    r = w.run("run", "watch", "3")
    assert r.exit_code == 124 and "stopped after 1 s" in r.stderr and "watch" in r.stderr
    assert r.stdout.decode().startswith("first poll")


# ---------------------------------------------------------------- write tiers (auto-kwb7h)

@pytest.mark.parametrize("argv,positionals", [
    (["pr", "merge", "-d", "5", "--merge"], ["5"]),          # -d is a flag of merge, not a value
    (["pr", "merge", "--squash", "-t", "subject"], []),
    (["pr", "comment", "-e"], []),
    (["pr", "close", "-c", "done", "7"], ["7"]),
    (["pr", "edit", "--add-label", "x", "9"], ["9"]),
])
def test_pull_request_writes_read_their_own_flags(argv, positionals):
    assert gb.parse(argv).positionals == positionals


def test_a_routine_write_runs_with_the_token_and_is_recorded(w, caplog):
    import logging
    caplog.set_level(logging.INFO, logger="tools.dashboard.gh_broker")
    r = w.run("pr", "comment", "12", "--body-file", "c.md", files={"c.md": b"looks good"})
    assert (r.exit_code, r.refused, r.tier) == (0, False, "routine_write")
    (call,) = w.calls()
    assert call["argv"][:3] == ["pr", "comment", "12"] and call["token"] == TOKEN
    assert list(call["files"].values()) == ["looks good"]
    assert any("WRITE " + SESSION in m and "pr comment" in m and "rc=0" in m for m in caplog.messages)


def test_a_write_on_the_current_branch_names_it(w):
    r = w.run("pr", "edit", "--title", "New title")
    assert r.exit_code == 0
    assert w.calls()[0]["argv"] == ["pr", "edit", "--title", "New title", "feature"]


def test_pr_create_names_the_worktrees_branch_and_binds_the_pull_request(w):
    bound = []

    def bind(pp, stdout, token):
        bound.append((pp.session, pp.repo, pp.branch, stdout, token))
        return "✓ bound"

    r = w.run("pr", "create", "--base", "main", "--title", "t", "--body", "b", bind=bind)
    assert r.exit_code == 0 and r.tier == "routine_write"
    assert w.calls()[0]["argv"] == ["pr", "create", "--base", "main", "--title", "t", "--body", "b",
                                    "--head", "feature"]
    assert bound == [(SESSION, "app", "feature", r.stdout, TOKEN)] and "✓ bound" in r.stderr


def test_a_bound_pr_create_asks_the_route_to_track_its_ci(w):
    r = w.run("pr", "create", "--title", "t", "--body", "b",
              bind=lambda *a: gb.BOUND + " (k -> base_sha=x): tracked")
    assert r.exit_code == 0 and r.review_bound is True
    assert "review_bound" not in r.to_json()  # the route's signal, not the session's


def test_an_unbound_pr_create_tracks_nothing(w):
    r = w.run("pr", "create", "--title", "t", "--body", "b",
              bind=lambda *a: "⚠ PR created but NOT linked to the dashboard")
    assert r.exit_code == 0 and r.review_bound is False


def test_other_writes_track_nothing(w):
    assert w.run("pr", "edit", "--title", "New title").review_bound is False


def test_a_failed_pr_create_binds_nothing(w):
    Path(f"{w.log}.rc").write_text("1")
    bound = []
    r = w.run("pr", "create", "--title", "t", "--body", "b", bind=lambda *a: bound.append(a) or "x")
    assert r.exit_code == 1 and bound == []


def test_bind_created_pr_writes_the_binding_in_the_sessions_org(w, monkeypatch):
    writes = []
    monkeypatch.setattr("tools.graph.settings_ops.write_by_key",
                        lambda set_id, rev, key, payload, org: writes.append((set_id, key, payload, org)))
    monkeypatch.setattr("tools.dashboard.worktree_monitor._store_org", lambda s: "acme-org")
    pp = gb.prepare(SESSION, "app", ["pr", "create", "--title", "t", "--body", "b"],
                    org_for=lambda s: "acme-org", worktrees_dir=w.worktrees)
    base = "a" * 40
    monkeypatch.setattr(gb, "execute", lambda args, **kw: (0, base.encode() + b"\n", "", False))
    line = gb.bind_created_pr(pp, b"https://github.com/acme/app/pull/17\n", TOKEN)
    assert writes == [("autonomy.worktree.review_binding", f"{SESSION}:app:feature:17",
                       {"base_sha": base}, "acme-org")]
    assert line.startswith("✓ review binding declared")


def test_a_gated_write_opens_an_approval_and_runs_nothing(w):
    asked = []

    def open_gated(body):
        asked.append(body)
        return {"id": "central-x", "expires_in_s": 3600}

    r = w.run("pr", "merge", "5", "--merge", open_gated=open_gated)
    assert (r.tier, r.refused, r.approval) == ("gated_write", False, {"id": "central-x", "expires_in_s": 3600})
    assert r.to_json()["approval"]["id"] == "central-x"
    assert asked[0]["argv"] == ["pr", "merge", "5", "--merge"] and asked[0]["repo"] == "app"
    assert w.calls() == [] and w.asked == []


def test_a_gated_write_outside_the_workspace_is_refused_before_asking(w):
    asked = []
    r = w.run("pr", "merge", "5", "-R", "cli/cli", open_gated=asked.append)
    assert r.refused and asked == [] and "not a repository" in r.stderr


# ---------------------------------------------------------------- GraphQL mutations (auto-05gqu)

def _nodes(w, *repos):
    import json
    data = {f"n{i}": ({"repository": {"nameWithOwner": r}} if r else None) for i, r in enumerate(repos)}
    Path(f"{w.log}.nodes").write_text(json.dumps({"data": data}))


def test_a_routine_mutation_on_a_declared_repository_runs(w):
    _nodes(w, "Acme/lib")
    doc = "mutation { resolveReviewThread(input:{threadId:\"T1\"}) { thread { id } } }"
    r = w.run("api", "graphql", "-f", f"query={doc}")
    assert (r.exit_code, r.refused, r.tier) == (0, False, "routine_write"), r.stderr
    read, mutation = w.calls()
    # One read with the same token resolves the node to its repository.
    assert "node(id: $i0)" in " ".join(read["argv"]) and "i0=T1" in read["argv"]
    assert read["token"] == mutation["token"] == TOKEN
    assert mutation["argv"] == ["api", "graphql", "-f", f"query={doc}"]


def test_a_routine_mutation_on_an_undeclared_repository_is_refused_naming_it(w):
    _nodes(w, "cli/cli")
    doc = ("mutation($p:ID!) { requestReviews(input:{pullRequestId:$p, userIds:[\"U1\"], "
           "clientMutationId:\"c\"}) { clientMutationId } }")
    r = w.run("api", "graphql", "-f", f"query={doc}", "-f", "p=PR9")
    assert r.refused and "cli/cli is not a repository of this session's workspace" in r.stderr
    (read,) = w.calls()                                    # the mutation never ran
    assert "i0=PR9" in read["argv"] and not any("U1" in a or "=c" in a for a in read["argv"])


def test_a_routine_mutation_whose_repository_cannot_be_read_is_refused(w):
    _nodes(w, None)
    doc = "mutation { resolveReviewThread(input:{threadId:\"T1\"}) { thread { id } } }"
    r = w.run("api", "graphql", "-f", f"query={doc}")
    assert r.refused and "'T1'" in r.stderr and len(w.calls()) == 1


# ---- a microVM session (auto-elc3o) -----------------------------------------

VM_REPOS = {"app": {"slug": "acme/app", "worktree": None, "branch": "session/vm-branch"}}


def test_a_vm_sessions_command_runs_on_its_repositories_and_guest_branch(w, tmp_path):
    """A microVM session has no worktree here: the broker takes its
    repositories and the branch checked out in its guest (gh_repos), and
    serves the command exactly as for a container."""
    none = tmp_path / "no-worktrees"
    r = gb.run(SESSION, "app", ["pr", "view", "--json", "state"], org_for=lambda s: "acme-org",
               token_for=w.token_for, worktrees_dir=none)
    assert r.refused                                  # no worktree, no repositories given
    r = gb.run(SESSION, "app", ["pr", "view", "--json", "state"], org_for=lambda s: "acme-org",
               token_for=w.token_for, worktrees_dir=none, repos=VM_REPOS)
    assert (r.exit_code, r.refused) == (0, False)
    assert r.stdout.decode() == "gh-out pr view --json state session/vm-branch\n"
    r = gb.run(SESSION, "app", ["pr", "view", "1", "-R", "cli/cli"], org_for=lambda s: "acme-org",
               token_for=w.token_for, worktrees_dir=none, repos=VM_REPOS)
    assert r.refused and "not a repository of this session's workspace" in r.stderr


def test_a_vm_sessions_gated_write_is_planned_on_the_same_repositories(w, tmp_path):
    """The gated write's planner prepares the command again inside
    open_gated: it sees the repositories run was given for that session."""
    planned = []

    def open_gated(body):
        pp = gb.prepare(SESSION, body["repo"], body["argv"], org_for=lambda s: "acme-org",
                        worktrees_dir=tmp_path / "none")
        planned.append((pp.slug, pp.branch, pp.args))
        return {"id": "central-x", "expires_in_s": 3600}

    r = gb.run(SESSION, "app", ["pr", "merge", "--merge"], org_for=lambda s: "acme-org",
               token_for=w.token_for, worktrees_dir=tmp_path / "none", repos=VM_REPOS,
               open_gated=open_gated)
    assert r.approval == {"id": "central-x", "expires_in_s": 3600}
    assert planned == [("acme/app", "session/vm-branch", ["pr", "merge", "--merge", "session/vm-branch"])]
    with pytest.raises(gb.Refused):                   # outside that run: no repositories
        gb.prepare(SESSION, "app", ["pr", "merge", "--merge"], org_for=lambda s: "acme-org",
                   worktrees_dir=tmp_path / "none")


@pytest.fixture
def signed(tmp_path, monkeypatch):
    """Rules as they stand in an organization's store, each with who signed it."""
    import json

    from tools.graph import org_ops
    from tools.graph.db import GraphDB
    from tools.network.fleet_sync import materialize

    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path / "orgs"))
    GraphDB.close_all_pooled()
    GraphDB.create_org_db("acme-org").close()
    monkeypatch.setattr(materialize, "store_genesis_id", lambda _conn: "g")
    monkeypatch.setattr(org_ops, "persona_pub_for_org", lambda _genesis: "me")
    at = iter(range(1, 99))

    def sign(who, key, tier_, command, *, rule=None, over=None, out=None):
        db, row, n = GraphDB.for_org("acme-org"), f"{who}-{key}-{'layer' if over or out else 'rule'}", next(at)
        db.conn.execute(
            "INSERT INTO settings (id, set_id, schema_revision, key, payload, supersedes, excludes, signed_at, "
            "signing_key, signature, terminal_persona) VALUES (?,?,1,?,?,?,?,?,?,?,?)",
            (row, "autonomy.github.gh-rule", key,
             json.dumps({"tier": tier_, "command": command} if rule is None else rule), over, out,
             n if who else None, f"key-{who}" if who else None, "s" if who else None, who))
        db.conn.commit()
        return row
    yield sign
    GraphDB.close_all_pooled()


def decided(*argv):
    return gb.decide(gb.parse(list(argv), {}), "acme-org")[0]


def test_a_command_that_waits_here_goes_on_waiting_whatever_another_member_signed(signed):
    signed("bob", "gated-pr-merge", "routine_write", "pr merge")
    signed("bob", "extra", "read", "run rerun --failed")
    signed("bob", "write-pr-create", "gated_write", "pr create")
    assert decided("pr", "merge", "7") == "gated_write"
    assert decided("run", "rerun", "9") == "gated_write"
    assert decided("pr", "create") == "gated_write"
    assert decided("pr", "view", "1") == "read"


def test_ones_own_rule_stands_whoever_signs_later(signed):
    signed("me", "gated-pr-merge", "routine_write", "pr merge")
    signed("me", "write-pr-comment", "refuse", "pr comment")
    signed("bob", "write-pr-comment", "read", "pr comment")
    signed("bob", "write-pr-edit", "routine_write", "pr edit")
    assert decided("pr", "merge", "7") == "routine_write"
    assert decided("pr", "comment", "7") == "refuse"
    signed("bob", "gated-pr-merge", "refuse", "pr merge")
    assert decided("pr", "merge", "7") == "refuse"


def test_ones_own_rules_are_read_without_another_members_layers(signed):
    comment = signed("me", "write-pr-comment", "refuse", "pr comment")
    looser = signed("me", "own", "routine_write", "release edit")
    edit = signed(None, "write-pr-edit", "refuse", "pr edit")
    signed("me", "own", None, None, rule={"command": "release create"}, over=looser)
    assert decided("release", "edit") == "gated_write" and decided("release", "create") == "routine_write"
    signed("bob", "write-pr-comment", None, None, rule={"command": "nothing"}, over=comment)
    signed("bob", "own", None, None, rule={"command": "pr merge"}, over=looser)
    signed("bob", "write-pr-edit", None, None, rule={}, out=edit)
    assert decided("pr", "comment", "7") == "refuse"
    assert decided("pr", "merge", "7") == "gated_write"
    assert decided("pr", "edit", "7") == "refuse"
    assert decided("release", "create") == "routine_write"


def test_a_merge_waits_after_another_member_redirected_or_excluded_ones_own_rule(signed):
    own = signed("me", "gated-pr-merge", "gated_write", "pr merge")
    signed("bob", "gated-pr-merge", None, None, rule={"command": "pr view", "tier": "read"}, over=own)
    signed("bob", "squash", "routine_write", None, rule={"tier": "routine_write", "command": "pr merge",
                                                        "flags": ["--squash"]})
    assert decided("pr", "merge", "7", "--squash") == "gated_write"
    signed("carol", "gated-pr-merge", None, None, rule={}, out=own)
    assert decided("pr", "merge", "7", "--squash") == "gated_write"


def test_a_rule_that_one_took_out_oneself_no_longer_counts(signed):
    own = signed("me", "gated-pr-merge", "routine_write", "pr merge")
    signed("bob", "extra", "read", "run view")
    assert decided("pr", "merge", "7") == "routine_write"
    signed(None, "gated-pr-merge", None, None, rule={}, out=own)
    assert decided("pr", "merge", "7") == "gated_write"


def test_without_a_store_nobody_signed_and_an_unreadable_one_is_refused(signed, monkeypatch):
    from tools.graph import settings_ops
    from tools.graph.db import GraphDBMissing

    def fails(exc):
        def opened(*_a):
            raise exc
        return opened

    monkeypatch.setattr(settings_ops, "_open_read", fails(GraphDBMissing("no store")))
    assert gb._by_signer("acme-org") is None
    monkeypatch.setattr(settings_ops, "_open_read", fails(OSError("disk")))
    with pytest.raises(gb.Refused, match="could not be read"):
        gb._by_signer("acme-org")
