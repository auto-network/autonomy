"""Most tests here are about one organization; test_page_orgs.py and
test_several_orgs.py are about which ones there are."""
import pytest


@pytest.fixture(autouse=True)
def one_organization(monkeypatch):
    from tools.dashboard.plugins.summary import page_orgs, runtime
    one = ("autonomy",)
    monkeypatch.setattr(runtime, "orgs_now", lambda: page_orgs.Orgs(shown=one, members=one, unattended=one))
    real = runtime.own_rows

    def rows(org, *args, **kwargs):
        """It has no store on disk here: that is one with nothing in it,
        not one that can't be read, which a strict reading would say."""
        from pathlib import Path

        from tools.graph import settings_ops
        path = settings_ops._db_path(org)
        return [] if org == one[0] and not (path and Path(path).exists()) else real(org, *args, **kwargs)
    monkeypatch.setattr(runtime, "own_rows", rows)
