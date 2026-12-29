"""The gh broker: a session's ``gh`` runs in its dashboard with the member's
own token (read tier auto-l3j2q, write tiers auto-kwb7h; design
graph://96a69f45-524, F2 and F4; tiers from the auto-tga0o inventory).

A session that holds no GitHub credential forwards each ``gh`` command line to
its dashboard (agents/capabilities/github/bin/gh-broker). The broker
classifies it with the rules of ``autonomy.github.gh-rule#1`` (the auto-tga0o
seed below, which the organization's rows replace or extend; anything no rule
matches is a gated write), and, only for repositories of the session's own
worktrees, with the token ``autonomy.github.credential`` maps the
repository's owner to (auto-0zlbj):

- runs a read here;
- runs a routine write here (the pull-request loop: create, edit, comment,
  ready, review comments and replies, reviewers, labels) and records it in
  the log; a pull request it creates is bound to the session's worktree row
  for tracking, as the gh shim's ``declare-review-binding.sh`` does;
- stages a gated write (merge, close, approve, rerun, ref and settings
  changes, anything unclassified) as a ``github_write`` Central approval
  (github_write_central.py) that runs it once when the member grants it;
- refuses credential and local-auth commands, naming push-signed and
  fetch-origin.

gh runs in an empty directory with ``GH_REPO`` set, never in the session's
worktree: the worktree's git configuration is writable by the session, and
this process holds the token. A command that would read the current branch
from the worktree is given the branch explicitly (``--head`` for pr create).
Files a session names (``--input``, ``-F field=@file``, ``--body-file``)
arrive inlined in the request. Downloads land in the session's worktree; a
watch is bounded.

A routine GraphQL mutation names its objects by node id: before it runs, one
read with the same token resolves each id to its repository, and a repository
the workspace does not declare refuses it (graph://96a69f45-524 comment
c58f3bf6).
"""

from __future__ import annotations

import base64
import contextvars
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path

from agents import workspace_manager as wm

logger = logging.getLogger(__name__)

READ_TIMEOUT_S = 120
WATCH_TIMEOUT_ENV = "AUTONOMY_GH_BROKER_WATCH_TIMEOUT_S"
DEFAULT_WATCH_TIMEOUT_S = 600

TIERS = ("read", "routine_write", "gated_write", "refuse")
PREFIX = "gh (dashboard broker)"

WRITE_TIMEOUT_S = 300
GATED_UNAVAILABLE = (
    "`gh {command}` is a consequential write: it runs only after the member approves it "
    "in Central, and this request could not ask for that approval. Nothing was sent to "
    "GitHub.")
FILL_MESSAGE = (
    "--fill reads the local repository, and gh runs in the dashboard, not in this "
    "worktree: pass --title and --body (or --body-file) instead.")
AUTH_MESSAGE = (
    "this session holds no GitHub credential: gh runs in the dashboard with the member's "
    "own token. Push a branch with push-signed, fetch with fetch-origin; `gh auth status` "
    "shows whose token the dashboard uses.")

_R = r"repos/[^/]+/[^/]+"


def _rule(tier, command, **kw):
    return {"tier": tier, "command": command, **kw}


#: The auto-tga0o inventory as rules (its comment is the source; keys are rule ids).
SEED_RULES: dict[str, dict] = {
    # gh subcommands: reads
    **{f"read-{c.replace(' ', '-')}": _rule("read", c) for c in (
        "pr view", "pr list", "pr checks", "pr diff", "pr status", "run view", "run list",
        "run watch", "repo view", "repo list", "search code", "search prs", "search repos",
        "search issues", "search commits", "label list", "release list", "release view",
        "release download", "run download", "issue list", "issue view", "secret list",
        "workflow list", "workflow view", "auth status")},
    # routine writes: the pull-request loop
    **{f"write-{c.replace(' ', '-')}": _rule("routine_write", c) for c in (
        "pr create", "pr edit", "pr comment", "pr ready", "pr review")},
    # gated writes that occurred (anything unlisted is gated too)
    "gated-pr-review-approve": _rule("gated_write", "pr review", flags=["--approve", "-a"]),
    **{f"gated-{c.replace(' ', '-')}": _rule("gated_write", c) for c in (
        "pr merge", "pr close", "run rerun", "workflow run", "repo fork", "repo sync",
        "repo create", "gist create")},
    # refused outright
    "refuse-auth": _rule("refuse", "auth", message=AUTH_MESSAGE),
    "refuse-repo-clone": _rule("refuse", "repo clone", message=(
        "the workspace's repositories are already checked out in this session; refresh "
        "them with fetch-origin. Another repository is outside this session's workspace.")),
    "refuse-pr-checkout": _rule("refuse", "pr checkout", message=(
        "run fetch-origin, then `git checkout <branch>` (the branch is "
        "`gh pr view <n> --json headRefName`).")),
    # gh api: reads, by route (gh turns -f into POST, so search is any method)
    "api-get-repo": _rule("read", "api", method="GET", path=rf"{_R}(/.*)?"),
    "api-get-account": _rule("read", "api", method="GET", path=r"user|rate_limit|meta"),
    "api-get-other": _rule("read", "api", method="GET", path=r"(orgs|users)/.+|advisories"),
    "api-search": _rule("read", "api", method="*", path=r"search/[a-z]+"),
    "api-generate-notes": _rule("read", "api", method="POST", path=rf"{_R}/releases/generate-notes"),
    "api-graphql-query": _rule("read", "api", method="POST", path="graphql", mutation="*"),
    # gh api: routine writes (the review loop)
    "api-review-reply": _rule("routine_write", "api", method="POST",
                              path=rf"{_R}/pulls/\d+/comments/\d+/replies"),
    "api-pr-edit": _rule("routine_write", "api", method="PATCH", path=rf"{_R}/pulls/\d+"),
    "api-pr-create": _rule("routine_write", "api", method="POST", path=rf"{_R}/pulls"),
    "api-review-comment": _rule("routine_write", "api", method="POST", path=rf"{_R}/pulls/\d+/comments"),
    "api-review-comment-edit": _rule("routine_write", "api", method="PATCH",
                                     path=rf"{_R}/pulls/comments/\d+"),
    "api-request-reviewers": _rule("routine_write", "api", method="POST",
                                   path=rf"{_R}/pulls/\d+/requested_reviewers"),
    "api-issue-comment": _rule("routine_write", "api", method="POST", path=rf"{_R}/issues/\d+/comments"),
    "api-issue-comment-edit": _rule("routine_write", "api", method="PATCH",
                                    path=rf"{_R}/issues/comments/\d+"),
    "api-labels-add": _rule("routine_write", "api", method="POST", path=rf"{_R}/issues/\d+/labels"),
    "api-labels-remove": _rule("routine_write", "api", method="DELETE",
                               path=rf"{_R}/issues/\d+/labels(/[^/]+)?"),
    **{f"api-graphql-{m}": _rule("routine_write", "api", method="POST", path="graphql", mutation=m)
       for m in ("addPullRequestReviewThreadReply", "resolveReviewThread", "requestReviews")},
}

