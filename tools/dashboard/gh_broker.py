"""The gh broker, read tier: a session's ``gh`` runs in its dashboard with the
member's own token (auto-l3j2q; design graph://96a69f45-524, F2; tiers from
the auto-tga0o inventory).

A session that holds no GitHub credential forwards each ``gh`` command line to
its dashboard (agents/capabilities/github/bin/gh-broker). The broker
classifies it with the rules of ``autonomy.github.gh-rule#1`` (the auto-tga0o
seed below, which the organization's rows replace or extend; anything no rule
matches is a gated write), and:

- runs a read here, with the token ``autonomy.github.credential`` maps the
  repository's owner to (auto-0zlbj), only for repositories of the session's
  own worktrees;
- refuses writes, naming auto-kwb7h, which adds them;
- refuses credential and local-auth commands, naming push-signed and
  fetch-origin.

gh runs in an empty directory with ``GH_REPO`` set, never in the session's
worktree: the worktree's git configuration is writable by the session, and
this process holds the token. A command that would read the current branch
from the worktree is given the branch explicitly. Files a session names
(``--input``, ``-F field=@file``, ``--body-file``) arrive inlined in the
request. Downloads land in the session's worktree; a watch is bounded.
"""

from __future__ import annotations

import base64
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

WRITE_MESSAGE = (
    "`gh {command}` writes to GitHub. Writes through the dashboard's gh broker arrive "
    "with auto-kwb7h (gh broker write tiers): routine pull-request writes (create, edit, "
    "comment) will run directly, and consequential ones (merge, close, branch deletion, "
    "anything unclassified) will wait for the member's approval in Central. Until then "
    "it is refused; nothing was sent to GitHub.")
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
_API_VALUE_FLAGS = frozenset({"-X", "--method", "-f", "--raw-field", "-F", "--field", "-H",
                              "--header", "--input", "-q", "--jq", "-t", "--template",
                              "--hostname", "--cache", "-p", "--preview"})
#: Commands that act on the worktree's current branch when given no argument.
_BRANCH_DEFAULT = ("pr view", "pr checks", "pr diff")
_WATCH = (("pr checks", "--watch"), ("run watch", None))
_DOWNLOADS = ("release download", "run download")
#: GraphQL root fields that reach beyond one repository.
_GRAPHQL_OUTSIDE = re.compile(
    r"\b(search|organization|user|repositoryOwner|node|nodes|enterprise|resource)\s*\(")


class Refused(Exception):
    """The command is not served; nothing was sent to GitHub."""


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
    if command in _BRANCH_DEFAULT:
        flags, pos = _scan(argv, _PR_READ_VALUE_FLAGS)
    return Parsed(argv, command, flags, pos[len(words):])


def rules_for(org: str | None) -> dict[str, dict]:
    """The seed rules, with the organization's ``autonomy.github.gh-rule`` rows
    replacing (same key) or adding to them."""
    from tools.graph import settings_ops
    from tools.graph.schemas.github_gh_rule import SET_ID

    rules = {k: dict(v) for k, v in SEED_RULES.items()}
    if org:
        try:
            for key, rs in settings_ops.read_set(SET_ID, org=org, peers=[]).to_dict().items():
                if isinstance(rs.payload, dict) and rs.payload.get("tier") in TIERS:
                    rules[key] = dict(rs.payload)
        except Exception:
            logger.warning("gh broker: could not read %s for %r; using the seed rules",
                           SET_ID, org, exc_info=True)
    return rules


def _route_matches(rule: dict, path: str) -> bool:
    try:
        return re.fullmatch(rule.get("path") or "", path) is not None
    except re.error:
        logger.warning("gh broker: rule with an invalid path pattern ignored: %r", rule)
        return False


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


def session_repos(session: str, worktrees_dir: Path = wm.WORKTREES_DIR) -> dict[str, dict]:
    """The session's worktrees whose origin is on github.com:
    ``{repo name: {"slug", "worktree"}}``."""
    out = {}
    base = worktrees_dir / session
    if not base.is_dir():
        return out
    for wt in sorted(base.iterdir()):
        clone = wm._find_managed_clone_for_worktree(wt) if wt.is_dir() else None
        if clone is None:
            continue
        rc = subprocess.run(["git", "-C", str(clone), "config", "--get", "remote.origin.url"],
                            capture_output=True, text=True, timeout=15)
        try:
            host, slug = wm.parse_repo_url(rc.stdout.strip())
        except wm.WorkspaceError:
            continue
        if host == "github.com":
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
    raise Refused(f"`gh api {path}` reads outside the workspace's repositories")


# ---------------------------------------------------------------- execution

@dataclass
class Result:
    exit_code: int
    stdout: bytes = b""
    stderr: str = ""
    tier: str | None = None
    refused: bool = False

    def to_json(self) -> dict:
        return {"exit_code": self.exit_code, "stdout_b64": base64.b64encode(self.stdout).decode(),
                "stderr": self.stderr, "tier": self.tier, "refused": self.refused}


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


