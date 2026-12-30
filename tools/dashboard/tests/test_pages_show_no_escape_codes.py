"""An escape such as backslash-u2026 is a character in a script. In the text of
a page it stands there as it is written, for everybody to read."""
import re
import subprocess
from html.parser import HTMLParser
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
CODE = re.compile(r"\\u[0-9a-fA-F]{4}")


class Shown(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.inside, self.found = 0, []

    def handle_starttag(self, tag, attrs):
        self.inside += tag in ("script", "style")
        self.found += [(self.getpos()[0], v) for k, v in attrs
                       if v and CODE.search(v) and not k.startswith(("x-", "@", ":", "on"))]

    def handle_endtag(self, tag):
        self.inside -= tag in ("script", "style") and self.inside > 0

    def handle_data(self, data):
        if not self.inside and CODE.search(data):
            self.found.append((self.getpos()[0], " ".join(data.split())))


def shown(html: str) -> list:
    page = Shown()
    page.feed(html)
    return page.found


def test_it_sees_one_in_a_text_and_none_in_a_script():
    assert shown(r"<p>Loading\u2026</p>") and shown(r'<p title="Loading\u2026"></p>')
    assert not shown(r"""<p x-text="'Loading\u2026'">Loading…</p><script>say('Loading\u2026')</script>""")


def test_no_page_shows_an_escape_code():
    pages = subprocess.run(["git", "ls-files", "tools/*.html"], cwd=REPO, capture_output=True, text=True, check=True).stdout.split()
    pages = [p for p in pages if "/tests/" not in p]
    assert len(pages) > 40
    found = {p: f for p in pages if (f := shown((REPO / p).read_text(errors="replace")))}
    assert not found