# Flags taking a value, so a positional argument can be told from a flag value.
_COMMON_VALUE_FLAGS = frozenset({
    "-R", "--repo", "--json", "-q", "--jq", "-t", "--template", "-i", "--interval", "--color",
    "-L", "--limit", "-s", "--state", "-S", "--search", "-B", "--base", "-H", "--head",
    "-A", "--author", "-a", "--assignee", "-l", "--label", "-b", "--body", "--branch",
    "-F", "--body-file", "-T", "--title", "-j", "--job", "--attempt", "-u", "--user",
    "-w", "--workflow", "-e", "--event", "-c", "--commit", "-D", "--dir", "-n", "--name",
    "-p", "--pattern", "-O", "--output", "--archive", "-m", "--milestone", "-o", "--owner",
    "--sort", "--order", "--created", "--language", "--app", "-r", "--reviewer",
    "--add-label", "--remove-label", "--add-reviewer", "--remove-reviewer", "-d", "--delete-branch",
})
_PR_READ_VALUE_FLAGS = frozenset({"-R", "--repo", "--json", "-q", "--jq", "-t", "--template",
                                  "-i", "--interval", "--color"})
#: Each pull-request command's own flags that take a value: the common set
#: reads some of their booleans (merge -d/-m/-r/-s, comment -e/-w) as valued.
_PR_VALUE_FLAGS = {
    **{c: _PR_READ_VALUE_FLAGS for c in ("pr view", "pr checks", "pr diff")},
    "pr create": frozenset({"-R", "--repo", "-B", "--base", "-b", "--body", "-F", "--body-file",
                            "-H", "--head", "-t", "--title", "-a", "--assignee", "-l", "--label",
                            "-m", "--milestone", "-p", "--project", "-r", "--reviewer",
                            "-T", "--template", "--recover"}),
    "pr edit": frozenset({"-R", "--repo", "-B", "--base", "-b", "--body", "-F", "--body-file",
                          "-t", "--title", "-m", "--milestone", "--add-assignee",
                          "--remove-assignee", "--add-label", "--remove-label", "--add-project",
                          "--remove-project", "--add-reviewer", "--remove-reviewer"}),
    "pr comment": frozenset({"-R", "--repo", "-b", "--body", "-F", "--body-file"}),
    "pr ready": frozenset({"-R", "--repo"}),
    "pr merge": frozenset({"-R", "--repo", "-b", "--body", "-F", "--body-file", "-t", "--subject",
                           "-A", "--author-email", "--match-head-commit"}),
    "pr close": frozenset({"-R", "--repo", "-c", "--comment"}),
    "pr review": frozenset({"-R", "--repo", "-b", "--body", "-F", "--body-file"}),
}
_API_VALUE_FLAGS = frozenset({"-X", "--method", "-f", "--raw-field", "-F", "--field", "-H",
                              "--header", "--input", "-q", "--jq", "-t", "--template",
                              "--hostname", "--cache", "-p", "--preview"})
#: Commands that act on the worktree's current branch when given no argument.
_BRANCH_DEFAULT = ("pr view", "pr checks", "pr diff", "pr edit", "pr comment", "pr ready",
                   "pr merge", "pr close", "pr review")
_WATCH = (("pr checks", "--watch"), ("run watch", None))
_DOWNLOADS = ("release download", "run download")
#: GraphQL root fields that reach beyond one repository.
_GRAPHQL_OUTSIDE = re.compile(
    r"\b(search|organization|user|repositoryOwner|node|nodes|enterprise|resource)\s*\(")
#: A node id a mutation's input names: a literal or a variable (lists are not targets).
_GRAPHQL_ID_ARG = re.compile(r"\b(\w*Id)\s*:\s*(?:\"([^\"]*)\"|\$(\w+))")
_NODE_REPOSITORY = "repository { nameWithOwner }"


class Refused(Exception):
    """The command is not served; nothing was sent to GitHub."""

    def __init__(self, message: str, tier: str | None = None):
        super().__init__(message)
        self.tier = tier


@dataclass
class Parsed:
    argv: list[str]
    command: str                                  # "pr view", "api", "status", ...
    flags: list[tuple[str, str | None]] = field(default_factory=list)
    positionals: list[str] = field(default_factory=list)
    method: str | None = None                     # gh api only
    path: str | None = None
    query: dict = field(default_factory=dict)
    fields: dict = field(default_factory=dict)
    graphql: str | None = None

    def has(self, *names: str) -> bool:
        return any(f in names for f, _ in self.flags)

    def values(self, *names: str) -> list[str]:
        return [v for f, v in self.flags if f in names and v is not None]


