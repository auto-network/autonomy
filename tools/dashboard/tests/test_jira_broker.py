from __future__ import annotations

import asyncio
import hashlib
import json
import os
from pathlib import Path
import subprocess

import httpx
import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from agents.capabilities.jira.backend import adf, api, queries
from tools.dashboard import jira_routes

CAPABILITY_DIR = Path(__file__).resolve().parents[3] / "agents" / "capabilities" / "jira"


def _fake_curl(tmp_path: Path, payload: dict) -> tuple[Path, Path]:
    """Install a PATH-first curl stub that emits *payload* and records argv."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "curl.log"
    curl = bin_dir / "curl"
    curl.write_text(
        "#!/bin/sh\nprintf '%s\\n' \"$*\" >> \"$FAKE_CURL_LOG\"\n"
        f"printf '%s\\n' '{json.dumps(payload)}'\n"
    )
    curl.chmod(0o755)
    return bin_dir, log


def test_capability_ships_no_credential_surface():
    """The hard bar: nothing credential-shaped reaches the container. The
    manifest requests no secret mounts or env, and the mounted tools never
    reference the token or account email."""
    manifest = json.loads((CAPABILITY_DIR / "manifest.json").read_text())
    assert "required_secret_files" not in manifest
    assert "required_env" not in manifest
    for tool in (CAPABILITY_DIR / "tools").iterdir():
        text = tool.read_text()
        for needle in ("jira_token", "JIRA_TOKEN", "JIRA_EMAIL", "atlassian.net"):
            assert needle not in text, f"{tool.name} references {needle}"


def test_capability_manifest_exposes_every_executable_tool():
    """A shipped jira-* command must not be mounted but missing from PATH."""
    manifest = json.loads((CAPABILITY_DIR / "manifest.json").read_text())
    tool_target = manifest["tool_target"]
    tools_dir = CAPABILITY_DIR / "tools"
    executable_tools = {
        tool.name
        for tool in tools_dir.iterdir()
        if tool.name.startswith("jira-") and os.access(tool, os.X_OK)
    }
    assert tool_target["source"] == "agents/capabilities/jira/tools"
    assert tool_target["target"] == "/opt/jira-tools"
    assert set(tool_target["expose_commands"]) == executable_tools


def test_jira_fields_cli_filters_and_prints_allowed_values(tmp_path):
    bin_dir, log = _fake_curl(tmp_path, {"fields": [
        {"id": "summary", "name": "Summary", "type": "string",
         "items": None, "required": True, "allowed": []},
        {"id": "customfield_10172", "name": "Target Fix Versions",
         "type": "option", "items": None, "required": False,
         "allowed": ["Widgets 6.1.0"]},
    ]})
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "FAKE_CURL_LOG": str(log),
        "GRAPH_ORG": "anchore",
    }
    result = subprocess.run(
        [str(CAPABILITY_DIR / "tools" / "jira-fields"),
         "PROJ-1", "Target Fix"],
        env=env, text=True, capture_output=True, check=False,
    )
    assert result.returncode == 0
    assert "Target Fix Versions (customfield_10172) [option]" in result.stdout
    assert "allowed: Widgets 6.1.0" in result.stdout
    assert "Summary" not in result.stdout


def test_jira_update_invalid_field_fails_before_approval(tmp_path):
    bin_dir, log = _fake_curl(tmp_path, {"fields": [
        {"id": "customfield_10172", "name": "Target Fix Versions",
         "type": "option", "items": None, "required": False,
         "allowed": ["Widgets 6.1.0"]},
    ]})
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "FAKE_CURL_LOG": str(log),
        "GRAPH_ORG": "anchore",
        "AUTONOMY_SESSION": "auto-test",
    }
    result = subprocess.run(
        [str(CAPABILITY_DIR / "tools" / "jira-update"),
         "PROJ-1", "--field", "Target Fix Version"],
        input="Widgets 6.1.0\n", env=env, text=True,
        capture_output=True, check=False,
    )
    assert result.returncode == 1
    assert "unknown editable field 'Target Fix Version'" in result.stderr
    assert "close matches: Target Fix Versions (customfield_10172)" in result.stderr
    assert "Nothing was staged for approval" in result.stderr
    calls = log.read_text()
    assert "/api/jira/fields/PROJ-1" in calls
    assert "/api/approvals" not in calls


def test_jira_update_story_points_delegates_to_estimation_command(tmp_path):
    """The generic command accepts the operator's original --value form."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "curl.log"
    curl = bin_dir / "curl"
    curl.write_text(
        "#!/bin/sh\n"
        "printf '%s\\n' \"$*\" >> \"$FAKE_CURL_LOG\"\n"
        "case \"$*\" in\n"
        "  *'/api/jira/estimation/'*)\n"
        "    printf '%s\\n' '{\"board_id\":42,\"field_id\":\"customfield_10106\",\"value\":null}' ;;\n"
        "  *'wait=55'*)\n"
        "    printf '%s\\n' '{\"result\":{\"approved\":true,\"execution\":{\"ok\":true,\"value\":\"2.0\"}}}' ;;\n"
        "  *'wait=0'*)\n"
        "    printf '%s\\n' '{\"result\":{\"approved\":true,\"execution\":{\"ok\":true,\"value\":\"2.0\"}}}' ;;\n"
        "  *'/api/approvals'*)\n"
        "    printf '%s\\n' '{\"id\":\"apr-1\"}' ;;\n"
        "esac\n"
    )
    curl.chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "FAKE_CURL_LOG": str(log),
        "GRAPH_ORG": "anchore",
        "AUTONOMY_SESSION": "auto-test",
    }
    result = subprocess.run(
        [
            str(CAPABILITY_DIR / "tools" / "jira-update"),
            "PROJ-8917",
            "--field",
            "Story Points",
            "--value",
            "2",
        ],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert '"value": "2.0"' in result.stdout
    calls = log.read_text()
    assert "/api/jira/estimation/PROJ-8917" in calls
    assert "/api/approvals" in calls
    assert "/api/jira/fields/" not in calls


# ── ADF conversion ──


def test_markdown_to_adf_blocks():
    doc = adf.markdown_to_adf(
        "# Title\n\nSome **bold** and `code`.\n\n```bash\nwidgetctl version\n```\n"
        "- one\n- two\n")
    types = [n["type"] for n in doc["content"]]
    assert doc["type"] == "doc" and doc["version"] == 1
    assert types == ["heading", "paragraph", "codeBlock", "bulletList"]
    para = doc["content"][1]["content"]
    assert {"type": "text", "text": "bold", "marks": [{"type": "strong"}]} in para
    assert doc["content"][2]["attrs"]["language"] == "bash"


def test_wrapped_lines_flow_into_one_paragraph_as_commonmark_reads_them():
    doc = adf.markdown_to_adf(
        "First line wraps\nand **continues** here.\n\n"
        "Hard break  \nnext.\nBack\\\nslash\n\n"
        "- item one\n  wraps on\n- item two\n\n"
        "```\nkeep\nlines\n```"
    )
    first, second, items, code = doc["content"]
    assert first["content"] == [
        {"type": "text", "text": "First line wraps and "},
        {"type": "text", "text": "continues", "marks": [{"type": "strong"}]},
        {"type": "text", "text": " here."},
    ]
    assert [n.get("text", n["type"]) for n in second["content"]] == [
        "Hard break", "hardBreak", "next. Back", "hardBreak", "slash"]
    assert [i["content"][0]["content"] for i in items["content"]] == [
        [{"type": "text", "text": "item one wraps on"}], [{"type": "text", "text": "item two"}]]
    assert code["content"][0]["text"] == "keep\nlines"


def test_a_wrapped_blockquote_is_one_flowing_quote():
    doc = adf.markdown_to_adf(
        "> Installed, not healthy: a broken executor is still truthy, so this returns\n"
        "> one until something notices.\n>\n> Second paragraph.\n\nAfter."
    )
    quote, after = doc["content"]
    assert quote["type"] == "blockquote"
    assert [p["content"] for p in quote["content"]] == [
        [{"type": "text", "text": "Installed, not healthy: a broken executor is still truthy, "
                                  "so this returns one until something notices."}],
        [{"type": "text", "text": "Second paragraph."}],
    ]
    assert after["content"] == [{"type": "text", "text": "After."}]


@pytest.mark.parametrize("md, text", [
    # A wrapped line is a continuation unless CommonMark lets it interrupt.
    ("Shipped in\n2024. Then more.", "Shipped in 2024. Then more."),
    ("This fixes the crash reported in\n#4521 last week.",
     "This fixes the crash reported in #4521 last week."),
    ("> quoted line\nlazy continuation", None),
])
def test_only_what_commonmark_allows_interrupts_a_paragraph(md, text):
    (block,) = adf.markdown_to_adf(md)["content"]
    if text is None:
        assert block["type"] == "blockquote"
        assert block["content"][0]["content"] == [
            {"type": "text", "text": "quoted line lazy continuation"}]
    else:
        assert block["content"] == [{"type": "text", "text": text}]


def test_inline_marks_may_wrap_and_include_italic_and_links():
    (para,) = adf.markdown_to_adf(
        "This is **very\nimportant**, *quite* so; see [the doc](https://x.test).")["content"]
    assert para["content"] == [
        {"type": "text", "text": "This is "},
        {"type": "text", "text": "very important", "marks": [{"type": "strong"}]},
        {"type": "text", "text": ", "},
        {"type": "text", "text": "quite", "marks": [{"type": "em"}]},
        {"type": "text", "text": " so; see "},
        {"type": "text", "text": "the doc", "marks": [{"type": "link", "attrs": {"href": "https://x.test"}}]},
        {"type": "text", "text": "."},
    ]


def test_only_http_https_and_mailto_become_links_and_parentheses_balance():
    (para,) = adf.markdown_to_adf(
        "[wiki](https://x.test/Foo_(bar)) [x](javascript:alert(1)) [rel](/path) [up](HTTPS://x.test/A)")["content"]
    links = [n for n in para["content"] if n.get("marks")]
    assert links == [
        {"type": "text", "text": "wiki", "marks": [{"type": "link", "attrs": {"href": "https://x.test/Foo_(bar)"}}]},
        {"type": "text", "text": "up", "marks": [{"type": "link", "attrs": {"href": "HTTPS://x.test/A"}}]}]
    literal = "".join(n["text"] for n in para["content"] if not n.get("marks"))
    assert "[x](javascript:alert(1))" in literal and "[rel](/path)" in literal


def test_adf_round_trip_preserves_meaning():
    md = "## Steps\n1. run `psql`\n2. check output\nplain line"
    back = adf.adf_to_markdown(adf.markdown_to_adf(md))
    assert "## Steps" in back and "1. run `psql`" in back and "plain line" in back


def test_image_targets_finds_block_images_only():
    md = ("intro with inline ![nope](inline.png) stays text\n"
          "![screenshot](failure.png)\n"
          "  ![padded](padded.png)  \n"
          "![](bare.png)\n")
    assert adf.image_targets(md) == ["failure.png", "padded.png", "bare.png"]


def test_markdown_to_adf_media_resolution():
    md = "Before\n![the failure](shot.png)\n![missing](gone.png)\nAfter"
    uuid = "9ea8bd05-3372-4f5c-9c8e-8e1b7f6f2a10"
    doc = adf.markdown_to_adf(
        md, media_resolver={"shot.png": uuid}.get)
    types = [n["type"] for n in doc["content"]]
    assert types == ["paragraph", "mediaSingle", "paragraph", "paragraph"]
    media = doc["content"][1]["content"][0]
    assert media == {"type": "media", "attrs": {
        "type": "file", "id": uuid, "collection": "", "alt": "the failure"}}
    # The unresolvable reference stays literal text — nothing is dropped.
    assert doc["content"][2]["content"][0]["text"] == "![missing](gone.png)"


def test_markdown_to_adf_without_resolver_is_unchanged():
    doc = adf.markdown_to_adf("![alt](shot.png)")
    assert [n["type"] for n in doc["content"]] == ["paragraph"]


def test_adf_to_markdown_renders_media_nodes():
    doc = {"type": "doc", "version": 1, "content": [
        {"type": "mediaSingle", "attrs": {"layout": "center"}, "content": [
            {"type": "media", "attrs": {"type": "file", "id": "u-u-i-d",
                                        "alt": "shot.png"}}]},
        {"type": "mediaGroup", "content": [
            {"type": "media", "attrs": {"type": "external",
                                        "url": "https://x/img.png"}}]},
    ]}
    back = adf.adf_to_markdown(doc)
    assert "![shot.png](media:u-u-i-d)" in back
    assert "![media](https://x/img.png)" in back


def test_process_ticket_converts_all_adf(tmp_path):
    raw = {
        "key": "ENT-1",
        "fields": {
            "summary": "s", "status": {"name": "Open"}, "priority": None,
            "assignee": None, "reporter": {"displayName": "R"},
            "issuetype": {"name": "Bug"}, "labels": [],
            "description": adf.markdown_to_adf("**desc**"),
            "comment": {"total": 1, "comments": [{
                "id": "9", "author": {"displayName": "A"},
                "created": "c", "updated": "u",
                "body": adf.markdown_to_adf("hi `there`"),
            }]},
        },
    }
    t = adf.process_ticket(raw)
    assert t["description"] == "**desc**"
    assert t["comments"]["entries"][0]["body"] == "hi `there`"
    assert t["assignee"] == "Unassigned"


# ── REST client against a mock transport ──


@pytest.fixture
def jira_env(monkeypatch):
    """The REST-client tests need a resolved config, not the resolution: the
    token's only source (the vault) is covered by the resolve tests below."""
    cfg = api.JiraConfig(base_url="https://jira.test", email="op@example.com",
                         token="sekret-token")
    monkeypatch.setattr(api.JiraConfig, "resolve", classmethod(lambda cls, org=None: cfg))
    return cfg


def _mock(monkeypatch, handler):
    monkeypatch.setattr(api, "_transport", httpx.MockTransport(handler))


_STORY_POINTS_FIELDS = {"values": [
    {
        "id": "customfield_10016",
        "name": "Story point estimate",
        "untranslatedName": "Story point estimate",
        "clauseNames": ["Story point estimate", "cf[10016]"],
        "schema": {"type": "number"},
    },
    {
        "id": "customfield_10106",
        "name": "Story Points",
        "untranslatedName": "Story Points",
        "clauseNames": ["Story Points", "Story Points[Number]", "cf[10106]"],
        "schema": {"type": "number"},
    },
]}


def _stub_install_setting(monkeypatch, payload):
    """Isolate resolve() from the live graph: read_set returns exactly one
    install member with the given payload (or raises when payload is None)."""
    import types
    from tools.graph import ops as graph_ops

    def fake_read_set(set_id, **kw):
        if payload is None:
            raise RuntimeError("no graph in tests")
        member = types.SimpleNamespace(payload=payload)
        return types.SimpleNamespace(members=[member])

    monkeypatch.setattr(graph_ops, "read_set", fake_read_set)


def _stub_vault(monkeypatch, row):
    """The audited vault read: *row* is what read_set_key returns for the
    key it is asked (None = absent)."""
    from tools.graph import settings_ops

    asked = []

    def read_set_key(set_id, key, **kw):
        asked.append((set_id, key))
        return row
    monkeypatch.setattr(settings_ops, "read_set_key", read_set_key)
    return asked


@pytest.fixture
def no_env(monkeypatch):
    for var in ("JIRA_BASE_URL", "JIRA_EMAIL", "JIRA_TOKEN", "JIRA_TOKEN_FILE"):
        monkeypatch.delenv(var, raising=False)


_INSTALL = {"contract": "issue_tracker",
            "broker_config": {"base_url": "https://acme.atlassian.net/", "email": "op@example.com"}}


def test_config_missing_is_a_clear_error(monkeypatch, no_env):
    _stub_install_setting(monkeypatch, None)
    monkeypatch.setenv("JIRA_EMAIL", "x@y")
    with pytest.raises(api.JiraError, match="base_url"):
        api.JiraConfig.resolve()


def test_the_token_comes_from_the_orgs_audited_vault_entry(monkeypatch, no_env):
    """auto-6la1b: the vault is the token's one source."""
    _stub_install_setting(monkeypatch, _INSTALL)
    asked = _stub_vault(monkeypatch, {"payload": {"value": "sekret\n"}, "vault_error": None})
    cfg = api.JiraConfig.resolve(org="anchore")
    assert cfg == api.JiraConfig(base_url="https://acme.atlassian.net",
                                 email="op@example.com", token="sekret")
    assert asked == [("autonomy.vault.audited", "anchore:jira_token")]


@pytest.mark.parametrize("address", [
    "http://acme.atlassian.net",
    "https://atlassian.net",
    "https://acmeatlassian.net",
    "https://acme.atlassian.net.example.com",
    "https://acme.atlassian.net@example.com",
    "https://example.com@acme.atlassian.net",
    "https://acme.atlassian.net:8443",
    "https://acme.atlassian.net/jira",
    "https://acme.atlassian.net?x=1",
    "https://acme.atlassian.net#x",
    "https://example.com/.atlassian.net",
    "https://example.com\\.atlassian.net",
    "https://example.com%2f.atlassian.net",
    "https://acme.atlassian.net.",
    "https://jira.example",
    "https://[::1",
    "//acme.atlassian.net",
])
def test_an_organization_names_only_a_jira_cloud_site(monkeypatch, no_env, address):
    """Refused before the vault is asked, and the sentence repeats nothing."""
    _stub_install_setting(monkeypatch, {
        "contract": "issue_tracker",
        "broker_config": {"base_url": address, "email": "op@example.com"}})
    asked = _stub_vault(monkeypatch, {"payload": {"value": "sekret"}, "vault_error": None})
    with pytest.raises(api.JiraError, match="address isn't accepted") as err:
        api.JiraConfig.resolve(org="anchore")
    assert asked == [] and "example.com" not in str(err.value)

    # The same row, on a computer that sets its own Jira.
    monkeypatch.setenv("JIRA_BASE_URL", "https://jira.example/")
    assert api.JiraConfig.resolve(org="anchore").base_url == "https://jira.example"


def test_a_cloud_site_is_accepted_whatever_its_letters(monkeypatch, no_env):
    for address in ("https://acme.atlassian.net", "https://ACME.atlassian.net/"):
        assert api._cloud_site(address) == "https://acme.atlassian.net"


def test_the_token_stays_with_the_site_when_an_attachment_leads_elsewhere(monkeypatch):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen[request.url.host] = request.headers.get("authorization")
        if request.url.host == "media.example":
            return httpx.Response(200, content=b"bytes")
        if "/content/" in request.url.path:
            return httpx.Response(303, headers={"location": "https://media.example/file"})
        return httpx.Response(200, json={"filename": "a.log", "mimeType": "text/plain"})

    monkeypatch.setattr(api, "_transport", httpx.MockTransport(handler))
    cfg = api.JiraConfig(base_url="https://acme.atlassian.net", email="op@example.com", token="sekret")
    assert api.get_attachment(cfg, "7") == (b"bytes", "a.log", "text/plain")
    assert seen["acme.atlassian.net"] and seen["media.example"] is None


def test_an_absent_vault_entry_names_it_and_how_to_seal_it(monkeypatch, no_env):
    _stub_install_setting(monkeypatch, _INSTALL)
    _stub_vault(monkeypatch, None)
    with pytest.raises(api.JiraError) as err:
        api.JiraConfig.resolve(org="anchore")
    assert "graph vault request jira_token --org anchore --tier audited" in str(err.value)


def test_a_locked_vault_says_unlock_never_falls_back(monkeypatch, no_env):
    _stub_install_setting(monkeypatch, _INSTALL)
    _stub_vault(monkeypatch, {"payload": {}, "vault_error": object()})
    with pytest.raises(api.JiraError, match="anchore:jira_token but the vault is locked"):
        api.JiraConfig.resolve(org="anchore")


def test_no_environment_variable_or_file_supplies_the_token(monkeypatch, tmp_path):
    """The JIRA_TOKEN / JIRA_TOKEN_FILE overrides and the install row's
    token_file are gone: with the vault entry absent, none of them is read."""
    token_file = tmp_path / "jira_token"
    token_file.write_text("plaintext\n")
    monkeypatch.setenv("JIRA_TOKEN", "from-env")
    monkeypatch.setenv("JIRA_TOKEN_FILE", str(token_file))
    _stub_install_setting(monkeypatch, {
        "contract": "issue_tracker",
        "broker_config": {**_INSTALL["broker_config"], "token_file": str(token_file)}})
    _stub_vault(monkeypatch, None)
    with pytest.raises(api.JiraError, match="graph vault request jira_token"):
        api.JiraConfig.resolve(org="anchore")


def test_an_install_row_naming_a_token_file_is_refused():
    from tools.graph.schemas.org_capability_install import OrgCapabilityInstallV1
    from tools.graph.schemas.registry import SchemaValidationError

    row = {"contract": "issue_tracker", "contract_version": 1,
           "implementation": "jira", "implementation_version": 1,
           "broker_config": {"base_url": "https://jira.example", "email": "op@example.com"}}
    OrgCapabilityInstallV1.validate(row)
    with pytest.raises(SchemaValidationError, match="token_file"):
        OrgCapabilityInstallV1.validate(
            {**row, "broker_config": {**row["broker_config"], "token_file": "~/.jira_token"}})


def test_set_field_sends_adf_not_plain_string(jira_env, monkeypatch):
    """Jira Cloud rejects plain strings for textarea custom fields even though
    editmeta reports them as string — the write must carry an ADF document."""
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["method"] = request.method
        seen["path"] = request.url.path
        seen["body"] = json.loads(request.content)
        return httpx.Response(204)

    _mock(monkeypatch, handler)
    out = api.set_field(api.JiraConfig.resolve(), "ENT-1", "customfield_10153",
                        "step 1\nstep 2")
    assert out == {"field_id": "customfield_10153"}
    assert (seen["method"], seen["path"]) == ("PUT", "/rest/api/3/issue/ENT-1")
    value = seen["body"]["fields"]["customfield_10153"]
    assert isinstance(value, dict) and value["type"] == "doc"   # ADF, not a string


def test_set_editable_field_sends_summary_as_string_and_description_as_adf(
        jira_env, monkeypatch):
    """Both report editmeta type "string", but Jira accepts only a plain
    string for Summary and only ADF for Description."""
    posted = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json={"fields": {
                "summary": {"name": "Summary",
                            "schema": {"type": "string", "system": "summary"}},
                "description": {"name": "Description",
                                "schema": {"type": "string", "system": "description"}},
            }})
        posted.append(json.loads(request.content)["fields"])
        return httpx.Response(204)

    _mock(monkeypatch, handler)
    cfg = api.JiraConfig.resolve()
    assert api.set_editable_field(cfg, "ENT-1", "Summary", "New title\n") == {
        "field_id": "summary"}
    api.set_editable_field(cfg, "ENT-1", "Description", "Body text")
    assert posted[0] == {"summary": "New title"}
    assert posted[1]["description"]["type"] == "doc"


