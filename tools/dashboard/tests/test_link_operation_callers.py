"""Every page that publishes or revokes a link sends what the server takes.

The pages' own tests stand in for the server, so what a page sends is compared
here with what the server takes."""
import re
from pathlib import Path

from tools.dashboard import link_operations

ROOT = Path(__file__).parents[1]
#: What a publish may carry (link_operations._plan_publish and what it calls).
PUBLISH = {"org", "target_type", "target_uuid", "meta", "invite_ref", "expires_at"}


def _calls():
    """(file, operation, the names in its request) for each call in a page."""
    for path in [*ROOT.glob("static/js/**/*.js"), *ROOT.glob("plugins/**/*.js")]:
        if "/tests/" in str(path) or path.name.endswith(".min.js"):
            continue
        source = path.read_text(errors="replace")
        for call in re.finditer(r"op:\s*'(publish|revoke)',\s*(?:requester:[^,]*,\s*)?request:\s*\{", source):
            depth, at, names, start = 1, call.end(), [], call.end()
            while depth:
                char = source[at]
                if char in "{([":
                    depth += 1
                elif char in "})]":
                    depth -= 1
                if (char == "," and depth == 1) or depth == 0:
                    part = source[start:at].strip()
                    if part:
                        names.append(re.match(r"\w+", part).group())
                    start = at + 1
                at += 1
            yield path.name, call.group(1), set(names)


def test_every_page_sends_what_a_link_operation_accepts():
    calls = list(_calls())
    assert {(name, op) for name, op, _ in calls} == {
        ("page.js", "publish"), ("page.js", "revoke"), ("asset-presence.js", "publish"),
        ("org-invite-link.js", "publish"), ("published-links.js", "revoke")}, "a new caller belongs in here"
    for name, op, names in calls:
        if op == "revoke":
            assert names == link_operations._REVOKE_FIELDS, name
        else:
            assert {"org", "target_type", "target_uuid"} <= names <= PUBLISH, name
