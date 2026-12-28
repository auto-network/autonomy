"""What the patterns find among the invented cases (cases.py). The model's
part is measured on a computer that has one: passwords/measure.py."""
import collections
import json

import pytest

from tools.dashboard.plugins.librarians import passwords
from tools.dashboard.plugins.librarians.librarian import Block, Piece
from tools.dashboard.plugins.librarians.passwords import patterns
from tools.dashboard.plugins.librarians.passwords.cases import cases

CASES = cases()
LOGIN = "Copper" + "1987x"


def test_the_patterns_find_what_they_did_when_this_was_written():
    hit, of = collections.Counter(), collections.Counter()
    for c in CASES:
        of[c["group"]] += 1
        values = [f.identity for f in passwords.rules(Piece(c["text"], {}))]
        hit[c["group"]] += any(v in c["value"] or c["value"].split("\n")[0] in v for v in values) if c["value"] else bool(values)
    assert (hit["format"], hit["named"], hit["typed"], hit["said"]) >= (21, 33, 3, 3) and hit["harmless"] == 0, (hit, of)


@pytest.mark.parametrize("text", [
    "token = secrets.token_urlsafe(32)", "secret = self._secret or os.environ.get('SECRET')", "commit 9f8c1e02ab77", "password: ${DB_PASSWORD}", "max_tokens: 16000abc9",
    '"password_vault_name": "' + "a1b2c3-" * 4 + '"', "tokens = [row.token for row in rows9]", "Authorization: Bearer $CROSSTALK_TOKEN_FOR_THIS_1", "SECRET_FILE=/run/secrets/a1"])
def test_code_and_names_are_no_secrets(text):
    assert not passwords.rules(Piece(text, {}))


def test_what_is_kept_holds_nothing_of_the_text():
    for f in passwords.rules(Piece(f"the plan for Ana. password: {LOGIN} and more", {})):
        assert LOGIN not in json.dumps([f.keep, f.at]) and "Ana" not in json.dumps([f.keep, f.at])


def test_the_model_names_only_what_stands_there_and_can_be_one():
    piece = Piece("The code is 481593. Ask in auto-1224-180413.", {})
    reply = {"secrets": [{"value": v, "kind": k} for v, k in (("481593", "door code 481593"), ("never written", "x"), ("auto-1224-180413", "x"), ("", "x"))]}
    [f] = passwords.read(reply, Block((piece,)))
    assert (f.identity, f.keep["kind"], f.at) == ("481593", "secret", {"start": 12, "length": 6}) and "481593" not in json.dumps(f.keep)


def test_masked_text_keeps_everything_else():
    assert patterns.masked(f"password: {LOGIN} and more") == "password: **** and more"


def test_measuring_uses_the_librarians_own_question_and_counts_both_parts():
    from tools.dashboard.plugins.librarians.passwords import measure
    asked = []

    def ask(question, texts, *, engine, on_call):
        asked.append((question, engine))
        on_call({"input_tokens": 1000, "cache_read_tokens": 0, "output_tokens": 50})
        by_text = {p.text: c for c, p in measure.passages()}
        return [ValueError("x") if n == 0 else {"secrets": [{"value": by_text[t]["value"], "kind": "k"}] if by_text[t]["group"] == "said" else []}
                for n, t in enumerate(texts)]
    got = measure.measure({"endpoint": "e"}, ask=ask)
    assert asked == [(passwords.SECRETS.question, {"endpoint": "e"})] and got["unread"] == 1 and got["passages"] == len(CASES) + 60
    said, nothing = got["found"]["said"], got["found"]["nothing in it"]
    assert said["model"] == said["both"] == said["of"] and nothing == {"of": 60, "patterns": 0, "model": 0, "both": 0}
    assert set(got["missed"]) <= {c["name"] for c in CASES if c["group"] in ("named", "typed")}


@pytest.mark.parametrize("spoken,found", [(True, 1), (False, 0)])
def test_a_single_word_can_be_a_password_in_a_sentence_but_not_in_code(spoken, found):
    piece = Piece("say summer at the gate", {}, spoken=spoken)
    assert len(passwords.read({"secrets": [{"value": "summer", "kind": "password"}]}, Block((piece,)))) == found


@pytest.mark.parametrize("text,whole", [("try Summer77! on the page", "Summer77!"), ("it is Summer77. Then", "Summer77"), ("it is 'Summer77#%'", "Summer77#%"),
                                        ("it is **Summer77** now", "Summer77"), ("it is **Summer77!** now", "Summer77!"), ("not ~~Summer77~~ any more", "Summer77"),
                                        ("**It is Summer77**", "Summer77")])
def test_the_signs_a_model_leaves_off_belong_to_the_password(text, whole):
    [f] = passwords.read({"secrets": [{"value": "Summer77", "kind": "x"}]}, Block((Piece(text, {}),)))
    assert f.identity == whole and f.at["length"] == len(whole)