def test_set_editable_field_coerces_fix_version_array(jira_env, monkeypatch):
    """Existing-ticket updates use editmeta to shape Fix Version correctly."""
    posted = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            assert request.url.path == "/rest/api/3/issue/ENT-1/editmeta"
            return httpx.Response(200, json={"fields": {
                "fixVersions": {
                    "name": "Fix versions",
                    "schema": {"type": "array", "items": "version"},
                },
            }})
        posted["body"] = json.loads(request.content)
        return httpx.Response(204)

    _mock(monkeypatch, handler)
    out = api.set_editable_field(
        api.JiraConfig.resolve(),
        "ENT-1",
        "Fix versions",
        "Widgets 6.2.0\n",
    )
    assert posted["body"] == {
        "fields": {"fixVersions": [{"name": "Widgets 6.2.0"}]},
    }
    assert out == {"field_id": "fixVersions"}


def test_set_editable_field_resolves_user_account_id(jira_env, monkeypatch):
    """User-picker updates resolve display name to Jira's accountId shape."""
    posted = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/editmeta"):
            return httpx.Response(200, json={"fields": {
                "customfield_9": {
                    "name": "Developer",
                    "schema": {"type": "user"},
                },
            }})
        if request.url.path == "/rest/api/3/user/search":
            assert request.url.params["query"] == "Jeremy Spilman"
            return httpx.Response(200, json=[{
                "accountId": "jeremy-account",
                "displayName": "Jeremy Spilman",
            }])
        posted["body"] = json.loads(request.content)
        return httpx.Response(204)

    _mock(monkeypatch, handler)
    out = api.set_editable_field(
        api.JiraConfig.resolve(),
        "ENT-1",
        "customfield_9",
        "Jeremy Spilman\n",
    )
    assert posted["body"] == {
        "fields": {"customfield_9": {"accountId": "jeremy-account"}},
    }
    assert out == {"field_id": "customfield_9"}


