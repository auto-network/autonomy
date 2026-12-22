from tools.summaryview import kit, vocabulary


def test_sanitize_keeps_kit_markup():
    page = ('<k-page><k-header id="h"><k-title>Hi</k-title><k-status state="working">w</k-status></k-header>'
            '<k-list id="plan"><k-item id="a" state="done">x<k-detail>d</k-detail></k-item></k-list></k-page>')
    out, lint = vocabulary.sanitize(page)
    assert lint.ok, lint.violations
    assert out == page


def test_sanitize_drops_scripts_handlers_styles_and_unknown_tags():
    bad = ('<k-page><k-header id="h"><k-title onclick="x()">Hi<script>alert(1)</script></k-title></k-header>'
           '<img src=x onerror=alert(1)><a href="javascript:alert(1)">link</a>'
           '<k-card id="c" style="background:url(http://evil)" class="x">t</k-card>'
           '<iframe src="https://evil"></iframe><svg><script>1</script></svg><style>*{}</style></k-page>')
    out, lint = vocabulary.sanitize(bad)
    low = out.lower()
    for needle in ("<script", "onclick", "onerror", "javascript:", "style=", "class=", "<iframe", "<svg",
                   "<style", "<img", "<a ", "evil"):
        assert needle not in low, needle
    assert "link" in out           # unknown inline element unwrapped, text kept
    assert '<k-card id="c">t</k-card>' in out
    assert not lint.ok and lint.dropped >= 8


def test_void_elements_do_not_swallow_following_content():
    out, _ = vocabulary.sanitize('<k-page><img src=x><k-card id="c">after</k-card></k-page>')
    assert '<k-card id="c">after</k-card>' in out


def test_enums_ids_and_duplicates_are_enforced():
    out, lint = vocabulary.sanitize(
        '<k-page><k-card id="Bad Id" tone="purple">a</k-card><k-card id="x">b</k-card>'
        '<k-card id="x">c</k-card><k-progress id="p" value="250"></k-progress></k-page>')
    assert 'tone=' not in out and 'Bad Id' not in out
    assert out.count('id="x"') == 1
    assert 'value="100"' in out
    msgs = " ".join(lint.violations)
    assert "bad id" in msgs and "not one of" in msgs and "duplicate id" in msgs and "missing id" in msgs


def test_exactly_one_page_root():
    _, lint = vocabulary.sanitize('<k-card id="a">x</k-card>')
    assert any("exactly one <k-page>" in v for v in lint.violations)


def test_apply_ops_by_id():
    base = '<k-page><k-header id="h"><k-title>A</k-title></k-header><k-list id="l"><k-item id="i1" state="next">one</k-item></k-list></k-page>'
    ops = vocabulary.parse_ops(
        '<k-ops><k-op do="replace" target="i1"><k-item id="i1" state="done">one</k-item></k-op>'
        '<k-op do="append" target="l"><k-item id="i2" state="active">two</k-item></k-op>'
        '<k-op do="insert-after" target="h"><k-alert id="al" tone="warn">!</k-alert></k-op></k-ops>')
    out, res = vocabulary.apply_ops(base, ops)
    assert res.applied == 3 and not res.failed
    assert '<k-item id="i1" state="done">one</k-item><k-item id="i2" state="active">two</k-item>' in out
    assert out.index('id="al"') < out.index('id="l"')
    out2, res2 = vocabulary.apply_ops(out, vocabulary.parse_ops('<k-op do="remove" target="i2"></k-op><k-op do="replace" target="nope">x</k-op>'))
    assert 'id="i2"' not in out2 and res2.failed == ["replace: no element with id 'nope'"]


def test_document_has_csp_nonce_and_resanitizes():
    doc = kit.document('<k-page><k-header id="h"><k-title>T</k-title></k-header><script>bad()</script></k-page>',
                       nonce="abc123")
    from html import unescape
    doc = unescape(doc)   # the CSP sits HTML-escaped in a meta attribute
    assert "script-src 'nonce-abc123'" in doc and "connect-src 'none'" in doc and "default-src 'none'" in doc
    assert "bad()" not in doc
    assert doc.count("<script") == 1 and '<script nonce="abc123">' in doc
    assert kit.IFRAME_SANDBOX == "allow-scripts"


def test_versions_are_stable_and_prefixed():
    assert kit.kit_version().startswith("kit-") and kit.kit_version() == kit.kit_version()
    assert kit.primer_version().startswith("primer-")
