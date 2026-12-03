"""The Getting Started sign-in scan reports where it looked.

The scan runs in the dashboard container against /host-home; the Welcome
page tells the operator the host path instead (AUTONOMY_HOST_HOME), so a
failed scan names a folder the operator can check.
"""

from tools.dashboard.plugins.getting_started.entrypoints import api
from tools.graph import credential_import


def _empty_scan(monkeypatch):
    monkeypatch.setattr(credential_import, "operator_home", lambda: "/host-home")
    monkeypatch.setattr(
        credential_import, "run_import",
        lambda home, dry_run=False, harnesses=None: credential_import.ImportReport(),
    )


def test_scan_reports_the_host_home(monkeypatch):
    _empty_scan(monkeypatch)
    monkeypatch.setenv("AUTONOMY_HOST_HOME", "/home/tester")
    out = api._scan(False)
    assert out["home"] == "/home/tester"
    assert out["usable"] == []


def test_scan_home_is_none_without_the_mount(monkeypatch):
    _empty_scan(monkeypatch)
    monkeypatch.delenv("AUTONOMY_HOST_HOME", raising=False)
    assert api._scan(True)["home"] is None



def test_found_sign_ins_are_shown_and_only_the_chosen_one_is_imported(tmp_path, monkeypatch):
    """Operator, 2026-12-03: a sign-in found on the computer is offered, never
    used without asking; the import takes only the one the person picked."""
    (tmp_path / ".codex").mkdir()
    (tmp_path / ".codex" / "auth.json").write_text("{}")
    monkeypatch.setattr(credential_import, "operator_home", lambda: str(tmp_path))
    seen = []

    def run_import(home, dry_run=False, harnesses=None):
        seen.append((dry_run, harnesses))
        report = credential_import.ImportReport()
        for name in sorted(harnesses or credential_import.HARNESS_NAMES):
            report.add(credential_import.HarnessResult(name, credential_import.STATUS_NEEDS_SIGN_IN, "x"))
        return report

    monkeypatch.setattr(credential_import, "run_import", run_import)
    scanned = {row["harness"]: row for row in api._scan(True)["harnesses"]}
    assert scanned["codex"]["found"] is True and scanned["codex"]["where"] == "this computer"
    assert scanned["claude"]["found"] is False and scanned["claude"]["where"] is None
    api._scan(False, frozenset({"codex"}))
    assert seen[-1] == (False, frozenset({"codex"}))


def test_run_import_scans_only_the_named_harnesses(tmp_path, monkeypatch):
    called = []
    monkeypatch.setattr(credential_import, "import_claude", lambda *a, **k: called.append("claude") or credential_import.HarnessResult("claude", "x", "x"))
    monkeypatch.setattr(credential_import, "import_codex", lambda *a, **k: called.append("codex") or credential_import.HarnessResult("codex", "x", "x"))
    monkeypatch.setattr(credential_import, "import_grok", lambda *a, **k: called.append("grok") or credential_import.HarnessResult("grok", "x", "x"))
    credential_import.run_import(str(tmp_path), harnesses={"grok"})
    assert called == ["grok"]