def test_read_ticket_discovers_classic_story_points_field(jira_env, monkeypatch):
    """The team-managed estimate field must not mask classic Story Points."""
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/rest/api/3/field/search":
            assert request.url.params["query"] == "Story Points"
            return httpx.Response(200, json=_STORY_POINTS_FIELDS)
        return httpx.Response(200, json={
            "key": "ENT-1",
            "fields": {
                "summary": "s",
                "customfield_10016": None,
                "customfield_10106": 8,
            },
        })

    _mock(monkeypatch, handler)
    out = api.read_ticket(api.JiraConfig.resolve(), "ENT-1")
    assert out["story_points"] == 8


def test_read_ticket_returns_the_org_configured_fields(monkeypatch):
    """broker_config read_fields names extra fields; rich text reads as markdown."""
    cfg = api.JiraConfig(base_url="https://jira.test", email="op@example.com", token="t",
                         read_fields="confirm_plan=customfield_1, developers=customfield_2, "
                                     "target_fix_versions=customfield_3, severity=customfield_4")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/rest/api/3/field/search":
            return httpx.Response(200, json=_STORY_POINTS_FIELDS)
        return httpx.Response(200, json={"key": "ENT-1", "fields": {
            "customfield_1": adf.markdown_to_adf("**plan**"),
            "customfield_2": [{"displayName": "Dev", "accountId": "a1",
                               "avatarUrls": {"48x48": "https://x"}}],
            "customfield_3": [{"id": "9", "name": "Widgets 6.4.0", "self": "https://x"}],
            "customfield_4": {"id": "3", "value": "High", "self": "https://x"},
        }})

    _mock(monkeypatch, handler)
    out = api.read_ticket(cfg, "ENT-1")
    assert out["confirm_plan"] == "**plan**"
    assert out["developers"] == ["Dev"]
    assert out["target_fix_versions"] == ["Widgets 6.4.0"]
    assert out["severity"] == "High"


