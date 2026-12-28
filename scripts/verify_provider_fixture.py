"""Exercise the credential setup path inside the isolated test API container.

Use an in-process TestClient, the disposable verification database and a temporary
directory. Only the internal HTTP fixture is contacted. No provider file is mounted.
"""
import os
import secrets
import stat
import tempfile
from pathlib import Path

if (not __debug__ or os.getenv("AINOVEL_ISOLATED_TEST") != "1" or os.getenv("LLM_PROVIDER_FILE")
        or os.getenv("LLM_BASE_URL") != "http://fixture:8090/v1"
        or os.getenv("LLM_API_KEY") != "isolated-test-credential"):
    raise SystemExit("Refusing to run outside the isolated fixture container")

fixture = os.environ["LLM_BASE_URL"]
os.environ["DATABASE_URL"] = os.environ["DATABASE_URL"].rsplit("/", 1)[0] + "/ainovel_verify"
os.environ.update(LLM_BASE_URL="https://api.deepseek.com/v1", LLM_MODEL="", LLM_API_KEY="",
                  LLM_PROVIDER_TRUST_PROXY="true", LLM_PROVIDER_ALLOWED_URLS="")
from fastapi.testclient import TestClient
from app import gateway, main
from app.auth import COOKIE, issue_session
from app.db import engine

assert engine.url.database == "ainovel_verify"
destination = os.environ["LLM_BASE_URL"]
calls = []
key = secrets.token_urlsafe(24)
request = gateway._bounded_request


async def only_fixture(method, url, **kwargs):
    suffix = {"GET": "/models", "POST": "/chat/completions"}[method]
    assert url == destination + suffix
    assert kwargs["headers"]["Authorization"] == "Bearer " + key
    assert kwargs["trust_env"] is False and kwargs["follow_redirects"] is False
    calls.append(suffix)
    return await request(method, fixture + suffix, **kwargs)


gateway._bounded_request = only_fixture
with tempfile.TemporaryDirectory() as directory, TestClient(main.app) as c:
    path = Path(directory) / "provider.json"
    os.environ["LLM_PROVIDER_FILE"] = str(path)
    route = "/api/provider"
    preview = {"api_key": key, "base_url": destination}
    assert c.post(route + "/models", json=preview).status_code == 401
    c.cookies.set(COOKIE, issue_session())
    assert c.post(route + "/models", json=preview).status_code == 403
    c.headers.update({"Origin": "http://testserver", "X-AINovel-Client-Secure": "1"})
    assert not c.get(route).json()["configured"] and not calls
    models = c.post(route + "/models", json=preview)
    assert models.json() == {"models": ["serial-fixture"]} and not path.exists()
    saved = c.put(route, json={**preview, "model": models.json()["models"][0]})
    assert saved.status_code == 200 and saved.json()["configured"] and key not in saved.text
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert calls == ["/models"]
    settings = c.get("/api/settings")
    assert key not in settings.text and all(settings.json()[field] == "serial-fixture" for field in gateway.ROLE_FIELDS)
    assert gateway.credential().api_key == key
    assert c.post(route + "/test").json()["ok"]
    assert calls == ["/models", "/chat/completions"]
    assert key not in c.get(route).text
assert not path.exists()
print("Provider fixture OK: secure preview, no save until PUT, four roles, mode 0600, manual short test, no real provider.")
