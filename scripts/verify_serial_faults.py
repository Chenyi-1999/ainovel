"""Real PostgreSQL, real internal HTTP, controlled bad responses, no external model."""
from collections import Counter
import hashlib
import json
import os
import time

import httpx

if (not __debug__ or os.getenv("AINOVEL_ISOLATED_TEST") != "1" or os.getenv("LLM_PROVIDER_FILE")
        or os.getenv("LLM_BASE_URL") != "http://fixture:8090/v1"
        or os.getenv("LLM_API_KEY") != "isolated-test-credential"):
    raise SystemExit("Only run in the isolated simulation API container")

os.environ["DATABASE_URL"] = os.environ["DATABASE_URL"].rsplit("/", 1)[0] + "/ainovel_verify"
from fastapi.testclient import TestClient
from sqlalchemy import select
from app import gateway, main, serial_api, worker
from app.auth import COOKIE, issue_session
from app.db import Job, Session, engine

assert engine.url.database == "ainovel_verify"
with Session() as db:
    assert not db.scalar(select(Job.id).where(Job.status.in_(("pending", "running"))))
serial_api.wake_worker = lambda: None
request = gateway.bounded_post
attempts = Counter()
injected = Counter()


def inject_fault(url, **kwargs):
    assert url == "http://fixture:8090/v1/chat/completions"
    body = kwargs["json"]
    assert body["model"] == "serial-fixture"
    spec = json.loads(body["messages"][1]["content"].rsplit("\n", 1)[-1])
    phase = spec.get("stage") or ("write" if "section_id" in spec else "audit")
    number = spec.get("number", spec.get("context", {}).get("chapter_number"))
    section = spec.get("section_id")
    key = (phase, number, section)
    attempts[key] += 1
    nth = attempts[key]
    if phase == "arc_plan" and nth == 1:
        injected["rate_limit"] += 1
        return httpx.Response(429, request=httpx.Request("POST", url))
    response = request(url, **kwargs)
    response.raise_for_status()
    obj = response.json()
    message = obj["choices"][0]["message"]
    result = json.loads(message["content"])
    if phase == "book_plan" and nth == 1:
        injected["malformed_plan"] += 1
        message["content"] = "{not-json"
    elif phase == "write" and (number, section, nth) == (3, 2, 1):
        injected["short_section"] += 1
        result["scenes"][0]["content"] = "这一节太短。"
        message["content"] = json.dumps(result, ensure_ascii=False)
    elif phase == "write" and (number, section, nth) == (4, 2, 1):
        injected["wrong_section"] += 1
        result["scenes"][0]["id"] = 1
        message["content"] = json.dumps(result, ensure_ascii=False)
    elif phase == "continuity" and ((number == 2 and nth == 1) or (number == 5 and nth <= 3)):
        injected["missing_evidence"] += 1
        result["quote"] = "本句从未出现在正文里。"
        message["content"] = json.dumps(result, ensure_ascii=False)
    return httpx.Response(200, request=response.request, json=obj)


gateway.bounded_post = inject_fault


def mark(chapters):
    return [(c["id"], c["revision"], hashlib.sha256(c["content"].encode()).hexdigest()) for c in chapters]


with TestClient(main.app) as c:
    c.cookies.set(COOKIE, issue_session())
    config = c.get("/api/settings").json()
    assert config["base_url"] == os.environ["LLM_BASE_URL"]
    assert all(config[key] == "serial-fixture" for key in gateway.ROLE_FIELDS)
    book = c.post("/api/novels", json={"premise": "雾港的领航员破解航海日志。"}).json()
    path = "/api/novels/" + book["id"]
    job = c.post(path + "/serial", json={
        "total_words": 6000, "target_words": 1000, "pause_after": 0, "max_calls": 60,
        "idempotency_key": "fault-acceptance"}).json()
    job_path = "/api/jobs/" + job["id"]
    deadline = time.monotonic() + 150
    committed = []
    resumed = False
    while time.monotonic() < deadline:
        current = c.get(job_path).json()
        chapters = c.get(path + "/chapters").json()
        assert len(chapters) == current["current"]
        assert mark(chapters[:len(committed)]) == committed
        committed = mark(chapters)
        if current["status"] == "succeeded":
            break
        if current["status"] == "failed":
            assert not resumed and current["current"] == 4 and current["result"]["review_ready"]
            assert "原句" in current["error"] and attempts["continuity", 5, None] == 3
            payload = {"max_calls": 60, "pause_after": 0, "expected_updated_at": current["updated_at"]}
            assert c.post(job_path + "/resume", json=payload).status_code == 200
            assert c.post(job_path + "/resume", json=payload).status_code == 409
            resumed = True
            continue
        assert current["status"] == "pending"
        claimed = worker.claim_job()
        if claimed is None:
            time.sleep(.5)
            continue
        assert claimed[0] == job["id"]
        worker.run_job(*claimed)
    else:
        raise AssertionError("Fault recovery exceeded test deadline")
    assert resumed and len(committed) == 6
    assert [chapter["number"] for chapter in chapters] == list(range(1, 7))
    assert all(len("".join(chapter["content"].split())) == 1000 for chapter in chapters)
    assert injected == {"rate_limit": 1, "malformed_plan": 1, "short_section": 1,
                        "wrong_section": 1, "missing_evidence": 4}
    assert attempts["write", 2, 1] == attempts["write", 4, 1] == attempts["write", 5, 1] == 1
    assert attempts["write", 4, 2] == attempts["write", 3, 2] == 2
    assert attempts["write", 3, 1] == 1
    assert attempts["continuity", 5, None] == 4 and attempts["audit", 5, None] == 1
    progress = c.get(path + "/serial").json()
    assert len(progress["notes"]) == 6 and progress["threads"][0]["status"] == "resolved"
    assert all(note["quote"] in chapters[note["number"]-1]["content"] for note in progress["notes"])
    calls = sum(attempts.values())
    recorded = c.get(path + "/usage").json()["requests"]
    assert current["result"]["calls_used"] == calls == recorded + 1
    assert c.delete(path).status_code == 200
    print(json.dumps({"simulated_faults": dict(injected), "calls_reserved": calls, "responses": recorded,
                      "committed_chapters": 6, "words": 6000, "prior_revisions_intact": True,
                      "stale_resume_rejected": True, "recovered": True}), flush=True)