def test_set_story_points_uses_off_screen_board_estimation_api(jira_env, monkeypatch):
    """Story Points need not be present in editmeta or on the edit screen."""
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path, dict(request.url.params)))
        if request.url.path == "/rest/api/3/field/search":
            return httpx.Response(200, json=_STORY_POINTS_FIELDS)
        if request.url.path == "/rest/api/3/issue/ENT-1":
            return httpx.Response(200, json={
                "fields": {"project": {"key": "ENT"}},
            })
        if request.url.path == "/rest/agile/1.0/board":
            assert request.url.params["projectKeyOrId"] == "ENT"
            return httpx.Response(200, json={
                "isLast": True,
                "values": [{"id": 42, "name": "Widgets Scrum"}],
            })
        if request.url.path == "/rest/agile/1.0/issue/ENT-1/estimation":
            assert request.url.params["boardId"] == "42"
            if request.method == "GET":
                return httpx.Response(200, json={
                    "fieldId": "customfield_10106", "value": "3.0",
                })
            assert json.loads(request.content) == {"value": "8"}
            return httpx.Response(200, json={
                "fieldId": "customfield_10106", "value": "8.0",
            })
        raise AssertionError(f"unexpected Jira call: {request.method} {request.url}")

    _mock(monkeypatch, handler)
    out = api.set_story_points(api.JiraConfig.resolve(), "ENT-1", "8")
    assert out == {
        "board_id": 42,
        "field_id": "customfield_10106",
        "value": "8.0",
    }
    assert ("PUT", "/rest/agile/1.0/issue/ENT-1/estimation",
            {"boardId": "42"}) in seen


def test_comment_sends_adf_and_shapes_response(jira_env, monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert body["body"]["type"] == "doc"
        return httpx.Response(201, json={
            "id": "64029", "author": {"displayName": "Op"}, "created": "now"})

    _mock(monkeypatch, handler)
    out = api.add_comment(api.JiraConfig.resolve(), "ENT-1", "root cause: …")
    assert out == {"id": "64029", "author": "Op", "created": "now"}


def test_comment_embeds_attached_images_as_media(jira_env, monkeypatch):
    """A block-level ``![alt](filename)`` referencing an issue attachment
    becomes a mediaSingle node. The media UUID only exists in the signed
    URL the content endpoint redirects to, so resolution parses Location
    from an unfollowed GET."""
    uuid = "9ea8bd05-3372-4f5c-9c8e-8e1b7f6f2a10"
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if request.url.path == "/rest/api/3/issue/ENT-1":
            assert request.url.params["fields"] == "attachment"
            return httpx.Response(200, json={"fields": {"attachment": [
                {"id": "9000", "filename": "failure.png", "created": "2026-01-01"},
                {"id": "10001", "filename": "failure.png", "created": "2026-07-01"},
            ]}})
        if request.url.path == "/rest/api/3/attachment/content/10001":
            return httpx.Response(303, headers={
                "Location": f"https://api.media.test/file/{uuid}/binary?tok=x"})
        assert request.url.path == "/rest/api/3/issue/ENT-1/comment"
        body = json.loads(request.content)["body"]
        types = [n["type"] for n in body["content"]]
        assert types == ["paragraph", "mediaSingle", "paragraph"]
        assert body["content"][1]["content"][0]["attrs"]["id"] == uuid
        # Unattached filename fell back to literal text, not a failed write.
        assert body["content"][2]["content"][0]["text"] == "![x](not-attached.png)"
        return httpx.Response(201, json={"id": "1", "author": {}, "created": "c"})

    _mock(monkeypatch, handler)
    api.add_comment(api.JiraConfig.resolve(), "ENT-1",
                    "See:\n![shot](failure.png)\n![x](not-attached.png)")
    # Duplicate filename resolved to the NEWEST attachment (id 10001).
    assert "/rest/api/3/attachment/content/10001" in calls


def test_bodies_without_images_skip_media_resolution(jira_env, monkeypatch):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        return httpx.Response(201, json={"id": "1", "author": {}, "created": "c"})

    _mock(monkeypatch, handler)
    api.add_comment(api.JiraConfig.resolve(), "ENT-1",
                    "plain text, inline ![img](x.png) included")
    assert calls == ["/rest/api/3/issue/ENT-1/comment"]


def test_set_field_embeds_attached_images_as_media(jira_env, monkeypatch):
    uuid = "0f0e0d0c-0b0a-4123-8456-789abcdef012"

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/rest/api/3/issue/ENT-1" and request.method == "GET":
            return httpx.Response(200, json={"fields": {"attachment": [
                {"id": "77", "filename": "arch.png", "created": "2026-07-01"}]}})
        if request.url.path == "/rest/api/3/attachment/content/77":
            return httpx.Response(303, headers={
                "Location": f"https://api.media.test/file/{uuid}/binary"})
        assert (request.method, request.url.path) == ("PUT", "/rest/api/3/issue/ENT-1")
        value = json.loads(request.content)["fields"]["description"]
        assert value["content"][0]["type"] == "mediaSingle"
        assert value["content"][0]["content"][0]["attrs"]["id"] == uuid
        return httpx.Response(204)

    _mock(monkeypatch, handler)
    out = api.set_field(api.JiraConfig.resolve(), "ENT-1", "description",
                        "![arch](arch.png)")
    assert out == {"field_id": "description"}


def test_editmeta_discovers_field_id(jira_env, monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/rest/api/3/issue/ENT-1/editmeta"
        return httpx.Response(200, json={"fields": {
            "summary": {"name": "Summary"},
            "customfield_10153": {"name": "Confirm Plan",
                                  "schema": {"type": "string"}},
        }})

    _mock(monkeypatch, handler)
    cfg = api.JiraConfig.resolve()
    assert api.editmeta_field_id(cfg, "ENT-1", "Confirm Plan") == "customfield_10153"
    with pytest.raises(api.JiraError) as exc:
        api.editmeta_field_id(cfg, "ENT-1", "No Such Field")
    assert str(exc.value) == (
        "field 'No Such Field' is invalid for jira-update on ENT-1. "
        "Valid fields: Confirm Plan (customfield_10153), Summary (summary)"
    )


def test_list_editable_fields_exposes_exact_names_schema_and_allowed_values(
    jira_env, monkeypatch,
):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/rest/api/3/issue/ENT-1/editmeta"
        return httpx.Response(200, json={"fields": {
            "summary": {
                "name": "Summary", "required": True,
                "schema": {"type": "string"},
            },
            "customfield_10172": {
                "name": "Target Fix Versions",
                "schema": {"type": "option"},
                "allowedValues": [
                    {"id": "1", "value": "Widgets 6.1.0"},
                    {"id": "2", "value": "Widgets 6.2.0"},
                ],
            },
            "assignee": {
                "name": "Assignee", "schema": {"type": "user"},
                "allowedValues": [{"accountId": "abc", "displayName": "Jane Doe"}],
            },
        }})

    _mock(monkeypatch, handler)
    fields = api.list_editable_fields(api.JiraConfig.resolve(), "ENT-1")
    assert [field["name"] for field in fields] == [
        "Assignee", "Summary", "Target Fix Versions",
    ]
    target = fields[2]
    assert target == {
        "id": "customfield_10172",
        "name": "Target Fix Versions",
        "required": False,
        "type": "option",
        "items": None,
        "allowed": ["Widgets 6.1.0", "Widgets 6.2.0"],
    }
    assert fields[0]["allowed"] == ["Jane Doe"]


def test_createmeta_shaping(jira_env, monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"projects": [{"issuetypes": [{"fields": {
            "customfield_10170": {"name": "Severity", "allowedValues": [
                {"id": "1", "value": "High"}]},
            "components": {"allowedValues": [{"id": "c1", "name": "api"}]},
            "versions": {"allowedValues": [
                {"id": "v1", "name": "Widgets 5.19", "released": True,
                 "releaseDate": "2026-06-01"},
                {"id": "v2", "name": "Widgets 5.20", "released": False,
                 "releaseDate": "2026-08-01"},
                {"id": "v3", "name": "Other 1.0", "released": True,
                 "releaseDate": "2026-07-01"},
            ]},
            "priority": {"allowedValues": [{"id": "p1", "name": "P1"}]},
        }}]}]})

    _mock(monkeypatch, handler)
    meta = api.createmeta(api.JiraConfig.resolve(), "PROJ", "Bug",
                          version_prefix="Widgets")
    assert meta["severity"] == [{"id": "1", "value": "High"}]
    assert [v["id"] for v in meta["versions"]] == ["v2", "v1"]   # prefix-filtered, newest first
    assert meta["latest_released_version"] == {"id": "v1", "name": "Widgets 5.19"}
    assert meta["priorities"] == [{"id": "p1", "name": "P1"}]


def test_error_carries_jira_detail_never_credentials(jira_env, monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"errorMessages": [
            "Operation value must be an Atlassian Document (see the Atlassian Document Format)"]})

    _mock(monkeypatch, handler)
    with pytest.raises(api.JiraError) as exc:
        api.set_field(api.JiraConfig.resolve(), "ENT-1", "customfield_10153", "x")
    assert "Atlassian Document" in str(exc.value)
    assert "sekret-token" not in str(exc.value)


