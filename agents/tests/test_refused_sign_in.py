"""A failed run stops the queue only when its sign-in was refused."""
import pytest

from agents.dispatcher import classify_failure

REFUSED = [
    'API Error: 401 {"type":"error","error":{"type":"authentication_error","message":"x"}}',
    "API Error: 401 Please run /login", "unexpected status 401 Unauthorized: x", "HTTP 401", "HTTP/1.1 401 Unauthorized",
    '"api_error_status":401,', '"status": 401}', "status code: 401", '"status_code":401', "OAuth token has expired",
    "Invalid authentication credentials",
]
NOT_REFUSED = [
    '"uuid":"7c401e2a-1401-4401-a401-9b2f0c401d11"', '"timestamp":"2026-12-24T19:14:01.401Z"', '"input_tokens":401,',
    '"cache_read_input_tokens":14012', '"id":"msg_01401"', "agents/x.py:401: AssertionError", "401 passed in 3 s",
    '"requestId":"req_401"', "status 4012", "port 8401",
]


def _run(tmp_path, where, text):
    if where == "transcript":
        folder = tmp_path / "sessions" / "p"
        folder.mkdir(parents=True)
        (folder / "s.jsonl").write_text(f'{{"type":"assistant"}}\n{text}\n')
    else:
        (tmp_path / ".docker-stderr").write_text(text)
    return classify_failure(str(tmp_path), 60)


@pytest.mark.parametrize("where", ["transcript", "stderr"])
@pytest.mark.parametrize("text", REFUSED)
def test_a_refused_sign_in_is_seen(tmp_path, where, text):
    assert _run(tmp_path, where, text) == "auth"


@pytest.mark.parametrize("where", ["transcript", "stderr"])
@pytest.mark.parametrize("text", NOT_REFUSED)
def test_the_number_alone_is_none(tmp_path, where, text):
    assert _run(tmp_path, where, text) != "auth"
