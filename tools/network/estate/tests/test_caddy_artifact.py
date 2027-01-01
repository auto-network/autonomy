"""The registry edge is reproduced from one authored Caddyfile shared by
every estate box — the single per-host value is the bind IP, supplied as
$AUTONOMY_BIND_IP by the caddy unit's environment (no per-host file)."""

from __future__ import annotations

from pathlib import Path
import re


ESTATE = Path(__file__).resolve().parents[1]
CADDYFILE = ESTATE / "caddy" / "estate.Caddyfile"
DEPLOY = ESTATE / "deploy-caddy.sh"
BIND = "{$AUTONOMY_BIND_IP}"


def test_one_authored_file_no_per_host_file():
    assert CADDYFILE.exists()
    assert not (ESTATE / "caddy" / "registry-ash-1.Caddyfile").exists()


def test_complete_caddyfile_has_exact_current_routes():
    text = CADDYFILE.read_text(encoding="utf-8")
    blocks = re.findall(r"(?m)^([^#\s(][^\s{]*) \{\n(.*?)^\}", text, re.S)
    assert [address for address, _ in blocks] == [
        "registry.auto.network",
        f"{BIND}:80",
        "relay.auto.network",
        "auto.network",
    ]
    for _address, body in blocks[:-1]:
        directives = [line.strip() for line in body.splitlines() if line.strip()]
        assert directives == ["import not_listed", "import registry_edge"]
    edge = text[text.index("(registry_edge) {"):text.index("# registry.auto.network: automatic")]
    assert "reverse_proxy 127.0.0.1:8477" in edge
    assert text.count("reverse_proxy") == 1
    assert "encode " not in text
    assert "base-url" not in text


def test_a_reload_keeps_connections_and_a_restart_lets_requests_wait_briefly():
    text = CADDYFILE.read_text(encoding="utf-8")
    proxy = text[text.index("reverse_proxy 127.0.0.1:8477 {"):]
    options = dict(line.split() for line in map(str.strip, proxy[:proxy.index("}")].splitlines()[1:])
                   if line and not line.startswith("#"))
    assert options == {"stream_close_delay": "720h", "lb_try_duration": "5s",
                       "lb_try_interval": "500ms"}


def test_the_apex_serves_three_pages_and_leaves_the_rest_to_the_registry():
    """A page whose file isn't there falls through to the registry."""
    text = CADDYFILE.read_text(encoding="utf-8")
    apex = text[text.index("\nauto.network {"):]
    assert "path /network/terms /network/privacy /network/data-retention\n" in apex
    assert "file {\n\t\t\troot /srv/autonomy-pages\n\t\t\ttry_files {path}.html" in apex
    assert "default-src 'none'; style-src 'unsafe-inline'; font-src 'self'; frame-ancestors 'none'" in apex
    assert apex.rstrip().endswith("handle {\n\t\timport registry_edge\n\t}\n}")


def test_the_front_page_and_its_files_need_no_restart_and_reach_nowhere():
    text = CADDYFILE.read_text(encoding="utf-8")
    home = text[text.index("\t@home {"):text.index("\t@plain {")]
    assert "path /\n" in home and "try_files /home.html" in home
    policy = re.search(r'Content-Security-Policy "([^"]*)"', home).group(1)
    assert policy.startswith("default-src 'none'; ") and "form-action 'none'" in policy
    assert "connect-src" not in policy and "http" not in policy
    asset = text[text.index("\t@asset {"):text.index("\t@font {")]
    allowed = re.compile(re.search(r"path_regexp (\S+)", asset).group(1))
    for name in ("home.webp", "a-1_b.min.png", "serif.woff2", "mark.svg"):
        assert allowed.match("/assets/" + name)
    for name in ("", "page.html", "run.js", ".hidden.png", "Upper.png", "sub/a.png", "../home.png"):
        assert not allowed.match("/assets/" + name)
    assert "sandbox" in asset and "browse" not in text


def test_the_pages_bring_their_typefaces_and_nothing_else():
    text = CADDYFILE.read_text(encoding="utf-8")
    font = text[text.index("\t@font {"):text.index("\t@page {")]
    allowed = re.compile(re.search(r"path_regexp (\S+)", font).group(1))
    for name in ("newsreader-latin.woff2", "hanken-grotesk-latin.woff2"):
        assert allowed.match("/network/fonts/" + name)
    for name in ("", "a.html", "a.js", "a.woff2.html", "../terms.html", "sub/a.woff2", "A.woff2"):
        assert not allowed.match("/network/fonts/" + name)
    assert "sandbox" in font


def test_no_host_specific_ip_only_the_bind_placeholder():
    text = CADDYFILE.read_text(encoding="utf-8")
    # The only per-host value is the placeholder, in exactly two places —
    # the global default_bind and the raw-IP vhost. No box's public IP is
    # baked in; the sole routable literal is the loopback registry target.
    assert "5.161.219.195" not in text
    routable = [ip for ip in re.findall(r"\d+\.\d+\.\d+\.\d+", text)
                if ip not in ("0.0.0.0",)]  # 0.0.0.0 only names a fallback
    assert set(routable) == {"127.0.0.1"}
    assert text.count(BIND) == 2


def test_global_default_bind_pins_listeners_via_placeholder():
    text = CADDYFILE.read_text(encoding="utf-8")
    assert re.search(
        r"(?m)^\{\n\s*default_bind \{\$AUTONOMY_BIND_IP\}\n", text)
    # default_bind covers every vhost; no redundant per-vhost bind lines.
    assert "\n\tbind " not in text