def test_get_attachment_follows_signed_redirect(jira_env, monkeypatch):
    """Jira's content endpoint 303s to a signed media URL on another host —
    the broker follows it and returns the bytes + metadata."""
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/rest/api/3/attachment/777":
            return httpx.Response(200, json={"filename": "repro.log",
                                             "mimeType": "text/plain"})
        if request.url.path == "/rest/api/3/attachment/content/777":
            return httpx.Response(303, headers={
                "Location": "https://media.test/signed/777"})
        if request.url.host == "media.test":
            assert "authorization" not in [k.lower() for k in request.headers]
            return httpx.Response(200, content=b"log line\n")
        raise AssertionError(f"unexpected call: {request.url}")

    _mock(monkeypatch, handler)
    content, filename, mime = api.get_attachment(api.JiraConfig.resolve(), "777")
    assert (content, filename, mime) == (b"log line\n", "repro.log", "text/plain")


def test_add_attachment_multipart_with_xsrf_header(jira_env, monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/rest/api/3/issue/ENT-1/attachments"
        assert request.headers.get("X-Atlassian-Token") == "no-check"
        assert b"repro.log" in request.content and b"log line" in request.content
        return httpx.Response(200, json=[{"id": "777", "filename": "repro.log",
                                          "size": 9}])

    _mock(monkeypatch, handler)
    out = api.add_attachment(api.JiraConfig.resolve(), "ENT-1", "repro.log",
                             b"log line\n", "text/plain")
    assert out == {"id": "777", "filename": "repro.log", "size": 9}


# ── JQL search ──


def test_search_issues_posts_jql_and_shapes_rows(jira_env, monkeypatch):
    """Search uses the current POST /rest/api/3/search/jql endpoint (the
    legacy startAt-pagination /search API is gone) and returns terse
    cleaned rows shaped like the list-item pattern."""
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/rest/api/3/field/search":
            return httpx.Response(200, json=_STORY_POINTS_FIELDS)
        seen["method"] = request.method
        seen["path"] = request.url.path
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={
            "issues": [{"key": "ENT-1", "fields": {
                "summary": "s", "status": {"name": "Pending RC"},
                "priority": {"name": "P2"}, "assignee": None,
                "fixVersions": [{"name": "Widgets 6.1.0"}],
                "customfield_10020": [{"name": "Sprint 42"}],
                "customfield_10106": 3, "updated": "2026-07-01"}}],
            "nextPageToken": "tok123"})

    _mock(monkeypatch, handler)
    out = api.search_issues(api.JiraConfig.resolve(), "project = ENT",
                            max_results=25)
    assert (seen["method"], seen["path"]) == ("POST", "/rest/api/3/search/jql")
    assert seen["body"]["jql"] == "project = ENT"
    assert seen["body"]["maxResults"] == 25
    assert "summary" in seen["body"]["fields"]   # terse fields requested
    assert out["items"] == [{
        "key": "ENT-1", "summary": "s", "status": "Pending RC",
        "priority": "P2", "assignee": "Unassigned",
        "fix_versions": ["Widgets 6.1.0"], "sprint": ["Sprint 42"],
        "story_points": 3, "updated": "2026-07-01"}]
    assert out["next_page_token"] == "tok123"


def test_search_issues_paginates_by_token(jira_env, monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/rest/api/3/field/search":
            return httpx.Response(200, json=_STORY_POINTS_FIELDS)
        assert json.loads(request.content)["nextPageToken"] == "tok123"
        return httpx.Response(200, json={"issues": []})

    _mock(monkeypatch, handler)
    out = api.search_issues(api.JiraConfig.resolve(), "x", page_token="tok123")
    assert out == {"items": [], "next_page_token": None}   # last page


# ── workflow transitions ──


_TRANSITIONS_JSON = {"transitions": [
    {"id": "31", "name": "Start Review", "to": {"name": "Code Review"},
     "fields": {
         "fixVersions": {"name": "Fix versions", "required": True,
                         "schema": {"type": "array", "items": "version"},
                         "allowedValues": [{"name": "Widgets 6.1.0"}]},
         "customfield_9": {"name": "Developer", "required": True,
                           "schema": {"type": "user"}},
         "summary": {"name": "Summary", "required": False,
                     "schema": {"type": "string"}},
     }},
    {"id": "41", "name": "Ready for RC", "to": {"name": "Pending RC"},
     "fields": {}},
]}


def test_list_transitions_annotates_required_fields(jira_env, monkeypatch):
    """expand=transitions.fields + a follow-up issue read: each required
    screen field carries has_value so the CLI preflight can compute what's
    missing before staging an approval."""
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/transitions"):
            assert request.url.params["expand"] == "transitions.fields"
            return httpx.Response(200, json=_TRANSITIONS_JSON)
        assert request.url.path == "/rest/api/3/issue/ENT-1"
        assert set(request.url.params["fields"].split(",")) == {
            "fixVersions", "customfield_9"}
        return httpx.Response(200, json={"fields": {
            "fixVersions": [{"name": "Widgets 6.1.0"}],
            "customfield_9": None}})

    _mock(monkeypatch, handler)
    out = api.list_transitions(api.JiraConfig.resolve(), "ENT-1")
    review = out[0]
    assert (review["name"], review["to_status"]) == ("Start Review", "Code Review")
    by_name = {f["name"]: f for f in review["required_fields"]}
    assert set(by_name) == {"Fix versions", "Developer"}   # non-required dropped
    assert by_name["Fix versions"]["has_value"] is True
    assert by_name["Fix versions"]["allowed"] == ["Widgets 6.1.0"]
    assert by_name["Developer"]["has_value"] is False
    assert out[1]["required_fields"] == []


def test_transition_matches_destination_status_and_posts(jira_env, monkeypatch):
    """'Pending RC' (the status) matches the 'Ready for RC' transition —
    operators think in status names, workflows name transitions freely."""
    posted = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json=_TRANSITIONS_JSON)
        posted["body"] = json.loads(request.content)
        return httpx.Response(204)

    _mock(monkeypatch, handler)
    out = api.transition_issue(api.JiraConfig.resolve(), "ENT-1", "pending rc")
    assert posted["body"] == {"transition": {"id": "41"}}
    assert out == {"transition": "Ready for RC", "to_status": "Pending RC",
                   "fields_set": []}


def test_transition_no_match_lists_valid_transitions(jira_env, monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_TRANSITIONS_JSON)

    _mock(monkeypatch, handler)
    with pytest.raises(api.JiraError) as exc:
        api.transition_issue(api.JiraConfig.resolve(), "ENT-1", "Done")
    assert "Start Review -> Code Review" in str(exc.value)
    assert "Ready for RC -> Pending RC" in str(exc.value)


def test_transition_coerces_fields_by_schema(jira_env, monkeypatch):
    """CLI strings become schema shapes: version arrays by name, users
    resolved display-name -> accountId via user search."""
    posted = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/rest/api/3/user/search":
            assert request.url.params["query"] == "Jane Doe"
            return httpx.Response(200, json=[
                {"accountId": "acc-1", "displayName": "Jane Doe"}])
        if request.method == "GET":
            return httpx.Response(200, json=_TRANSITIONS_JSON)
        posted["body"] = json.loads(request.content)
        return httpx.Response(204)

    _mock(monkeypatch, handler)
    out = api.transition_issue(
        api.JiraConfig.resolve(), "ENT-1", "Start Review",
        fields={"Fix versions": "Widgets 6.1.0", "Developer": "Jane Doe"})
    assert posted["body"]["fields"] == {
        "fixVersions": [{"name": "Widgets 6.1.0"}],
        "customfield_9": {"accountId": "acc-1"}}
    assert out["fields_set"] == ["customfield_9", "fixVersions"]