def _scan(tokens: list[str], value_flags) -> tuple[list[tuple[str, str | None]], list[str]]:
    """Split gh-style arguments into (flag, value) pairs and positionals."""
    flags, pos, i = [], [], 0
    while i < len(tokens):
        t = tokens[i]
        if t == "--":
            pos.extend(tokens[i + 1:])
            break
        if t.startswith("--"):
            name, eq, val = t.partition("=")
            if name in value_flags and not eq:
                i += 1
                val = tokens[i] if i < len(tokens) else ""
            flags.append((name, val if (eq or name in value_flags) else None))
        elif t.startswith("-") and len(t) > 1:
            name, rest = t[:2], t[2:]
            if name in value_flags:
                if not rest:
                    i += 1
                    rest = tokens[i] if i < len(tokens) else ""
                flags.append((name, rest.removeprefix("=")))
            else:
                flags.append((t, None))
        else:
            pos.append(t)
        i += 1
    return flags, pos


def _graphql_mutations(doc: str) -> list[str] | None:
    """Mutation field names of a GraphQL document, or None for a query."""
    doc = re.sub(r"#[^\n]*", "", doc)
    m = re.search(r"\bmutation\b[^{]*\{", doc)
    if not m:
        return None
    names, depth, i = [], 1, m.end()
    while i < len(doc) and depth:
        c = doc[i]
        if c in "{(":
            depth += 1
        elif c in "})":
            depth -= 1
        elif depth == 1 and (c.isalpha() or c == "_"):
            j = i
            while j < len(doc) and (doc[j].isalnum() or doc[j] == "_"):
                j += 1
            word, k = doc[i:j], j
            while k < len(doc) and doc[k].isspace():
                k += 1
            if k < len(doc) and doc[k] == ":":     # an alias: the field follows
                i = k + 1
                continue
            names.append(word)
            i = j
            continue
        elif c == '"':
            i = doc.index('"', i + 1) if '"' in doc[i + 1:] else len(doc)
        i += 1
    return names


def parse(argv: list[str], files: dict[str, bytes] | None = None) -> Parsed:
    """Parse a gh argument list (without ``gh``); *files* are the inlined files."""
    files = files or {}
    if argv[:1] == ["api"]:
        flags, pos = _scan(argv[1:], _API_VALUE_FLAGS)
        p = Parsed(argv, "api", flags, pos)
        endpoint = pos[0] if pos else ""
        for pre in ("https://api.github.com/", "/"):
            endpoint = endpoint.removeprefix(pre)
        path, _, qs = endpoint.partition("?")
        p.path = path.rstrip("/")
        p.query = {k: v[-1] for k, v in urllib.parse.parse_qs(qs).items()}
        for f, v in flags:
            if f in ("-f", "--raw-field", "-F", "--field") and v is not None:
                k, _, val = v.partition("=")
                if f in ("-F", "--field") and val.startswith("@"):
                    val = files.get(val[1:], b"").decode(errors="replace")
                p.fields[k] = val
        explicit = p.values("-X", "--method")
        p.method = (explicit[-1].upper() if explicit else
                    "POST" if p.fields or p.has("--input") else "GET")
        if p.path == "graphql":
            p.graphql = p.fields.get("query", "")
            if not p.graphql and p.values("--input"):
                p.graphql = files.get(p.values("--input")[-1], b"").decode(errors="replace")
        return p
    # A subcommand path is its first one or two words; -R may sit between them.
    flags, pos = _scan(argv, _COMMON_VALUE_FLAGS)
    words = pos[:2]
    command = " ".join(words)
    if command in _PR_VALUE_FLAGS:
        flags, pos = _scan(argv, _PR_VALUE_FLAGS[command])
    return Parsed(argv, command, flags, pos[len(words):])


def rules_for(org: str | None) -> dict[str, dict]:
    """The seed rules, with the organization's ``autonomy.github.gh-rule`` rows
    replacing (same key) or adding to them."""
    from tools.graph import settings_ops
    from tools.graph.schemas.github_gh_rule import SET_ID

    rules = {k: dict(v) for k, v in SEED_RULES.items()}
    if org:
        try:
            members = settings_ops.read_set(SET_ID, org=org, peers=[]).to_dict()
        except Exception as exc:
            logger.warning("gh broker: could not read %s for %r", SET_ID, org, exc_info=True)
            raise Refused(f"the gh rules ({SET_ID}) of {org!r} could not be read "
                          f"({type(exc).__name__}); nothing was sent to GitHub") from None
        for key, rs in members.items():
            if isinstance(rs.payload, dict) and rs.payload.get("tier") in TIERS:
                rules[key] = dict(rs.payload)
    return rules


def decide(p: Parsed, org: str | None) -> tuple[str, dict | None]:
    """``(tier, rule)`` for a parsed command in *org*. A command that waits
    for the member here goes on waiting whatever another member signed: their
    rules can only make it stricter."""
    mine = rules_for(org)
    found = classify(p, mine)
    if (split := _by_signer(org)) is not None:
        mine, others = split
        found = classify(p, mine)
        for rules in others:
            found = max(found, classify(p, {**mine, **rules}), key=lambda f: TIERS.index(f[0]))
    return found


def _by_signer(org: str | None) -> tuple[dict[str, dict], list[dict[str, dict]]] | None:
    """Where another member signed a rule in *org*: the rules as this
    computer's own member has them, without anybody else's rows, and each other
    member's. None where nobody did, and :func:`rules_for` says it all."""
    from tools.graph.db import GraphDBMissing

    if not org:
        return None
    try:
        return _split_by_signer(org)
    except GraphDBMissing:
        return None  # no store, so nobody signed anything in it
    except Exception as exc:
        logger.warning("gh broker: could not read who signed the rules of %r", org, exc_info=True)
        raise Refused(f"the gh rules of {org!r} could not be read ({type(exc).__name__}); "
                      "nothing was sent to GitHub") from None


