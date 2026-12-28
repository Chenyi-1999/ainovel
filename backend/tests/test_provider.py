"""Provider settings use local temporary files and mocked requests."""
import json
import os
import stat

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import gateway, provider
from app.auth import COOKIE
from app.db import Job, Session, Setting, Usage
from app.main import app

BEARER = "fixture-only-provider-key-83"
NEW_BEARER = "fixture-only-other-provider-key-97"
OPENAI = "https://api.openai.com/v1"
DEEPSEEK = "https://api.deepseek.com/v1"


@pytest.fixture
def private_dir(tmp_path, monkeypatch):
    path = tmp_path / "provider.json"
    monkeypatch.setenv("LLM_PROVIDER_FILE", str(path))
    monkeypatch.setenv("LLM_TRANSPORT", "http")
    monkeypatch.delenv("LLM_PROVIDER_ALLOWED_URLS", raising=False)
    monkeypatch.delenv("LLM_PROVIDER_TRUST_PROXY", raising=False)
    monkeypatch.setattr(provider, "_next_probe", 0.0)
    return path


@pytest.fixture
def connection(client, private_dir):
    with TestClient(app, base_url="https://testserver", cookies={COOKIE: client.cookies[COOKIE]}) as browser:
        yield browser


def save(connection, base_url=OPENAI, model="test-writer", api_key=BEARER):
    return connection.put("/api/provider", json={"base_url": base_url, "model": model, "api_key": api_key})


def upstream(content="OK", *, status=200, finish="stop"):
    def response(url, **options):
        return httpx.Response(status, json={
            "choices": [{"message": {"content": content}, "finish_reason": finish}],
            "usage": {"prompt_tokens": 20, "completion_tokens": 5},
        }, request=httpx.Request("POST", url))
    return response


def test_secure_config_roundtrip_and_snapshot(client, connection, private_dir, novel, monkeypatch):
    before = connection.get("/api/provider").json()
    assert before["enabled"] and before["secure"] and before["source"] == "environment" and before["configured"]
    assert before["base_url"] == os.environ["LLM_BASE_URL"]
    saved = save(connection)
    assert saved.status_code == 200
    data = saved.json()
    assert data["source"] == "file" and data["configured"] and data["secure"]
    assert data["base_url"] == OPENAI and data["model"] == "test-writer"
    assert BEARER not in saved.text
    assert BEARER not in repr(gateway.credential())
    assert connection.get("/api/provider").json() == data
    assert json.loads(private_dir.read_text(encoding="utf8"))["api_key"] == BEARER
    if os.name == "posix":
        assert stat.S_IMODE(private_dir.stat().st_mode) == 0o600
    credential = gateway.credential()
    requests = []

    def sent(url, **kwargs):
        requests.append((url, kwargs))
        return upstream("正文")(url, **kwargs)

    monkeypatch.setattr(gateway, "bounded_post", sent)
    assert gateway.complete(novel["id"], None, "outline", "大纲", "小说作者") == "正文"
    url, options = requests[0]
    assert url == OPENAI + "/chat/completions"
    assert options["headers"]["Authorization"] == f"Bearer {BEARER}"
    assert options["json"]["model"] == "test-writer"
    assert options["json"]["max_completion_tokens"] == 6500
    assert not options["follow_redirects"] and not options["trust_env"]
    with Session() as db:
        assert db.get(Setting, 1) is None
        assert db.scalar(select(Usage)).model == "test-writer"
    # An already-started request continues to use the selected endpoint and key.
    assert save(connection, DEEPSEEK, "new-model", NEW_BEARER).status_code == 200
    assert gateway.headers({"base_url": OPENAI}, credential)["Authorization"] == f"Bearer {BEARER}"
    assert gateway.headers({"base_url": DEEPSEEK})["Authorization"] == f"Bearer {NEW_BEARER}"