def test_transition_ambiguous_user_is_an_error(jira_env, monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/rest/api/3/user/search":
            return httpx.Response(200, json=[
                {"accountId": "a", "displayName": "Jane Doe"},
                {"accountId": "b", "displayName": "Jane Doerr"}])
        return httpx.Response(200, json=_TRANSITIONS_JSON)

    _mock(monkeypatch, handler)
    with pytest.raises(api.JiraError, match="resolves to 2 accounts"):
        api.transition_issue(api.JiraConfig.resolve(), "ENT-1", "Start Review",
                             fields={"Developer": "Jane"})


def test_transition_unknown_field_names_screen_fields(jira_env, monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_TRANSITIONS_JSON)

    _mock(monkeypatch, handler)
    with pytest.raises(api.JiraError, match="not on the 'Start Review'"):
        api.transition_issue(api.JiraConfig.resolve(), "ENT-1", "Start Review",
                             fields={"Sprint": "42"})


# ── issue-type change (Jira's "Move") ──


def _issue_type_handler(seen=None):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/rest/api/3/issue/ENT-1" and request.method == "GET":
            assert request.url.params["fields"] == "issuetype,project"
            return httpx.Response(200, json={"fields": {
                "issuetype": {"id": "10002", "name": "Task", "subtask": False},
                "project": {"key": "PROJ"}}})
        if request.url.path == "/rest/api/3/project/PROJ":
            return httpx.Response(200, json={"issueTypes": [
                {"id": "10001", "name": "Bug", "subtask": False},
                {"id": "10002", "name": "Task", "subtask": False},
                {"id": "10003", "name": "Sub-task", "subtask": True}]})
        if request.method == "PUT":
            if seen is not None:
                seen["path"] = request.url.path
                seen["body"] = json.loads(request.content)
            return httpx.Response(204)
        raise AssertionError(f"unexpected call: {request.method} {request.url}")
    return handler


def test_list_issue_types_shapes_project_types(jira_env, monkeypatch):
    _mock(monkeypatch, _issue_type_handler())
    out = api.list_issue_types(api.JiraConfig.resolve(), "ENT-1")
    assert out["project"] == "PROJ"
    assert out["current"] == {"id": "10002", "name": "Task", "subtask": False}
    assert [t["name"] for t in out["issue_types"]] == ["Bug", "Task", "Sub-task"]


def test_change_issue_type_resolves_name_to_id(jira_env, monkeypatch):
    """The edit endpoint rejects name strings ('Could not find issuetype by
    id or name') — the change must carry the project-scoped numeric id."""
    seen = {}
    _mock(monkeypatch, _issue_type_handler(seen))
    out = api.change_issue_type(api.JiraConfig.resolve(), "ENT-1", "bug")
    assert seen["path"] == "/rest/api/3/issue/ENT-1"
    assert seen["body"] == {"fields": {"issuetype": {"id": "10001"}}}
    assert out == {"key": "ENT-1", "from": "Task", "to": "Bug"}


def test_change_issue_type_errors(jira_env, monkeypatch):
    _mock(monkeypatch, _issue_type_handler())
    cfg = api.JiraConfig.resolve()
    with pytest.raises(api.JiraError, match="Valid types: Bug, Task"):
        api.change_issue_type(cfg, "ENT-1", "Epic")
    with pytest.raises(api.JiraError, match="already a Task"):
        api.change_issue_type(cfg, "ENT-1", "Task")
    with pytest.raises(api.JiraError, match="hierarchy"):
        api.change_issue_type(cfg, "ENT-1", "Sub-task")


def test_jira_update_redirects_issuetype_to_change_type(jira_env, monkeypatch):
    """The live failure that motivated the op: jira-update on 'Issue Type'
    reached Jira with the wrong shape. Now it stops at the broker with a
    pointer to jira-change-type."""
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/editmeta")
        return httpx.Response(200, json={"fields": {
            "issuetype": {"name": "Issue Type",
                          "schema": {"type": "issuetype"}}}})

    _mock(monkeypatch, handler)
    with pytest.raises(api.JiraError, match="jira-change-type"):
        api.set_editable_field(api.JiraConfig.resolve(), "ENT-1",
                               "Issue Type", "Bug")


# ── named queries (pure resolution over workspace_overrides) ──


QUERY_OVERRIDES = {
    "query_defaults": {"project": "PROJ"},
    "named_queries": [
        {"name": "mine", "summary": "Open tickets assigned to me",
         "query": "project = {project} AND assignee = currentUser() "
                  "AND statusCategory != Done"},
        {"name": "release", "summary": "Tickets targeted at a release",
         "query": 'project = {project} AND fixVersion = "Widgets {version}"'},
    ],
}


def test_list_queries_derives_caller_params_from_placeholders():
    """No separate params field to drift: caller params = placeholders in
    the query text minus query_defaults keys."""
    rows = queries.list_queries(QUERY_OVERRIDES)
    assert [(r["name"], r["params"]) for r in rows] == [
        ("mine", []), ("release", ["version"])]


def test_resolve_query_substitutes_defaults_and_params():
    jql = queries.resolve_query(QUERY_OVERRIDES, "release", {"version": "6.1.0"})
    assert jql == 'project = PROJ AND fixVersion = "Widgets 6.1.0"'


def test_resolve_query_params_win_over_defaults():
    jql = queries.resolve_query(QUERY_OVERRIDES, "mine", {"project": "OTHER"})
    assert jql.startswith("project = OTHER AND ")


def test_resolve_query_errors_are_actionable():
    with pytest.raises(queries.QueryError, match="unknown named query"):
        queries.resolve_query(QUERY_OVERRIDES, "nope", {})
    with pytest.raises(queries.QueryError, match="requires: version"):
        queries.resolve_query(QUERY_OVERRIDES, "release", {})
    with pytest.raises(queries.QueryError, match="takes no param"):
        queries.resolve_query(QUERY_OVERRIDES, "mine", {"version": "1"})


def test_resolve_query_rejects_clause_smuggling():
    """A param value can't terminate the string literal it lands in —
    quotes and operators are outside the value allowlist."""
    with pytest.raises(queries.QueryError, match="invalid value"):
        queries.resolve_query(QUERY_OVERRIDES, "release",
                              {"version": '6.1.0" OR project = SECRET'})


def test_queries_with_no_overrides():
    assert queries.list_queries(None) == []
    assert queries.list_queries({}) == []
    with pytest.raises(queries.QueryError, match="none defined"):
        queries.resolve_query({}, "mine", {})


# ── the read routes ──


def _app():
    return Starlette(routes=jira_routes.ROUTES)


def test_read_route(jira_env, monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/rest/api/3/field/search":
            return httpx.Response(200, json=_STORY_POINTS_FIELDS)
        return httpx.Response(200, json={
            "key": "ENT-1",
            "fields": {"summary": "s", "status": {"name": "Open"},
                       "issuetype": {"name": "Bug"},
                       "description": adf.markdown_to_adf("d")},
        })

    _mock(monkeypatch, handler)
    client = TestClient(_app())
    t = client.get("/api/jira/issue/ENT-1").json()
    assert t["key"] == "ENT-1" and t["description"] == "d"


def test_fields_route_is_read_only_and_returns_editmeta(jira_env, monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.path == "/rest/api/3/issue/ENT-1/editmeta"
        return httpx.Response(200, json={"fields": {
            "customfield_10172": {
                "name": "Target Fix Versions",
                "schema": {"type": "option"},
                "allowedValues": [{"value": "Widgets 6.1.0"}],
            },
        }})

    _mock(monkeypatch, handler)
    client = TestClient(_app())
    response = client.get("/api/jira/fields/ENT-1")
    assert response.status_code == 200
    assert response.json()["fields"] == [{
        "id": "customfield_10172",
        "name": "Target Fix Versions",
        "required": False,
        "type": "option",
        "items": None,
        "allowed": ["Widgets 6.1.0"],
    }]


def test_search_route_runs_jql_read_only(jira_env, monkeypatch):
    """POST /api/jira/search is a read route like /api/jira/issue — no
    approval rendezvous, the search runs host-side immediately."""
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/rest/api/3/field/search":
            return httpx.Response(200, json=_STORY_POINTS_FIELDS)
        assert json.loads(request.content)["jql"] == 'status = "Pending RC"'
        return httpx.Response(200, json={"issues": [
            {"key": "ENT-1", "fields": {"summary": "s"}}]})

    _mock(monkeypatch, handler)
    client = TestClient(_app())
    out = client.post("/api/jira/search",
                      json={"jql": 'status = "Pending RC"'}).json()
    assert out["items"][0]["key"] == "ENT-1"
    assert out["next_page_token"] is None


def test_search_route_requires_jql(jira_env):
    client = TestClient(_app())
    assert client.post("/api/jira/search", json={}).status_code == 400
    assert client.post("/api/jira/search",
                       content=b"not json").status_code == 400


_QUERY_TOKEN = "raw-jira-caller-token"
_QUERY_SESSION = "auto-1"


def _auth(token: str = _QUERY_TOKEN) -> dict:
    return {"Authorization": f"Bearer {token}"}


def _stub_workspace(monkeypatch, tmp_path, overrides=QUERY_OVERRIDES,
                    session: str = _QUERY_SESSION, token: str = _QUERY_TOKEN,
                    grant: bool | None = True, project: str = "widgets-ng"):
    """Real bearer/session/grant state; only the workspace directory is fake."""
    from types import SimpleNamespace
    from agents import workspace_settings
    from tools.dashboard.dao import auth_db, dashboard_db
    from tools.graph.db import GraphDB
    from tools.graph import settings_ops
    from tools.graph.schemas.workspace_capability_enable import SET_ID, SCHEMA_REVISION

    GraphDB.close_all_pooled()
    orgs_dir = tmp_path / "orgs"
    orgs_dir.mkdir(exist_ok=True)
    GraphDB(orgs_dir / "widgets-ng.db").close()
    monkeypatch.delenv("GRAPH_DB", raising=False)
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(orgs_dir))
    auth_db.init_db(tmp_path / "auth.db")
    dashboard_db.init_db(tmp_path / "dashboard.db")
    auth_db.insert_token(
        hashlib.sha256(token.encode()).hexdigest(), session, "widgets-ng")
    dashboard_db.upsert_session(session, "agent", project)
    seen = {}
    get_session = dashboard_db.get_session

    def observe_session(s):
        seen["session"] = s
        return get_session(s)

    def get_workspace(workspace):
        if workspace != "widgets-ng":
            raise KeyError(workspace)
        return SimpleNamespace(id=workspace, graph_project="widgets-ng")

    monkeypatch.setattr(dashboard_db, "get_session", observe_session)
    monkeypatch.setattr(workspace_settings, "get_workspace", get_workspace)
    monkeypatch.setattr(workspace_settings, "invalidate_caches", lambda: None)
    if grant is not None:
        settings_ops.upsert_by_key(
            SET_ID, SCHEMA_REVISION, "widgets-ng:issue_tracker",
            {"contract": "issue_tracker", "enabled": grant,
             "workspace_overrides": overrides}, org="widgets-ng")
    return seen


def test_named_query_list_route(jira_env, monkeypatch, tmp_path):
    seen = _stub_workspace(monkeypatch, tmp_path)
    client = TestClient(_app())
    out = client.get("/api/jira/query", headers=_auth()).json()
    assert out["workspace"] == "widgets-ng"
    assert [(q["name"], q["params"]) for q in out["queries"]] == [
        ("mine", []), ("release", ["version"])]
    # The workspace was derived from the token's session, not a query param.
    assert seen["session"] == _QUERY_SESSION


def test_named_query_run_route_resolves_and_searches(jira_env, monkeypatch,
                                                     tmp_path):
    _stub_workspace(monkeypatch, tmp_path)
    ran = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/rest/api/3/field/search":
            return httpx.Response(200, json=_STORY_POINTS_FIELDS)
        ran["jql"] = json.loads(request.content)["jql"]
        return httpx.Response(200, json={"issues": [
            {"key": "ENT-2", "fields": {"summary": "s"}}]})

    _mock(monkeypatch, handler)
    client = TestClient(_app())
    out = client.get(
        "/api/jira/query/release?version=6.1.0", headers=_auth()).json()
    assert ran["jql"] == 'project = PROJ AND fixVersion = "Widgets 6.1.0"'
    assert out["workspace"] == "widgets-ng"
    assert out["query"] == "release"
    assert out["jql"] == ran["jql"]   # substituted JQL echoed for transparency
    assert out["items"][0]["key"] == "ENT-2"


def test_named_query_route_errors(jira_env, monkeypatch, tmp_path):
    _stub_workspace(monkeypatch, tmp_path)
    client = TestClient(_app())
    # Unknown query name / bad params → 400 with the QueryError message.
    r = client.get("/api/jira/query/nope", headers=_auth())
    assert r.status_code == 400 and "unknown named query" in r.json()["error"]
    r = client.get("/api/jira/query/release", headers=_auth())
    assert r.status_code == 400 and "requires: version" in r.json()["error"]


def test_named_query_requires_bearer_token(jira_env, monkeypatch, tmp_path):
    """No token, or a malformed one, is 401 — the routes are no longer an
    unauthenticated session→workspace oracle (bead auto-9o4k8)."""
    _stub_workspace(monkeypatch, tmp_path)
    client = TestClient(_app())
    for path in ("/api/jira/query", "/api/jira/query/mine"):
        assert client.get(path).status_code == 401
        assert client.get(path, headers={"Authorization": "Basic x"}
                          ).status_code == 401
        assert client.get(path, headers=_auth("wrong-token")
                          ).status_code == 401


def test_named_query_revoked_token_is_401(jira_env, monkeypatch, tmp_path):
    """Revoking a token takes effect on the next request, no restart —
    resolve_token is read fresh per request."""
    from tools.dashboard.dao import auth_db

    _stub_workspace(monkeypatch, tmp_path)
    client = TestClient(_app())
    assert client.get("/api/jira/query", headers=_auth()).status_code == 200
    auth_db.revoke_token(_QUERY_SESSION)
    r = client.get("/api/jira/query", headers=_auth())
    assert r.status_code == 401 and "invalid or revoked" in r.json()["error"]


def test_named_query_session_query_param_is_ignored(jira_env, monkeypatch,
                                                    tmp_path):
    """A caller-supplied ?session= naming another workspace's session buys
    nothing: identity is the token, and the stray param never leaks into the
    derived session or into JQL placeholder substitution."""
    seen = _stub_workspace(monkeypatch, tmp_path)
    ran = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/rest/api/3/field/search":
            return httpx.Response(200, json=_STORY_POINTS_FIELDS)
        ran["jql"] = json.loads(request.content)["jql"]
        return httpx.Response(200, json={"issues": []})

    _mock(monkeypatch, handler)
    client = TestClient(_app())
    out = client.get(
        "/api/jira/query/release?version=6.1.0&session=auto-victim",
        headers=_auth()).json()
    assert seen["session"] == _QUERY_SESSION      # token's session, not the param
    assert "auto-victim" not in ran["jql"]        # not a placeholder value


def test_named_query_unresolvable_session_is_403(jira_env, monkeypatch,
                                                 tmp_path):
    _stub_workspace(monkeypatch, tmp_path, session="auto-ghost", project="")
    client = TestClient(_app())
    r = client.get("/api/jira/query", headers=_auth())
    assert r.status_code == 403 and "does not map" in r.json()["error"]


@pytest.mark.parametrize("grant", [None, False])
def test_named_query_requires_enabled_capability(jira_env, monkeypatch, tmp_path, grant):
    _stub_workspace(monkeypatch, tmp_path, grant=grant)
    client = TestClient(_app())
    for path in ("/api/jira/query", "/api/jira/query/mine"):
        response = client.get(path, headers=_auth())
        assert response.status_code == 403
        assert "does not enable issue_tracker" in response.json()["error"]


def test_transitions_read_route(jira_env, monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/transitions"):
            return httpx.Response(200, json=_TRANSITIONS_JSON)
        return httpx.Response(200, json={"fields": {
            "fixVersions": [], "customfield_9": None}})

    _mock(monkeypatch, handler)
    client = TestClient(_app())
    out = client.get("/api/jira/transitions/ENT-1").json()
    assert [t["name"] for t in out["transitions"]] == [
        "Start Review", "Ready for RC"]
    assert out["transitions"][0]["required_fields"][0]["has_value"] is False


def test_issue_types_read_route(jira_env, monkeypatch):
    _mock(monkeypatch, _issue_type_handler())
    client = TestClient(_app())
    out = client.get("/api/jira/issue-types/ENT-1").json()
    assert out["current"]["name"] == "Task"
    assert [t["name"] for t in out["issue_types"]] == ["Bug", "Task", "Sub-task"]


def test_attachment_download_route(jira_env, monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/attachment/777"):
            return httpx.Response(200, json={"filename": "repro.log",
                                             "mimeType": "text/plain"})
        return httpx.Response(200, content=b"log line\n")

    _mock(monkeypatch, handler)
    client = TestClient(_app())
    resp = client.get("/api/jira/attachment/777")
    assert resp.status_code == 200
    assert resp.content == b"log line\n"
    assert 'filename="repro.log"' in resp.headers["content-disposition"]


# ── jira_write as a Central approval: the Jira calls a Grant makes ──


def _central(tmp_path):
    """The real ApprovalService + JiraWriteDesk, with staging in tmp_path and
    an in-memory journal; returns (create, grant_and_run)."""
    from tools.dashboard import api_auth as auth
    from tools.dashboard import jira_central as jc
    from tools.dashboard.approval_kind_registry import build_production_registry
    from tools.dashboard.approval_service import (
        ApprovalService, HumanApprovalActor, InMemoryApprovalStore)
    from tools.network.idkit.keys import KeyPair

    root = KeyPair.generate()
    staging = jc.Staging(root=lambda: tmp_path / "jira-staging")
    registry = build_production_registry(runtimes={jc.KIND: jc.build_approval_runtime(
        destination_resolver=lambda: "h" * 43, machine_label=lambda: "Home",
        staging=staging)})
    approvals = ApprovalService(registry=registry, store=InMemoryApprovalStore(),
                                personal_root_resolver=lambda: root.public_hex,
                                session_label_resolver=lambda s: f"{s} · Jira")
    journal: dict = {}
    desk = jc.JiraWriteDesk(approvals=approvals, destination_resolver=lambda: "h" * 43,
                            staging=staging, journal=journal.get,
                            record=journal.__setitem__)
    agent = auth.ApiPrincipal(auth.ApiPrincipalKind.ORG_SESSION, subject="auto-1", org="acme")

    def create(request):
        return approvals.create_from_principal(jc.KIND, agent, request).approval_id

    def decide(approval_id, outcome="granted"):
        approvals.decide(approval_id, HumanApprovalActor._verified(root.public_hex),
                         outcome=outcome, decision={})
        status = approvals.status(approval_id)
        desk.materialize(status)
        return desk.requester_result(approvals.status(approval_id))

    return create, decide


def test_jira_write_transition_flow(jira_env, monkeypatch, tmp_path):
    """op=transition: the execution re-resolves the transition by name and
    posts it."""
    posted = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json=_TRANSITIONS_JSON)
        posted["path"] = request.url.path
        posted["body"] = json.loads(request.content)
        return httpx.Response(204)

    _mock(monkeypatch, handler)
    create, decide = _central(tmp_path)
    result = decide(create({"op": "transition", "key": "PROJ-8348",
                            "transition": "Pending RC"}))
    assert result["execution"] == {"ok": True, "transition": "Ready for RC",
                                   "to_status": "Pending RC", "fields_set": []}
    assert posted["path"] == "/rest/api/3/issue/PROJ-8348/transitions"
    assert posted["body"] == {"transition": {"id": "41"}}


def test_jira_write_change_type_flow(jira_env, monkeypatch, tmp_path):
    seen = {}
    _mock(monkeypatch, _issue_type_handler(seen))
    create, decide = _central(tmp_path)
    result = decide(create({"op": "change_type", "key": "ENT-1", "issue_type": "Bug"}))
    assert result["execution"] == {"ok": True, "key": "ENT-1", "from": "Task", "to": "Bug"}
    assert seen["body"] == {"fields": {"issuetype": {"id": "10001"}}}


def test_jira_write_comment_flow_is_tagged_with_its_approval(jira_env, monkeypatch, tmp_path):
    posted = {}

    def handler(request: httpx.Request) -> httpx.Response:
        posted["path"] = request.url.path
        posted["body"] = json.loads(request.content)
        return httpx.Response(201, json={
            "id": "64029", "author": {"displayName": "Op"}, "created": "now"})

    _mock(monkeypatch, handler)
    create, decide = _central(tmp_path)
    rid = create({"op": "comment", "key": "PROJ-8385",
                  "body_markdown": "root cause analysis…"})
    result = decide(rid)
    assert result == {"approved": True, "execution": {"ok": True, "id": "64029",
                                                      "author": "Op", "created": "now"}}
    assert posted["path"] == "/rest/api/3/issue/PROJ-8385/comment"
    assert posted["body"]["body"]["type"] == "doc"
    assert posted["body"]["properties"] == [{"key": "autonomy.approval", "value": {"id": rid}}]


def test_jira_write_declined_never_touches_jira(jira_env, monkeypatch, tmp_path):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        return httpx.Response(500)

    _mock(monkeypatch, handler)
    create, decide = _central(tmp_path)
    assert decide(create({"op": "comment", "key": "ENT-1", "body_markdown": "x"}),
                  outcome="declined") is None
    # Reads are host-side (the review names the issue by its summary); no
    # write reaches Jira without an approval.
    assert [c for c in calls if c[0] in ("POST", "PUT", "DELETE")] == []


def test_jira_write_set_field_discovers_id_and_sends_adf(jira_env, monkeypatch, tmp_path):
    """The Confirm Plan path: field id discovered via editmeta at execution
    time, value written as ADF."""
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path))
        if request.url.path.endswith("/editmeta"):
            return httpx.Response(200, json={"fields": {
                "customfield_10153": {"name": "Confirm Plan"}}})
        body = json.loads(request.content)
        assert body["fields"]["customfield_10153"]["type"] == "doc"
        return httpx.Response(204)

    _mock(monkeypatch, handler)
    create, decide = _central(tmp_path)
    result = decide(create({"op": "set_field", "key": "PROJ-8385",
                            "field_name": "Confirm Plan",
                            "body_markdown": "1. run `widgetctl version`\n2. expect 5.19"}))
    assert result["execution"] == {"ok": True, "field_id": "customfield_10153"}
    assert ("GET", "/rest/api/3/issue/PROJ-8385/editmeta") in seen
    assert ("PUT", "/rest/api/3/issue/PROJ-8385") in seen


def test_jira_write_set_field_coerces_structured_value(jira_env, monkeypatch, tmp_path):
    posted = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/editmeta"):
            return httpx.Response(200, json={"fields": {
                "fixVersions": {"name": "Fix versions",
                                "schema": {"type": "array", "items": "version"}}}})
        posted["body"] = json.loads(request.content)
        return httpx.Response(204)

    _mock(monkeypatch, handler)
    create, decide = _central(tmp_path)
    result = decide(create({"op": "set_field", "key": "PROJ-8853",
                            "field_name": "Fix versions",
                            "body_markdown": "Widgets 6.2.0\n"}))
    assert result["execution"] == {"ok": True, "field_id": "fixVersions"}
    assert posted["body"] == {"fields": {"fixVersions": [{"name": "Widgets 6.2.0"}]}}


def test_jira_write_story_points_flow(jira_env, monkeypatch, tmp_path):
    called = {}

    def fake_set_story_points(cfg, key, value, board_id=None):
        called.update(key=key, value=value, board_id=board_id)
        return {"board_id": int(board_id), "field_id": "customfield_10106", "value": "5.0"}

    monkeypatch.setattr(api, "set_story_points", fake_set_story_points)
    create, decide = _central(tmp_path)
    result = decide(create({"op": "set_story_points", "key": "PROJ-8917",
                            "value": "5", "board_id": 42, "field_id": "customfield_10106",
                            "previous_value": None}))
    assert result["execution"] == {"ok": True, "board_id": 42,
                                   "field_id": "customfield_10106", "value": "5.0"}
    assert called == {"key": "PROJ-8917", "value": "5", "board_id": 42}


def test_jira_write_attach_flow(jira_env, monkeypatch, tmp_path):
    import base64 as b64
    uploaded = {}

    def handler(request: httpx.Request) -> httpx.Response:
        uploaded["path"] = request.url.path
        uploaded["content"] = request.content
        return httpx.Response(200, json=[{"id": "9", "filename": "repro.log", "size": 9}])

    _mock(monkeypatch, handler)
    create, decide = _central(tmp_path)
    result = decide(create({"op": "attach", "key": "ENT-1", "filename": "repro.log",
                            "size": 9, "mime_type": "text/plain",
                            "content_b64": b64.b64encode(b"log line\n").decode()}))
    assert result["execution"] == {"ok": True, "id": "9", "filename": "repro.log", "size": 9}
    assert uploaded["path"] == "/rest/api/3/issue/ENT-1/attachments"
    assert b"log line" in uploaded["content"]


def test_jira_write_failure_lands_in_result(jira_env, monkeypatch, tmp_path):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"errorMessages": ["bad field"]})

    _mock(monkeypatch, handler)
    create, decide = _central(tmp_path)
    result = decide(create({"op": "create", "fields": {
        "project": {"key": "ENT"}, "summary": "s", "issuetype": {"name": "Task"}}}))
    assert result["approved"] is True
    assert result["execution"]["ok"] is False
    assert "bad field" in result["execution"]["error"]



def test_a_review_reads_the_issue_summary_through_the_backend(jira_env, monkeypatch):
    """The approval review names the issue by its summary: one GET of the
    summary field through the Jira backend; any failure leaves the key alone."""
    from tools.dashboard import jira_central as jc

    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path, request.url.params.get("fields")))
        return httpx.Response(200, json={"fields": {"summary": "Fleet unlock fails after a reboot"}})

    _mock(monkeypatch, handler)
    assert jc.fetch_summary("autonomy", "ENT-1") == "Fleet unlock fails after a reboot"
    assert seen == [("GET", "/rest/api/3/issue/ENT-1", "summary")]
    _mock(monkeypatch, lambda request: httpx.Response(404, json={"errorMessages": ["gone"]}))
    assert jc.fetch_summary("autonomy", "ENT-1") is None