def _split_by_signer(org: str) -> tuple[dict[str, dict], list[dict[str, dict]]] | None:
    from tools.graph import org_ops, settings_ops
    from tools.graph.schemas.github_gh_rule import SET_ID
    from tools.network.fleet_sync.materialize import store_genesis_id

    db = settings_ops._open_read(org, SET_ID)
    try:
        rows = [tuple(r) for r in db.conn.execute(
            'SELECT id, "key", payload, supersedes, excludes, terminal_persona FROM settings WHERE set_id=? '
            "AND deprecated=0 ORDER BY supersedes IS NOT NULL, COALESCE(signed_at, 0), created_at", (SET_ID,))]
        genesis = store_genesis_id(db.conn) if any(r[5] for r in rows) else None
    finally:
        db.close()
    me = org_ops.persona_pub_for_org(genesis) if genesis else None
    if all(r[5] in (None, me) for r in rows):
        return None
    mine, others, base = {k: dict(v) for k, v in SEED_RULES.items()}, {}, {}
    out = {r[4] for r in rows if r[4] and r[5] in (None, me)}
    for row_id, key, payload, supersedes, excludes, persona in rows:
        rule = json.loads(payload)
        if not isinstance(rule, dict) or row_id in out:
            continue
        if persona not in (None, me):
            if rule.get("tier") in TIERS:
                others.setdefault(persona, {})[key] = rule
        elif supersedes in base:
            mine[key] = base[supersedes] = {**base[supersedes], **rule}
        elif supersedes is None and excludes is None and rule.get("tier") in TIERS:
            mine[key] = base[row_id] = rule
    return mine, list(others.values())


def _route_matches(rule: dict, path: str) -> bool:
    try:
        return re.fullmatch(rule.get("path") or "", path) is not None
    except re.error as exc:
        raise Refused(f"a gh rule has an invalid path pattern {rule.get('path')!r} ({exc}); "
                      "nothing was sent to GitHub") from None


def classify(p: Parsed, rules: dict[str, dict]) -> tuple[str, dict | None]:
    """``(tier, rule)`` for a parsed command; no rule is a gated write."""
    if p.command == "api":
        cands = [r for r in rules.values() if r.get("command") == "api"
                 and (r.get("method") or "*").upper() in ("*", p.method)
                 and _route_matches(r, p.path or "")]
        if p.path == "graphql":
            muts = _graphql_mutations(p.graphql or "")
            if muts is None:
                hit = next((r for r in cands if r.get("mutation") == "*"), None)
                return (hit["tier"], hit) if hit else ("gated_write", None)
            tiers = []
            for m in muts or [""]:
                hit = next((r for r in cands if r.get("mutation") == m), None)
                tiers.append(hit["tier"] if hit else "gated_write")
            return max(tiers, key=TIERS.index), None
        cands = [r for r in cands if not r.get("mutation")]
        return (cands[0]["tier"], cands[0]) if cands else ("gated_write", None)
    words = p.command.split()
    best = None
    for r in rules.values():
        rc = (r.get("command") or "").split()
        if not rc or rc != words[:len(rc)] or rc == ["api"]:
            continue
        if r.get("flags") and not p.has(*r["flags"]):
            continue
        rank = (len(rc), bool(r.get("flags")))
        if best is None or rank > best[0]:
            best = (rank, r)
    return (best[1]["tier"], best[1]) if best else ("gated_write", None)


# ---------------------------------------------------------------- scoping

def _slug(value: str) -> str | None:
    """``owner/repo`` from ``[HOST/]OWNER/REPO`` or a URL, lower-cased."""
    v = value.strip().removesuffix("/").removesuffix(".git")
    for pre in ("https://", "http://"):
        v = v.removeprefix(pre)
    v = v.removeprefix("github.com/")
    parts = v.split("/")
    return "/".join(parts).lower() if len(parts) == 2 and all(parts) else None


#: ``(session, repos)`` that :func:`run` was given for a session with no
#: worktree here (a microVM session's, auto-elc3o), seen by every
#: :func:`prepare` for that session while it runs.
_GIVEN_REPOS: contextvars.ContextVar = contextvars.ContextVar("gh_broker_given_repos", default=None)


def session_repos(session: str, worktrees_dir: Path = wm.WORKTREES_DIR) -> dict[str, dict]:
    """The session's worktrees whose origin is on GitHub (wm.github_host):
    ``{repo name: {"slug", "worktree"}}``."""
    out = {}
    base = worktrees_dir / session
    if not base.is_dir():
        return out
    for wt in sorted(base.iterdir()):
        clone = wm._find_managed_clone_for_worktree(wt) if wt.is_dir() else None
        if clone is None:
            continue
        try:
            host, slug = wm.parse_repo_url(wm.recorded_address(clone) or "")
        except wm.WorkspaceError:
            continue
        if wm.github_host(host):
            out[wm._logical_repo_name(wt.name, session)] = {"slug": slug, "worktree": wt}
    return out