def test_overrides_are_bound_to_one_provider_revision(connection):
    with Session() as db:
        db.add(Setting(id=1, value={"outline_model": "stale-outline", "temperature": 1.2}))
        db.commit()
    assert gateway.settings()["outline_model"] == "stale-outline"
    assert save(connection).status_code == 200
    assert gateway.settings()["outline_model"] == "test-writer"
    response = connection.patch("/api/settings", json={"outline_model": "new-outline", "temperature": 0.5})
    assert response.status_code == 200
    assert connection.patch("/api/settings", json={"outline_model": BEARER}).status_code == 422
    with Session() as db:
        row = db.get(Setting, 1)
        assert row.value["provider_revision"] == gateway.credential().revision
        assert BEARER not in json.dumps(row.value)
    revision = gateway.credential().revision
    assert save(connection).status_code == 200
    assert gateway.credential().revision == revision
    assert gateway.settings()["outline_model"] == "new-outline"
    assert gateway.settings()["writing_model"] == "test-writer"
    assert gateway.settings()["temperature"] == 0.5
    assert "provider_revision" not in gateway.settings()
    assert save(connection, DEEPSEEK, "other-writer", NEW_BEARER).status_code == 200
    assert gateway.settings()["outline_model"] == "other-writer"
    assert gateway.settings()["temperature"] == 0.8


@pytest.mark.parametrize("base_url", [
    "http://api.openai.com/v1",
    "https://api.openai.com/v1/unapproved",
    "https://api.openai.com.evil.invalid/v1",
    "https://api.openai.com@evil.invalid/v1",
    "https://api.openai.com/v1?key=" + BEARER,
    "https://api.openai.com/v1#",
    "https://api.openai.com/%76%31",
    "https://api.openai.com/v1/../../",
    "https://api.openai.com/v1\\",
    "https://api.openai.com\v/v1",
    "https://127.0.0.1/v1",
])
def test_allowlist_rejects_untrusted_addresses(connection, private_dir, base_url):
    response = save(connection, base_url)
    assert response.status_code == 422 and BEARER not in response.text
    assert not private_dir.exists()


def test_additional_https_allowlist_exact_match(connection, monkeypatch):
    trusted = "https://llm.example.invalid/compatible/v1"
    monkeypatch.setenv("LLM_PROVIDER_ALLOWED_URLS", f" http://ignored.invalid/v1, {trusted}/ ")
    assert trusted in connection.get("/api/provider").json()["allowed_urls"]
    assert save(connection, trusted).status_code == 200
    with pytest.raises(ValueError, match="新的 API 密钥"):
        gateway.validate_base_url(trusted + "/other")
    response = save(connection, OPENAI)
    assert response.status_code == 422 and BEARER not in response.text
    assert gateway.credential().base_url == trusted


@pytest.mark.parametrize("body", [
    ("{" + BEARER).encode(),
    json.dumps({"base_url": OPENAI, "model": "model", "api_key": [BEARER]}).encode(),
    json.dumps({"base_url": OPENAI, "model": "model", "api_key": BEARER + "\r\nhost: invalid"}).encode(),
    json.dumps({"base_url": OPENAI, "model": [BEARER], "api_key": BEARER}).encode(),
    json.dumps({"base_url": OPENAI, "model": "model", "api_key": BEARER, "extra": BEARER}).encode(),
    b"[" * 1100 + BEARER.encode(),
    BEARER.encode() * 650,
])
def test_invalid_request_never_echoes_secret(connection, private_dir, body):
    response = connection.put("/api/provider", content=body, headers={"Content-Type": "application/json"})
    assert response.status_code in (413, 422)
    assert BEARER not in response.text
    assert not private_dir.exists()


def test_authentication_and_security_gates(client, connection, monkeypatch, private_dir):
    with TestClient(connection.app, base_url="https://testserver") as untrusted:
        assert untrusted.get("/api/provider").status_code == 401
        assert save(untrusted).status_code == 401
        assert untrusted.post("/api/provider/test").status_code == 401
    with TestClient(connection.app, cookies={COOKIE: client.cookies[COOKIE]}) as plain:
        assert save(plain).status_code == 403
        plain.headers["X-Forwarded-Proto"] = "https"
        plain.headers["X-AINovel-Client-Secure"] = "1"
        assert save(plain).status_code == 403
        monkeypatch.setenv("LLM_PROVIDER_TRUST_PROXY", "true")
        plain.headers["X-AINovel-Client-Secure"] = "0"
        assert save(plain).status_code == 403
        plain.headers["X-AINovel-Client-Secure"] = "1"
        assert save(plain).status_code == 200
    before = private_dir.read_bytes()
    monkeypatch.setenv("LLM_TRANSPORT", "claude_cli")
    assert not connection.get("/api/provider").json()["enabled"]
    assert save(connection, DEEPSEEK, "other", NEW_BEARER).status_code == 403
    assert private_dir.read_bytes() == before


