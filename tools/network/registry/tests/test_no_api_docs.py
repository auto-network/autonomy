"""The public origin publishes no API browser and no schema."""

from starlette.testclient import TestClient

from tools.network.registry.app import create_app


def test_docs_redoc_and_schema_are_not_published(tmp_path):
    c = TestClient(create_app(db_path=tmp_path / "registry.db"))
    for path in ("/docs", "/redoc", "/openapi.json", "/docs/oauth2-redirect"):
        assert c.get(path).status_code == 404, path


def test_the_front_page_still_answers(tmp_path):
    c = TestClient(create_app(db_path=tmp_path / "registry.db"))
    assert c.get("/").status_code == 200