def _targets(p: Parsed, default: str, branch: str | None) -> list[str]:
    """Every repository the command reads (lower-case slugs), substituting gh's
    ``{owner}``/``{repo}``/``{branch}`` placeholders; raises Refused when it
    reads something that is not a repository."""
    owner, repo = default.split("/", 1)

    def sub(s):
        return s.replace("{owner}", owner).replace("{repo}", repo).replace("{branch}", branch or "")

    if p.command != "api":
        given = p.values("-R", "--repo")
        if p.command == "repo view" and p.positionals:
            given.append(p.positionals[0])
        if p.command.startswith("search "):
            if not given:
                raise Refused("gh search must name the workspace's repository with --repo")
        elif p.command == "repo list":
            raise Refused("gh repo list reads an account, not a repository of this workspace")
        slugs = [_slug(g) for g in given] or [default.lower()]
        if None in slugs:
            raise Refused(f"not a repository: {', '.join(given)}")
        return slugs
    if p.has("--hostname") and set(p.values("--hostname")) - {"github.com"}:
        raise Refused("gh api reaches github.com only")
    path = sub(p.path or "")
    p.path = path
    p.fields = {k: sub(v) for k, v in p.fields.items()}
    m = re.match(r"repos/([^/]+)/([^/]+)(/|$)", path)
    if m:
        return [f"{m[1]}/{m[2]}".lower()]
    if path in ("user", "rate_limit", "meta"):
        return []
    if path.startswith("search/"):
        q = p.fields.get("q") or p.query.get("q") or ""
        repos = re.findall(r"\brepo:(\S+)", q)
        if not repos:
            raise Refused("a search through the broker must be limited with repo:<owner>/<name> "
                          "to the workspace's repositories")
        return [r.lower() for r in repos]
    if path == "graphql":
        doc = p.graphql or ""
        if _graphql_mutations(doc) is not None:
            # A mutation names its objects by node id: it runs with the
            # workspace repository's token; run() checks a routine one's
            # repositories (mutation_repositories).
            return [default.lower()]
        if _GRAPHQL_OUTSIDE.search(doc):
            raise Refused("this GraphQL document reads beyond a repository (search, organization, "
                          "user, node...); query repository(owner:, name:) of the workspace instead")
        found = []
        for args in re.findall(r"\brepository\s*\(([^)]*)\)", doc):
            vals = {}
            for k in ("owner", "name"):
                mm = re.search(rf"\b{k}\s*:\s*(\"([^\"]*)\"|\$(\w+))", args)
                if not mm:
                    raise Refused(f"repository() without {k}: in the GraphQL document")
                vals[k] = mm[2] if mm[2] is not None else p.fields.get(mm[3], "")
            found.append(sub(f"{vals['owner']}/{vals['name']}").lower())
        if not found:
            raise Refused("a GraphQL read through the broker must query repository(owner:, name:) "
                          "of the workspace")
        return found
    raise Refused(f"`gh api {path}` reaches outside the workspace's repositories")




def _mutation_target_ids(p: Parsed) -> list[str]:
    """The node ids a GraphQL mutation document's inputs name; raises Refused
    when there is none, or a variable is not given."""
    doc = re.sub(r"#[^\n]*", "", p.graphql or "")
    m = re.search(r"\bmutation\b[^{]*\{", doc)
    ids = []
    for name, literal, var in _GRAPHQL_ID_ARG.findall(doc[m.end():] if m else ""):
        if name == "clientMutationId":
            continue
        if not literal and var not in p.fields:
            raise Refused(f"the GraphQL mutation's {name} is the variable ${var}, which is not "
                          "given with -f/-F")
        ids.append(literal or p.fields[var])
    if not ids:
        raise Refused("the GraphQL mutation names no object by id, so its repository is unknown")
    return ids


def mutation_repositories(p: Parsed, slug: str, token: str) -> list[str]:
    """The repository (``owner/name``) of each object a GraphQL mutation
    names, read with one GraphQL query; raises Refused when one cannot be read."""
    ids = _mutation_target_ids(p)
    sel = (f"... on RepositoryNode {{ {_NODE_REPOSITORY} }} "
           f"... on PullRequestReviewThread {{ {_NODE_REPOSITORY} }}")
    query = ("query(" + ", ".join(f"$i{n}: ID!" for n in range(len(ids))) + ") { "
             + " ".join(f"n{n}: node(id: $i{n}) {{ {sel} }}" for n in range(len(ids))) + " }")
    args = ["api", "graphql", "-f", f"query={query}"]
    for n, node_id in enumerate(ids):
        args += ["-f", f"i{n}={node_id}"]
    code, out, err, _ = execute(args, files={}, slug=slug, token=token)
    try:
        data = json.loads(out or b"{}").get("data") or {}
    except ValueError:
        data = {}
    repos = []
    for n, node_id in enumerate(ids):
        name = ((data.get(f"n{n}") or {}).get("repository") or {}).get("nameWithOwner")
        if not name:
            raise Refused(f"the repository of {node_id!r}, which the GraphQL mutation names, "
                          f"could not be read{': ' + err.strip()[:300] if code else ''}")
        repos.append(name)
    return repos


# ---------------------------------------------------------------- preparation

@dataclass
class Prepared:
    """One classified command, scoped to the session, with its effective argv."""
    session: str
    repo: str                      # the worktree's logical repository name
    org: str
    tier: str
    rule: dict | None
    parsed: Parsed
    shown: str                     # "pr merge", "api PUT repos/o/r/...": for logs and reviews
    slug: str                      # the worktree's owner/name: GH_REPO
    owner: str                     # whose token runs it
    branch: str | None
    worktree: Path | None          # None: a microVM session's, in its guest
    allowed: list[str]             # every GitHub repository of the session's worktrees
    args: list[str]                # what gh runs (file names as the session wrote them)
    files: dict[str, bytes]
    dest: Path | None = None       # a download's destination in the worktree