def test_active_jobs_and_atomic_save_failures_preserve_old_file(connection, private_dir, novel, monkeypatch):
    assert save(connection).status_code == 200
    before = private_dir.read_bytes()
    with Session() as db:
        job = Job(novel_id=novel["id"], kind="write")
        db.add(job)
        db.commit()
        job_id = job.id
    assert save(connection, DEEPSEEK, "other", NEW_BEARER).status_code == 409
    assert connection.patch("/api/settings", json={"outline_model": "other"}).status_code == 409
    with Session() as db:
        db.get(Job, job_id).status = "succeeded"
        db.commit()
    with monkeypatch.context() as env:
        def fail(*args):
            raise PermissionError(NEW_BEARER)
        env.setattr(gateway.os, "replace", fail)
        response = save(connection, DEEPSEEK, "other", NEW_BEARER)
    assert response.status_code == 503
    assert NEW_BEARER not in response.text
    assert private_dir.read_bytes() == before and not list(private_dir.parent.glob(".provider-*"))


def test_invalid_private_file_never_falls_back_to_environment(connection, private_dir):
    private_dir.write_text(BEARER, encoding="utf8")
    response = connection.get("/api/provider")
    assert response.status_code == 503 and BEARER not in response.text
    assert not gateway.has_api_key()


def test_explicit_probe_once_and_without_novel_content(connection, monkeypatch, capsys):
    requests = []

    def send(url, **options):
        requests.append((url, options))
        return upstream("OK")(url, **options)

    monkeypatch.setattr(gateway, "bounded_post", send)
    assert save(connection).status_code == 200
    assert requests == []
    response = connection.post("/api/provider/test")
    assert response.json() == {"ok": True, "model": "test-writer", "message": "正文模型已通过短文本生成测试"}
    assert connection.post("/api/provider/test").status_code == 429
    assert len(requests) == 1
    url, options = requests[0]
    assert url == OPENAI + "/chat/completions"
    assert options["json"]["max_completion_tokens"] == 128
    assert options["json"]["messages"][-1]["content"] == "只回复 OK。"
    assert options["headers"]["Authorization"] == f"Bearer {BEARER}"
    assert not options["follow_redirects"]
    assert not capsys.readouterr().out
    with Session() as db:
        assert db.scalar(select(Usage)) is None


@pytest.mark.parametrize("status, echoed_body, finish", [
    (307, "redirect", "stop"),
    (401, BEARER, "stop"),
    (200, BEARER, "stop"),
    (200, "truncated", "length"),
    (200, "", "stop"),
])
def test_probe_return_and_redirect_do_not_leak_upstream(connection, monkeypatch, status, echoed_body, finish):
    assert save(connection).status_code == 200
    requests = []

    def send(url, **options):
        requests.append((url, options))
        response = upstream(echoed_body, status=status, finish=finish)(url, **options)
        response.headers["Location"] = "https://evil.invalid/" + BEARER
        return response

    monkeypatch.setattr(gateway, "bounded_post", send)
    response = connection.post("/api/provider/test")
    assert not response.json()["ok"]
    assert BEARER not in response.text and "evil.invalid" not in response.text
    assert len(requests) == 1 and requests[0][1]["follow_redirects"] is False


def test_probe_reports_missing_key(connection, monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "")
    submitted = connection.post("/api/provider/test")
    assert submitted.status_code == 422 and "请先填写" in submitted.text
    assert not gateway.has_api_key()


def test_misplaced_secrets_and_environment_reuse_are_rejected(connection, private_dir):
    assert save(connection, model="model-" + BEARER).status_code == 422
    assert not private_dir.exists()
    assert save(connection).status_code == 200
    for api_key in (BEARER, os.environ["LLM_API_KEY"]):
        denied = save(connection, DEEPSEEK, "other", api_key)
        assert denied.status_code == 422 and api_key not in denied.text
    denied = save(connection, DEEPSEEK, BEARER, NEW_BEARER)
    assert denied.status_code == 422 and BEARER not in denied.text
    assert gateway.credential().api_key == BEARER


