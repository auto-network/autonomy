"""``graph host-release``, and the row commands backup-setup.sh prints."""
import json
import re
import sys
from pathlib import Path

from tools.graph import cli
from tools.graph.schemas.host_release import HOST_RELEASE_SET_ID, parse_key
from tools.graph.schemas.registry import validate_payload

REPO = Path(__file__).resolve().parents[3]


def _run(monkeypatch, capsys, rows, *argv):
    monkeypatch.setattr(cli, "_dashboard_json",
                        lambda method, path, *a, **k: {"releases": rows})
    monkeypatch.setattr(sys, "argv", ["graph", "host-release", *argv])
    cli.main()
    return capsys.readouterr().out


ROW = {"subdir": "job", "file": "token", "vault_key": "job.token", "purpose": "a cron job",
       "path": "/run/autonomy-keycache/job/token", "present": False,
       "status": "unsealed", "detail": "job.token is not in the audited vault", "at": 1.0}


def test_each_row_shows_its_status_path_and_reason(monkeypatch, capsys):
    out = _run(monkeypatch, capsys, [ROW, {**ROW, "file": "b", "status": "not-released",
                                           "detail": "", "at": None}])
    assert "unsealed" in out and ROW["path"] in out and ROW["detail"] in out
    assert "not-released" in out and "file absent" in out


def test_no_rows_and_json(monkeypatch, capsys):
    assert "no autonomy.host.release rows" in _run(monkeypatch, capsys, [])
    assert json.loads(_run(monkeypatch, capsys, [ROW], "--json")) == [ROW]


def test_the_rows_backup_setup_prints_are_valid():
    text = (REPO / "tools/graph/backup-setup.sh").read_text()
    rows = re.findall(r"--key (backup:\S+) .*?--inline '(\{.*?\})'", text, re.S)
    assert sorted(parse_key(k)[1] for k, _ in rows) == [
        "b2-application-key", "b2-key-id", "restic-password"]
    for _, payload in rows:
        validate_payload(HOST_RELEASE_SET_ID, 1, json.loads(payload))