def prepare(session: str, repo: str, argv: list[str], *, files: dict[str, bytes] | None = None,
            cwd: str | None = None, toplevel: str | None = None, org_for=None,
            worktrees_dir: Path = wm.WORKTREES_DIR, repos: dict | None = None) -> Prepared:
    """Classify and scope one command for *session*; raises Refused. *repos*
    is :func:`session_repos`' answer when the session has no worktree here: a
    microVM session's (microvm_worktrees.gh_repos, auto-elc3o), each with
    its ``branch`` and no ``worktree``."""
    if org_for is None:
        from tools.dashboard.worktree_monitor import org_for_session as org_for
    files = files or {}
    if not argv:
        raise Refused("no gh command given")
    org = org_for(session)
    if not org:
        raise Refused(f"the organization of session {session!r} could not be determined")
    p = parse(argv, files)
    tier, rule = decide(p, org)
    shown = " ".join(argv[:2]) if p.command != "api" else f"api {p.method} {p.path}"
    if tier == "refuse":
        raise Refused(f"`gh {p.command}`: {(rule or {}).get('message') or AUTH_MESSAGE}", tier)

    if repos is None:
        given = _GIVEN_REPOS.get()
        repos = given[1] if given and given[0] == session else session_repos(session, worktrees_dir)
    if repo not in repos:
        raise Refused(f"session {session!r} has no GitHub worktree {repo!r}", tier)
    worktree = repos[repo]["worktree"]
    default = repos[repo]["slug"]
    allowed = {r["slug"].lower(): r["slug"] for r in repos.values()}
    branch = repos[repo]["branch"] if worktree is None else wm._worktree_branch_name(worktree)
    try:
        targets = _targets(p, default, branch)
    except Refused as exc:
        raise Refused(str(exc), tier) from None
    outside = [t for t in targets if t not in allowed]
    if outside:
        raise Refused(f"{', '.join(outside)} is not a repository of this session's workspace "
                      f"({', '.join(sorted(allowed.values()))})", tier)
    dest = None
    if tier == "read" and p.command in _DOWNLOADS and "-" not in p.values("-O", "--output"):
        try:
            dest = _download_dest(p, cwd, toplevel, worktree)
        except Refused as exc:
            raise Refused(str(exc), tier) from None

    args = list(argv)
    if p.command == "api":
        # The placeholders were resolved against the workspace repository above.
        o, r = default.split("/")
        args = [a.replace("{owner}", o).replace("{repo}", r).replace("{branch}", branch or "")
                for a in args]
    if p.command in _BRANCH_DEFAULT and not p.positionals and branch:
        args.append(branch)
    if p.command == "pr create":
        if p.has("-f", "--fill", "--fill-first", "--fill-verbose"):
            raise Refused(FILL_MESSAGE, tier)
        if not p.has("-H", "--head"):
            if not branch:
                raise Refused("the worktree has no branch checked out: check out the pull "
                              "request's branch, or pass --head", tier)
            args += ["--head", branch]
    owner = (allowed[targets[0]] if targets else default).split("/")[0]
    return Prepared(session=session, repo=repo, org=org, tier=tier, rule=rule, parsed=p,
                    shown=shown, slug=default, owner=owner, branch=branch, worktree=worktree,
                    allowed=sorted(allowed.values()), args=args, files=files, dest=dest)


# ---------------------------------------------------------------- execution

@dataclass
class Result:
    exit_code: int
    stdout: bytes = b""
    stderr: str = ""
    tier: str | None = None
    refused: bool = False
    #: A gated write's Central approval: {"id", "expires_in_s", "command", "repository"}.
    approval: dict | None = None
    #: A ``gh pr create`` whose pull request was bound to the session's worktree
    #: row: the route starts CI tracking for that row (not sent to the session).
    review_bound: bool = False

    def to_json(self) -> dict:
        out = {"exit_code": self.exit_code, "stdout_b64": base64.b64encode(self.stdout).decode(),
               "stderr": self.stderr, "tier": self.tier, "refused": self.refused}
        if self.approval is not None:
            out["approval"] = self.approval
        return out


def _refusal(msg: str, tier: str | None = None) -> Result:
    return Result(1, stderr=f"{PREFIX}: refused: {msg}\n", tier=tier, refused=True)


def _run_gh(args: list[str], env: dict, cwd: Path, timeout: int, secrets=()) -> tuple[int, bytes, str, bool]:
    proc = subprocess.Popen(["gh", *args], cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    timed_out = False
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        out, err = proc.communicate()
        timed_out = True
    text = err.decode(errors="replace")
    for s in secrets:
        out, text = out.replace(s.encode(), b"***"), text.replace(s, "***")
    return proc.returncode, out, text, timed_out


def _env(tmp: Path, slug: str) -> dict:
    """gh's whole environment: nothing of this process's but PATH. An empty
    *slug* (a command about no repository, such as ``auth status``) sets no
    GH_REPO."""
    env = {"PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"), "HOME": str(tmp),
           "GH_CONFIG_DIR": str(tmp / "config"), "GH_HOST": "github.com",
           "GH_PROMPT_DISABLED": "1", "GH_NO_UPDATE_NOTIFIER": "1", "GH_TELEMETRY": "false",
           "GH_NO_EXTENSION_UPDATE_NOTIFIER": "1", "GH_SPINNER_DISABLED": "1",
           "LANG": "C.UTF-8"}
    if slug:
        env["GH_REPO"] = slug
    return env


def execute(args: list[str], *, files: dict[str, bytes], slug: str, token: str,
            timeout: int = READ_TIMEOUT_S, download: tuple | None = None
            ) -> tuple[int, bytes, str, bool]:
    """Run gh once in an empty directory with *token*: ``(rc, stdout, stderr,
    timed_out)``. *download* is ``(dest, worktree, clobber, skip)`` for a
    read that writes files, delivered into the worktree."""
    tmp = Path(tempfile.mkdtemp(prefix="gh-broker-"))
    try:
        args = _rewrite_files(list(args), files, tmp)
        staging = None
        if download is not None:
            staging = tmp / "download"
            staging.mkdir()
            p = parse(args)
            out = p.values("-O", "--output")
            args = _drop_flags(args, ("-D", "--dir", "-O", "--output"))
            args += (["-O", str(staging / os.path.basename(out[-1]))] if out else ["-D", str(staging)])
        code, out_b, err, timed_out = _run_gh(args, {**_env(tmp, slug), "GH_TOKEN": token}, tmp,
                                              timeout, secrets=(token,))
        if staging is not None and code == 0 and not timed_out:
            dest, worktree, clobber, skip = download
            problems = _deliver(staging, dest, worktree, clobber, skip)
            if problems:
                err += "".join(f"{PREFIX}: {x}\n" for x in problems)
                code = 1
        return code, out_b, err, timed_out
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _rewrite_files(argv: list[str], files: dict[str, bytes], tmp: Path) -> list[str]:
    """Point every inlined file reference of *argv* at its copy in *tmp*."""
    local = {}
    for i, (name, data) in enumerate(files.items()):
        f = tmp / f"in-{i}"
        f.write_bytes(data)
        local[name] = str(f)
    out, prev = [], None
    for t in argv:
        if prev in ("--input", "--body-file", "-F", "--field") and t in local and not t.startswith("@"):
            t = local[t]
        elif prev in ("-F", "--field") and "=@" in t:
            k, _, v = t.partition("=@")
            t = f"{k}=@{local.get(v, v)}"
        else:
            for flag in ("--input=", "--body-file="):
                if t.startswith(flag) and t[len(flag):] in local:
                    t = flag + local[t[len(flag):]]
        out.append(t)
        prev = t if t.startswith("-") and "=" not in t else None
    return out


