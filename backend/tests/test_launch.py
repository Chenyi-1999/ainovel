from fastapi.testclient import TestClient
import pytest

from app import launch
from app.main import app


def test_launch_disabled_outside_private_entry(client, monkeypatch):
    monkeypatch.delenv("AINOVEL_SSH_LOGIN", raising=False)
    with pytest.raises(RuntimeError):
        launch.mint()
    assert client.post("/api/login/launch", content="no").status_code == 403


def test_single_use_login_only_from_same_origin_private_entry(client, monkeypatch):
    items = {}
    class Cache:
        def set(self, key, value, ex, nx):
            assert ex == 60 and nx and value == "1"
            items[key] = b"1"
            return True
        def getdel(self, key):
            return items.pop(key, None)
    monkeypatch.setenv("AINOVEL_SSH_LOGIN", "1")
    monkeypatch.setenv("LLM_PROVIDER_TRUST_PROXY", "true")
    monkeypatch.setattr(launch, "connection", Cache)
    token = launch.mint()
    assert all(token not in k for k in items)
    headers = {"Origin": "http://testserver", "X-AINovel-Client-Secure": "1"}
    with TestClient(app) as browser:
        assert browser.get("/api/me").status_code == 401
        assert browser.post("/api/login/launch", content=token, headers={"Origin": "http://testserver"}).status_code == 403
        assert browser.post("/api/login/launch", content=token, headers={**headers, "Origin": "https://bad.example"}).status_code == 403
        assert browser.post("/api/login/launch", content=token, headers=headers).status_code == 200
        assert browser.get("/api/me").status_code == 200
        assert not items
        assert browser.post("/api/login/launch", content=token, headers=headers).status_code == 401
        assert browser.post("/api/login/launch", content="bad" * 90, headers=headers).status_code == 401