def test_provider_csrf_check_applies_to_main_app(connection, private_dir):
    response = connection.put("/api/provider", headers={"Origin": "https://evil.invalid"}, json={
        "base_url": OPENAI, "model": "test-writer", "api_key": BEARER,
    })
    assert response.status_code == 403
    assert BEARER not in response.text and not private_dir.exists()


def test_preview_models_never_saves_or_reuses_supplier_credentials(connection, private_dir, monkeypatch):
    calls = []
    def read(url, **kwargs):
        assert kwargs["headers"]["Authorization"] == "Bearer " + BEARER
        assert not kwargs["trust_env"] and not kwargs["follow_redirects"]
        calls.append(url)
        rows = [{"id": item} for item in ["writer", "writer", "novel-v1", "bad id", "leak" + BEARER, "a" * 161]]
        return httpx.Response(200, json={"data": rows}, request=httpx.Request("GET", url))
    monkeypatch.setattr(gateway, "bounded_get", read)
    data = {"base_url": OPENAI, "api_key": BEARER}
    with TestClient(app, base_url="https://testserver") as other:
        assert other.post("/api/provider/models", json=data).status_code == 401
    for invalid in ({"base_url": "http://offsite.invalid/v1"}, {"model": "do-not-accept"}):
        response = connection.post("/api/provider/models", json={**data, **invalid})
        assert response.status_code == 422 and BEARER not in response.text and not calls
    response = connection.post("/api/provider/models", json=data)
    assert response.status_code == 200 and response.json()["models"] == ["novel-v1", "writer"]
    assert not private_dir.exists() and BEARER not in response.text
    assert save(connection).status_code == 200
    prior = private_dir.read_bytes()
    blocked = connection.post("/api/provider/models", json={**data, "base_url": DEEPSEEK})
    assert blocked.status_code == 422 and BEARER not in blocked.text
    assert calls == [OPENAI + "/models"] and private_dir.read_bytes() == prior


def test_per_request_ceiling_follows_provider_and_does_not_raise_short_limits(connection, novel, monkeypatch):
    assert save(connection).status_code == 200
    for bad in (-2, 1, 255, 18001, True, "4096"):
        assert connection.patch("/api/settings", json={"output_token_cap": bad}).status_code == 422
    assert connection.patch("/api/settings", json={"output_token_cap": 4096}).json()["output_token_cap"] == 4096
    captured = []
    def capture(url, **kwargs):
        captured.append(kwargs["json"]["max_completion_tokens"])
        return upstream("文本")(url, **kwargs)
    monkeypatch.setattr(gateway, "bounded_post", capture)
    for requested in (15000, 500):
        gateway.complete(novel["id"], None, "outline", "规划", "小说", max_tokens=requested)
    assert connection.post("/api/provider/test").json()["ok"]
    assert captured == [4096, 500, 128]
    assert save(connection, DEEPSEEK, "other-writer", NEW_BEARER).status_code == 200
    assert connection.get("/api/settings").json()["output_token_cap"] == 0


@pytest.mark.parametrize("status,code,expected", [
    (400, "bad_parameter", "单次输出上限"),
    (413, "too_long", "单次输出上限"),
    (422, "unsupported", "单次输出上限"),
    (402, None, "余额"),
    (429, "insufficient_quota", "余额"),
    (429, "billing_hard_limit_reached", "余额"),
    (429, "rate_limit", "限流"),
])
def test_provider_errors_classify_without_echo(connection, monkeypatch, status, code, expected):
    assert save(connection).status_code == 200
    def fail(url, **kwargs):
        return httpx.Response(status, json={"error": {"message": BEARER, "code": code}},
                              request=httpx.Request("POST", url))
    monkeypatch.setattr(gateway, "bounded_post", fail)
    result = connection.post("/api/provider/test")
    assert not result.json()["ok"] and expected in result.json()["message"] and BEARER not in result.text


@pytest.mark.parametrize("raw,count", [("100", 100), (10, 10), ("3.14", 0), (True, 0), (1.5, 0), (-2, 0),
                                      (2**40, 0), ("9" * 120, 0), (None, 0)])
def test_provider_usage_respects_database_range(raw, count):
    assert gateway.token_count(raw) == count