def _download_dest(p: Parsed, cwd: str | None, toplevel: str | None, worktree: Path) -> Path:
    """Where in the worktree (host path) a download is delivered."""
    out = p.values("-O", "--output")
    target = os.path.dirname(out[-1]) if out else (p.values("-D", "--dir") or ["."])[-1]
    if not cwd or not toplevel:
        raise Refused("downloads are delivered into the session's worktree: run gh from inside it")
    abs_dest = os.path.normpath(os.path.join(cwd, target or "."))
    rel = os.path.relpath(abs_dest, toplevel)
    if rel == ".." or rel.startswith("../"):
        raise Refused(f"downloads are delivered into the session's worktree ({toplevel}); "
                      f"{abs_dest} is outside it: pass -D/--dir under {toplevel}")
    return (worktree / rel).resolve()


def _deliver(staging: Path, dest: Path, worktree: Path, clobber: bool, skip: bool) -> list[str]:
    errors = []
    for src in sorted(x for x in staging.rglob("*") if x.is_file()):
        to = dest / src.relative_to(staging)
        if not to.resolve().is_relative_to(worktree.resolve()):
            errors.append(f"{to}: outside the worktree")
            continue
        if to.exists() and not clobber:
            if not skip:
                errors.append(f"{to.relative_to(worktree)} already exists (use --clobber)")
            continue
        to.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, to)
    return errors


def _auth_status(slugs: list[str], org: str, token_for) -> Result:
    """``gh auth status``, answered with the login of each owner's token, never the token."""
    from agents.capabilities.github.service import GithubCredentialError, github_credential_entry

    lines, rc = ["github.com"], 0
    for owner in sorted({s.split("/")[0] for s in slugs}):
        try:
            token = token_for(owner, org=org)
            entry = github_credential_entry(owner, org=org)
        except GithubCredentialError as exc:
            lines.append(f"  X {owner}: {exc}")
            rc = 1
            continue
        code, out, err, _ = execute(["api", "user", "--jq", ".login"], files={}, slug=slugs[0],
                                    token=token)
        if code:
            lines.append(f"  X {owner}: GitHub rejected the token in {entry}: {err.strip()[:300]}")
            rc = 1
            continue
        repos = ", ".join(s for s in slugs if s.split("/")[0] == owner)
        lines += [f"  ✓ Logged in to github.com account {out.decode().strip()} (the dashboard's gh broker)",
                  f"  - Repositories: {repos}",
                  f"  - Token: held by the dashboard (vault entry {entry}); never in this session"]
    return Result(rc, stdout=("\n".join(lines) + "\n").encode(), tier="read")


#: The line bind_created_pr opens with when the binding was written.
BOUND = "✓ review binding declared"

_PR_URL = re.compile(r"https://github\.com/([^/\s]+)/([^/\s]+)/pull/(\d+)")


def bind_created_pr(pp: Prepared, stdout: bytes, token: str) -> str:
    """Bind a pull request the broker just created to the session's worktree
    row, as declare-review-binding.sh does after the gh shim's pr create:
    ``autonomy.worktree.review_binding`` keyed session:repo:branch:number in
    the session's org, base_sha the pull request's base commit. Returns the
    line the session is shown."""
    from tools.dashboard.worktree_monitor import _store_org
    from tools.graph import settings_ops
    from tools.graph.schemas.worktree_review_binding import SCHEMA_REVISION, SET_ID

    m = None
    for m in _PR_URL.finditer(stdout.decode(errors="replace")):
        pass
    branch = pp.branch or (pp.parsed.values("-H", "--head") or [None])[-1]
    if m is None or not branch:
        return ("⚠ PR created but NOT linked to the dashboard: its URL or branch is unknown. "
                "Run: declare-review-binding.sh")
    number = m[3]
    code, out, err, _ = execute(["api", f"repos/{m[1]}/{m[2]}/pulls/{number}", "--jq", ".base.sha"],
                                files={}, slug=pp.slug, token=token)
    base = out.decode().strip()
    if code or not re.fullmatch(r"[0-9a-f]{40}", base):
        return (f"⚠ PR created but NOT linked to the dashboard: its base commit could not be "
                f"read ({err.strip()[:200]}). Run: declare-review-binding.sh")
    key = f"{pp.session}:{pp.repo}:{branch}:{number}"
    try:
        settings_ops.write_by_key(SET_ID, SCHEMA_REVISION, key, {"base_sha": base},
                                  org=_store_org(pp.session))
    except Exception as exc:
        logger.warning("gh broker: binding %s not written", key, exc_info=True)
        return (f"⚠ PR created but NOT linked to the dashboard ({type(exc).__name__}). "
                f"Run: declare-review-binding.sh")
    return (f"{BOUND} ({key} -> base_sha={base}): the dashboard now tracks this PR and "
            f"sends this session a CrossTalk when its checks finish.")