def _auth_status(slugs: list[str], org: str, token_for, env: dict, tmp: Path) -> Result:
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
        code, out, err, _ = _run_gh(["api", "user", "--jq", ".login"], {**env, "GH_TOKEN": token},
                                    tmp, READ_TIMEOUT_S, secrets=(token,))
        if code:
            lines.append(f"  X {owner}: GitHub rejected the token in {entry}: {err.strip()[:300]}")
            rc = 1
            continue
        repos = ", ".join(s for s in slugs if s.split("/")[0] == owner)
        lines += [f"  ✓ Logged in to github.com account {out.decode().strip()} (the dashboard's gh broker)",
                  f"  - Repositories: {repos}",
                  f"  - Token: held by the dashboard (vault entry {entry}); never in this session"]
    return Result(rc, stdout=("\n".join(lines) + "\n").encode(), tier="read")


def run(session: str, repo: str, argv: list[str], *, files: dict[str, bytes] | None = None,
        cwd: str | None = None, toplevel: str | None = None, org_for=None, token_for=None,
        worktrees_dir: Path = wm.WORKTREES_DIR) -> Result:
    """Classify and serve one forwarded gh command line for *session*."""
    if org_for is None:
        from tools.dashboard.worktree_monitor import org_for_session as org_for
    if token_for is None:
        from agents.capabilities.github.service import github_token_for_owner as token_for
    from agents.capabilities.github.service import GithubCredentialError

    files = files or {}
    if not argv:
        return _refusal("no gh command given")
    org = org_for(session)
    if not org:
        return _refusal(f"the organization of session {session!r} could not be determined")
    p = parse(argv, files)
    tier, rule = classify(p, rules_for(org))
    shown = " ".join(argv[:2]) if p.command != "api" else f"api {p.method} {p.path}"
    if tier != "read":
        logger.info("gh broker: %s refused %s (%s)", session, shown, tier)
        if tier == "refuse":
            return _refusal(f"`gh {p.command}`: {(rule or {}).get('message') or AUTH_MESSAGE}", tier)
        return _refusal(WRITE_MESSAGE.format(command=shown), tier)

    repos = session_repos(session, worktrees_dir)
    if repo not in repos:
        return _refusal(f"session {session!r} has no GitHub worktree {repo!r}")
    worktree = repos[repo]["worktree"]
    default = repos[repo]["slug"]
    allowed = {r["slug"].lower(): r["slug"] for r in repos.values()}
    branch = wm._worktree_branch_name(worktree)
    try:
        targets = _targets(p, default, branch)
        outside = [t for t in targets if t not in allowed]
        if outside:
            raise Refused(f"{', '.join(outside)} is not a repository of this session's workspace "
                          f"({', '.join(sorted(allowed.values()))})")
        download = p.command in _DOWNLOADS and "-" not in p.values("-O", "--output")
        dest = _download_dest(p, cwd, toplevel, worktree) if download else None
    except Refused as exc:
        return _refusal(str(exc), tier)

    tmp = Path(tempfile.mkdtemp(prefix="gh-broker-"))
    try:
        env = {"PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"), "HOME": str(tmp),
               "GH_CONFIG_DIR": str(tmp / "config"), "GH_HOST": "github.com",
               "GH_REPO": default, "GH_PROMPT_DISABLED": "1", "GH_NO_UPDATE_NOTIFIER": "1",
               "GH_NO_EXTENSION_UPDATE_NOTIFIER": "1", "GH_SPINNER_DISABLED": "1",
               "LANG": "C.UTF-8"}
        if p.command == "auth status":
            return _auth_status(sorted(allowed.values()), org, token_for, env, tmp)
        owner = (allowed[targets[0]] if targets else default).split("/")[0]
        try:
            token = token_for(owner, org=org)
        except GithubCredentialError as exc:
            return _refusal(str(exc), tier)

        args = _rewrite_files(list(argv), files, tmp)
        if p.command == "api":
            # The placeholders were resolved against the workspace repository above.
            args = [a.replace("{owner}", default.split("/")[0]).replace("{repo}", default.split("/")[1])
                    .replace("{branch}", branch or "") for a in args]
        if p.command in _BRANCH_DEFAULT and not p.positionals and branch:
            args.append(branch)
        staging = None
        if dest is not None:
            staging = tmp / "download"
            staging.mkdir()
            out = p.values("-O", "--output")
            args = _drop_flags(args, ("-D", "--dir", "-O", "--output"))
            args += (["-O", str(staging / os.path.basename(out[-1]))] if out else ["-D", str(staging)])
        watch = any(p.command == c and (f is None or p.has(f)) for c, f in _WATCH)
        timeout = (int(os.environ.get(WATCH_TIMEOUT_ENV) or DEFAULT_WATCH_TIMEOUT_S)
                   if watch else READ_TIMEOUT_S)
        code, out_b, err, timed_out = _run_gh(args, {**env, "GH_TOKEN": token}, tmp, timeout,
                                              secrets=(token,))
        if timed_out:
            err += (f"{PREFIX}: stopped after {timeout} s: a command run through the dashboard is "
                    f"bounded to {timeout} s{' (a watch: run it again to keep watching)' if watch else ''}\n")
            code = 124
        if staging is not None and code == 0:
            problems = _deliver(staging, dest, worktree, p.has("--clobber"), p.has("--skip-existing"))
            if problems:
                err += "".join(f"{PREFIX}: {x}\n" for x in problems)
                code = 1
        logger.info("gh broker: %s %s/%s %s -> rc=%s (org %s)", session, repo, default,
                    shown, code, org)
        return Result(code, out_b, err, tier=tier)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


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