def test_deploy_passes_bind_ip_and_validates_before_install():
    script = DEPLOY.read_text(encoding="utf-8")
    assert "AUTONOMY_BIND_IP" in script
    # The caddy unit must carry the per-box IP so runtime + reload resolve it.
    assert "caddy.service.d" in script
    validate = script.index('caddy validate --config "$REMOTE_TMP"')
    install = script.index('install -m 0644')
    replace = script.index('mv "${DEST}.new" "$DEST"')
    # The main-path reload is the LAST one (an earlier reload lives in the
    # already-current branch, applying the bind env without a file change).
    reload_ = script.rindex("systemctl reload caddy")
    assert validate < install < replace < reload_
    # Validation runs with the same env caddy loads, so an unresolved
    # placeholder fails at validate, not at reload.
    assert 'AUTONOMY_BIND_IP="$BIND_IP" caddy validate' in script
    assert "cmp -s" in script
    assert 'diff -u "$DEST" "$REMOTE_TMP"' in script


def test_one_time_apex_append_path_is_gone():
    assert not (ESTATE / "deploy-apex-vhost.sh").exists()
    assert not (ESTATE / "caddy" / "auto.network.caddy").exists()


def test_no_log_line_keeps_the_request():
    """A share link's path is its credential, and an error line carries the
    whole request: path, address and headers."""
    text = CADDYFILE.read_text(encoding="utf-8")
    assert re.search(
        r"log default \{\s*format filter \{\s*wrap json\s*fields \{\s*request delete\s*\}", text)
    # The filter sits in the global block; a site's own `log` would write an
    # access log beside it, unfiltered.
    assert len(re.findall(r"(?m)^\s*log\b", text)) == 1


def test_a_request_body_is_bounded_above_the_largest_bundle():
    from tools.network.registry.app import MAX_BUNDLE_BYTES

    text = CADDYFILE.read_text(encoding="utf-8")
    limit = int(re.search(r"max_size (\d+)MB", text).group(1)) * 1_000_000
    envelope_and_hashes = 1_000_000
    # Exactly the registry's WebSocket routes are left out.
    from fastapi.routing import APIWebSocketRoute
    from tools.network.registry.app import create_app

    sockets = {re.sub(r"\{[^}]*\}", "*", route.path) for route in create_app().routes
               if isinstance(route, APIWebSocketRoute)}
    assert set(re.search(r"@bounded not path (.*)", text).group(1).split()) == sockets
    assert "request_body @bounded {" in text
    assert MAX_BUNDLE_BYTES * 4 / 3 + envelope_and_hashes < limit <= 16_000_000


def test_log_retention_is_at_most_fourteen_days():
    text = (ESTATE / "journal" / "autonomy-retention.conf").read_text(encoding="utf-8")
    kept = int(re.search(r"(?m)^MaxRetentionSec=(\d+)day$", text).group(1))
    file_open = int(re.search(r"(?m)^MaxFileSec=(\d+)day$", text).group(1))
    assert kept + file_open <= 14


def test_what_is_not_in_use_yet_takes_no_new_entries_and_a_registration_is_small():
    """Refused at the edge, for every hostname; reading and delisting pass."""
    text = CADDYFILE.read_text(encoding="utf-8")
    edge = text[text.index("(registry_edge) {"):text.index("# registry.auto.network: automatic")]
    matchers = {name: body.split("\n") for name, body in re.findall(r"(?m)^\t@(\w+) \{\n(.*?)\n\t\}", edge, re.S)}
    paths = {name: [path for line in lines if line.split()[0] == "path" for path in line.split()[1:]]
             for name, lines in matchers.items()}
    for name, wanted in (("notyet", ["/v1/listings", "/v1/attestations", "/v1/orgs/*/topics/*/witness"]),
                         ("registration", ["/v1/orgs"])):
        assert "\t\tmethod POST" in matchers[name]
        assert paths[name] == [path for each in wanted for path in (each, each + "/")]
    assert '\trespond @notyet "not in use yet" 503\n' in edge
    assert "\trequest_body @registration {\n\t\tmax_size 64KB\n\t}\n" in edge


def test_search_engines_list_the_public_pages_and_nothing_else():
    """Shared links, the API and the second names say so in a header, which a
    crawler reads only where robots.txt lets it in."""
    text = CADDYFILE.read_text(encoding="utf-8")
    edge = text[text.index("(registry_edge) {"):text.index("(not_listed) {")]
    unlisted = re.search(r"@unlisted path (.*)", edge).group(1).split()
    assert {"/l/*", "/v1/*", "/network/join"} <= set(unlisted)
    assert not {"/", "/install", "/install/*", "/network/*"} & set(unlisted)
    assert 'header @unlisted X-Robots-Tag "noindex, nofollow"' in edge
    assert '(not_listed) {\n\theader X-Robots-Tag "noindex, nofollow"\n}' in text
    apex = text[text.index("\nauto.network {"):]
    assert "not_listed" not in apex


def test_the_files_for_assistants_and_crawlers_are_served_once_they_are_there():
    text = CADDYFILE.read_text(encoding="utf-8")
    plain = text[text.index("\t@plain {"):text.index("\t@asset {")]
    assert "path /llms.txt /robots.txt\n" in plain and "file {\n\t\t\troot /srv/autonomy-pages" in plain
    home = text[text.index("\t@home {"):text.index("\t@plain {")]
    assert """Link `</llms.txt>; rel="describedby"; type="text/markdown"`""" in home