def run(session: str, repo: str, argv: list[str], *, files: dict[str, bytes] | None = None,
        cwd: str | None = None, toplevel: str | None = None, org_for=None, token_for=None,
        open_gated=None, bind=bind_created_pr,
        worktrees_dir: Path = wm.WORKTREES_DIR, repos: dict | None = None) -> Result:
    """Classify and serve one forwarded gh command line for *session*.

    *open_gated(body)* opens the gated write's Central approval for the raw
    request body and returns ``{"id", ...}``; it raises Refused when the
    approval cannot be opened."""
    if token_for is None:
        from agents.capabilities.github.service import github_token_for_owner as token_for
    from agents.capabilities.github.service import GithubCredentialError

    if repos is not None:
        # The gated write's planner prepares the command again inside
        # open_gated, on this thread: it sees the same repositories.
        token = _GIVEN_REPOS.set((session, repos))
        try:
            return run(session, repo, argv, files=files, cwd=cwd, toplevel=toplevel,
                       org_for=org_for, token_for=token_for, open_gated=open_gated, bind=bind,
                       worktrees_dir=worktrees_dir)
        finally:
            _GIVEN_REPOS.reset(token)
    files = files or {}
    try:
        pp = prepare(session, repo, argv, files=files, cwd=cwd, toplevel=toplevel,
                     org_for=org_for, worktrees_dir=worktrees_dir)
    except Refused as exc:
        logger.info("gh broker: %s refused %s (%s)", session, " ".join(argv[:2]), exc.tier)
        return _refusal(str(exc), exc.tier)

    if pp.tier == "gated_write":
        if open_gated is None:
            return _refusal(GATED_UNAVAILABLE.format(command=pp.shown), pp.tier)
        body = {"repo": repo, "argv": list(argv), "cwd": cwd, "toplevel": toplevel,
                "files": {k: base64.b64encode(v).decode() for k, v in files.items()}}
        try:
            approval = open_gated(body)
        except Refused as exc:
            return _refusal(str(exc), pp.tier)
        logger.info("gh broker: %s asked for approval %s to run gh %s on %s (org %s)",
                    session, approval.get("id"), pp.shown, pp.slug, pp.org)
        return Result(0, tier=pp.tier, approval=approval)

    if pp.parsed.command == "auth status":
        return _auth_status(pp.allowed, pp.org, token_for)
    try:
        token = token_for(pp.owner, org=pp.org)
    except GithubCredentialError as exc:
        return _refusal(str(exc), pp.tier)
    if pp.tier == "routine_write" and pp.parsed.path == "graphql":
        try:
            repos = mutation_repositories(pp.parsed, pp.slug, token)
        except Refused as exc:
            return _refusal(str(exc), pp.tier)
        allowed = {a.lower() for a in pp.allowed}
        outside = sorted({r for r in repos if r.lower() not in allowed})
        if outside:
            logger.info("gh broker: %s refused a GraphQL mutation on %s", session, outside)
            return _refusal(f"{', '.join(outside)} is not a repository of this session's "
                            f"workspace ({', '.join(pp.allowed)})", pp.tier)

    watch = any(pp.parsed.command == c and (f is None or pp.parsed.has(f)) for c, f in _WATCH)
    timeout = (int(os.environ.get(WATCH_TIMEOUT_ENV) or DEFAULT_WATCH_TIMEOUT_S) if watch
               else WRITE_TIMEOUT_S if pp.tier == "routine_write" else READ_TIMEOUT_S)
    if pp.parsed.command == "pr checks":
        code, out_b, err = pr_checks(pp, token, timeout)
        logger.info("gh broker: %s %s/%s %s -> rc=%s (org %s, CI sources)", session, repo,
                    pp.slug, pp.shown, code, pp.org)
        return Result(code, out_b, err, tier=pp.tier)
    download = ((pp.dest, pp.worktree, pp.parsed.has("--clobber"), pp.parsed.has("--skip-existing"))
                if pp.dest is not None else None)
    code, out_b, err, timed_out = execute(pp.args, files=files, slug=pp.slug, token=token,
                                          timeout=timeout, download=download)
    if timed_out:
        err += (f"{PREFIX}: stopped after {timeout} s: a command run through the dashboard is "
                f"bounded to {timeout} s{' (a watch: run it again to keep watching)' if watch else ''}\n")
        code = 124
    if pp.tier == "routine_write":
        # The record of a write made with the member's token: who, what, where, outcome.
        logger.info("gh broker: WRITE %s ran gh %s on %s (org %s, %s's token) -> rc=%s",
                    session, pp.shown, pp.slug, pp.org, pp.owner, code)
        if pp.parsed.command == "pr create" and code == 0 and bind is not None:
            line = bind(pp, out_b, token)
            err += line + "\n"
            return Result(code, out_b, err, tier=pp.tier, review_bound=line.startswith(BOUND))
    else:
        logger.info("gh broker: %s %s/%s %s -> rc=%s (org %s)", session, repo, pp.slug,
                    pp.shown, code, pp.org)
    return Result(code, out_b, err, tier=pp.tier)


def pr_checks(pp: Prepared, token: str, watch_timeout: int) -> tuple[int, bytes, str]:
    """``gh pr checks``, answered from the repository's CI sources
    (tools/dashboard/ci_checks.py): the member's fine-grained token cannot read
    GitHub check runs (auto-f8tm8)."""
    from tools.dashboard import ci_checks

    given = pp.parsed.values("-R", "--repo")
    slug = next((a for a in pp.allowed if a.lower() == _slug(given[-1])), pp.slug) \
        if given else pp.slug

    def gh_view(ref: str) -> dict:
        code, out, err, _ = execute(["pr", "view", *([ref] if ref else []), "--json",
                                     "number,headRefOid,headRefName"],
                                    files={}, slug=slug, token=token)
        if code:
            raise ci_checks.CiError(err.strip() or "the pull request could not be read")
        return json.loads(out or b"{}")

    # The effective arguments: with no pull request named, the worktree's branch.
    return ci_checks.serve(parse(pp.args, pp.files), slug=slug, org=pp.org, gh_view=gh_view,
                           gh_api=ci_checks.gh_api_with(token, slug),
                           watch_timeout=watch_timeout)


def _drop_flags(args: list[str], names) -> list[str]:
    out, skip = [], False
    for t in args:
        if skip:
            skip = False
            continue
        if t in names:
            skip = True
            continue
        if any(t.startswith(n + "=") for n in names if n.startswith("--")) or \
                any(t.startswith(n) and len(t) > 2 for n in names if not n.startswith("--")):
            continue
        out.append(t)
    return out
