"""Optional single-container mode: VTT_STATIC_DIR serves the built frontend, API routes still win."""

import importlib
import sys

import pytest
from fastapi.testclient import TestClient

pytestmark = pytest.mark.usefixtures("fake_auth")


def test_static_dir_serves_ui_and_keeps_api(tmp_path, monkeypatch):
    (tmp_path / "index.html").write_text("<html>ui</html>")
    monkeypatch.setenv("VTT_STATIC_DIR", str(tmp_path))
    import vtt_server.app  # noqa: F401  (ensure loaded)

    app_module = importlib.reload(sys.modules["vtt_server.app"])
    try:
        client = TestClient(app_module.app)
        assert "ui" in client.get("/").text
        assert client.get("/api/engines").status_code == 401  # the API is still served, and needs a login
        assert client.get("/health").status_code == 200
    finally:
        monkeypatch.setenv("VTT_STATIC_DIR", "")
        importlib.reload(sys.modules["vtt_server.app"])


def test_without_static_dir_root_is_api_info(monkeypatch):
    monkeypatch.setenv("VTT_STATIC_DIR", "")  # empty switches the UI off, even when a packaged copy exists
    app_module = importlib.reload(sys.modules["vtt_server.app"])
    try:
        assert "Welcome" in TestClient(app_module.app).get("/").json()["message"]
    finally:
        monkeypatch.setenv("VTT_STATIC_DIR", "")
        importlib.reload(sys.modules["vtt_server.app"])


def test_packaged_ui_is_the_default_when_no_directory_is_configured(tmp_path, monkeypatch):
    (tmp_path / "index.html").write_text("<html>packaged ui</html>")
    import vtt_server.app as app_module

    monkeypatch.delenv("VTT_STATIC_DIR", raising=False)
    monkeypatch.setattr(app_module, "_PACKAGED_UI", tmp_path)
    assert app_module._ui_dir() == tmp_path
    monkeypatch.setenv("VTT_STATIC_DIR", "")
    assert app_module._ui_dir() is None
    monkeypatch.setenv("VTT_STATIC_DIR", str(tmp_path / "missing"))
    assert app_module._ui_dir() is None


BANNER_TEXT = "Test environment: test data only. Anything you upload may be deleted."
SHELL = '<!doctype html><html><head><title>t</title></head><body class="x"><div id="app"></div></body></html>'


def _client_for(tmp_path, monkeypatch, environment):
    (tmp_path / "index.html").write_text(SHELL)
    monkeypatch.setenv("VTT_STATIC_DIR", str(tmp_path))
    if environment is None:
        monkeypatch.delenv("ENVIRONMENT", raising=False)
    else:
        monkeypatch.setenv("ENVIRONMENT", environment)
    return TestClient(importlib.reload(sys.modules["vtt_server.app"]).app)


@pytest.fixture
def restore_app(monkeypatch):
    yield
    monkeypatch.setenv("VTT_STATIC_DIR", "")
    monkeypatch.delenv("ENVIRONMENT", raising=False)
    importlib.reload(sys.modules["vtt_server.app"])


@pytest.mark.usefixtures("restore_app")
@pytest.mark.parametrize("path", ["/", "/index.html"])
def test_staging_pages_carry_the_test_data_banner_in_the_initial_html(tmp_path, monkeypatch, path):
    response = _client_for(tmp_path, monkeypatch, "staging").get(path)
    assert response.status_code == 200
    assert BANNER_TEXT in response.text  # in the HTML itself: a curl without JS must see it
    assert 'role="status"' in response.text
    assert '<div id="app">' in response.text  # the app is still there


@pytest.mark.usefixtures("restore_app")
@pytest.mark.parametrize("environment", [None, "production", "development"])
def test_other_environments_never_show_the_banner(tmp_path, monkeypatch, environment):
    response = _client_for(tmp_path, monkeypatch, environment).get("/")
    assert "test data only" not in response.text.lower()
    assert response.text == SHELL
