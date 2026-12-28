"""Simulated story contracts over the real FastAPI, job and persistence paths."""
import json
import math
import sys
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import func, select, text

from app import gateway, serial_api, worker
from app.db import Chapter, Job, SerialArc, SerialNote, SerialRun, SerialState, Session, now
from app.length import count_body_words, word_bounds
from app.serial_context import latest_states
from app.serial_plan import (advance_threads, bounded, chapter_minimum, chapter_target, check_repetition, checked_arc, checked_note,
                             checked_plan, new_threads, relevant_threads, volume_ranges)
from app.serial_worker import reserve

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import serial_fixture as fixture


@pytest.fixture
def mock(monkeypatch):
    calls = []
    def complete(novel, job, purpose, prompt, system, **kwargs):
        data = json.loads(prompt.rsplit("\n", 1)[-1])
        calls.append((purpose, data, system))
        return fixture.answer(prompt, system)
    monkeypatch.setattr(gateway, "complete", complete)
    monkeypatch.setattr(serial_api, "wake_worker", lambda: None)
    return calls


def prefix(novel):
    return f"/api/novels/{novel['id']}"


def start(client, novel, **options):
    body = {"total_words": 3000, "target_words": 1000, "max_calls": 60, "pause_after": 0,
            "idempotency_key": "one-request", **options}
    response = client.post(prefix(novel) + "/serial", json=body)
    assert response.status_code == 200, response.text
    return response.json()


def fetch(client, job):
    return client.get(f"/api/jobs/{job['id']}").json()


def step():
    task = worker.claim_job()
    assert task
    worker.run_job(*task)


def drain(client, job, steps=18):
    for _ in range(steps):
        live = fetch(client, job)
        if live["status"] not in ("pending", "running"):
            return live
        step()
    raise AssertionError("run exceeded test bound")


def resume_body(client, job, **changes):
    return {"max_calls": 60, "pause_after": 0, "expected_updated_at": fetch(client, job)["updated_at"], **changes}


def resume(client, job, **changes):
    response = client.post(f"/api/jobs/{job['id']}/resume", json=resume_body(client, job, **changes))
    assert response.status_code == 200, response.text
    return response.json()


def test_end_to_end_with_memory_and_export(client, novel, mock):
    path = prefix(novel)
    assert client.get(path + "/serial").json()["job"] is None
    job = start(client, novel, style_preset="mystery")
    assert start(client, novel, style_preset="mystery")["id"] == job["id"]
    assert client.post(path + "/serial", json={"idempotency_key": "one-request"}).status_code == 409
    assert client.post(path + "/jobs", json={"kind": "write"}).status_code == 409
    assert client.patch("/api/settings", json={"temperature": 1.0}).status_code == 409
    final = drain(client, job)
    assert final["status"] == "succeeded", final
    assert final["current"] == 3 and 3000 <= final["result"]["words"] < 3300
    assert len(mock) == final["result"]["calls_used"] == 14
    details = client.get(path + "/serial").json()
    assert details["plan"]["style"]["voice"] and "推理" in mock[0][1]["context"]["style_guide"]
    assert len(details["arc"]["chapters"]) == 3 and not details["changed"]
    assert details["threads"][0]["status"] == "resolved"
    assert not client.get(path + "/memories").json()
    assert not client.get(path + "/foreshadows").json()
    assert all(note["quote"] and not note["stale"] for note in details["notes"])
    assert len(client.get(path + "/serial?before=2").json()["notes"]) == 1
    assert "prompt_snapshot" not in final["payload"] and "owner_token" not in final
    directory = client.get(path + "/chapters?summary=true").json()
    assert len(directory) == 3 and all("content" not in row for row in directory)
    chapters = [client.get("/api/chapters/" + row["id"]).json() for row in directory]
    assert chapters == client.get(path + "/chapters").json()
    assert sum(count_body_words(c["content"]) for c in chapters) == final["result"]["words"]
    assert all(c["status"] == "draft" for c in chapters)
    assert chapters[0]["content"] in client.get(path + "/export").text
    assert chapters[2]["content"] in client.get(path + "/export?format=md&from_chapter=3").text
    final_prompt = [data for purpose, data, system in mock if purpose == "write" and data["context"]["finale"]][0]
    assert final_prompt["context"]["thread_instructions"][0]["payoff"]
    assert any("全书收官" in system for _, _, system in mock)
    assert client.delete(path).status_code == 200
    with Session() as db:
        for model in (SerialNote, SerialArc, SerialRun, SerialState, Chapter, Job):
            assert db.scalar(select(func.count()).select_from(model)) == 0


def test_plan_only_trial_resume_replay_and_budget(client, novel, mock):
    job = start(client, novel, pause_after=-1, max_calls=1)
    planned = drain(client, job)
    assert planned["status"] == "paused" and planned["result"]["plan_ready"] and len(mock) == 1
    assert client.post(f"/api/jobs/{job['id']}/retry").status_code == 409
    assert client.post(prefix(novel) + "/serial", json={"idempotency_key": "another"}).status_code == 409
    req = resume_body(client, job, pause_after=1, max_calls=12)
    url = f"/api/jobs/{job['id']}/resume"
    assert client.post(url, json=req).status_code == 200
    assert drain(client, job)["current"] == 1
    assert client.post(url, json=req).status_code == 409
    assert worker.claim_job() is None
    resume(client, job, max_calls=12)
    partial = drain(client, job)
    assert partial["status"] == "paused" and partial["current"] == 2
    assert len(mock) == partial["result"]["calls_used"] == 12
    assert client.post(url, json=resume_body(client, job, max_calls=12)).status_code == 409
    resume(client, job)
    assert drain(client, job)["status"] == "succeeded"
    assert len(mock) == 14


def test_manual_edit_invalidates_and_refreshes_separately(client, novel, mock):
    job = start(client, novel, pause_after=1)
    assert drain(client, job)["current"] == 1
    path = prefix(novel)
    chapter = client.get(path + "/chapters").json()[0]
    body = chapter["content"].replace("第一次", "头一次") + "沈遥用木尺圈出最北边的岛。"
    assert client.patch("/api/chapters/" + chapter["id"], json={"revision": 1, "content": body}).status_code == 200
    progress = client.get(path + "/serial").json()
    assert progress["changed"] and progress["notes"][0]["stale"]
    with Session() as db:
        assert latest_states(db, novel["id"], 450, ["秋澜"]) == []
    assert client.post(f"/api/jobs/{job['id']}/resume", json=resume_body(client, job)).status_code == 409
    resume(client, job, refresh_context=True)
    step()
    assert mock[-1][0] == "confirm" and mock[-1][1]["content"] == body
    assert not client.get(path + "/serial").json()["notes"][0]["stale"]
    assert drain(client, job)["status"] == "succeeded"
    assert client.get("/api/chapters/" + chapter["id"]).json()["content"] == body
    assert client.get("/api/chapters/" + chapter["id"] + "/versions").json()[0]["content"] == chapter["content"]
    with Session() as db:
        state = latest_states(db, novel["id"], 450, ["秋澜"])
        assert len(state) == 1 and state[0]["number"] == 1


def test_after_external_append_only_fresh_run_can_continue(client, novel, mock):
    path = prefix(novel)
    job = start(client, novel, pause_after=1)
    assert drain(client, job)["status"] == "paused"
    assert client.post(path + "/chapters", json={"content": "作者补入的正文。"}).status_code == 200
    assert client.post(f"/api/jobs/{job['id']}/resume", json=resume_body(client, job, refresh_context=True)).status_code == 409
    assert client.post(f"/api/jobs/{job['id']}/finish").json()["status"] == "stopped"
    second = start(client, novel, idempotency_key="follow-up", total_words=1000)
    assert second["result"]["start_number"] == 3
    assert drain(client, second)["status"] == "succeeded"
    assert client.get(path + "/chapters").json()[1]["content"] == "作者补入的正文。"


def test_pause_during_provider_and_lease_takeover(client, novel, mock, monkeypatch):
    job = start(client, novel)
    step()
    step()
    original = gateway.complete
    def pause(*args, **kwargs):
        output = original(*args, **kwargs)
        assert client.post(f"/api/jobs/{job['id']}/pause").status_code == 200
        return output
    monkeypatch.setattr(gateway, "complete", pause)
    step()
    assert fetch(client, job)["status"] == "paused" and len(mock) == 3
    assert not client.get(prefix(novel) + "/chapters").json()
    resume(client, job)
    old_claim = worker.claim_job()
    with Session() as db:
        old = db.get(Job, job["id"])
        old.lease_until = now() - timedelta(minutes=2)
        db.commit()
    new_claim = worker.claim_job()
    assert old_claim[1] != new_claim[1]
    with pytest.raises(worker.Superseded):
        reserve(old, "过期")
    worker.run_job(*old_claim)
    assert len(mock) == 3
    monkeypatch.setattr(gateway, "complete", original)
    worker.run_job(*new_claim)
    assert fetch(client, job)["current"] == 1


def test_memory_failure_preserves_reviewed_draft_and_retries_only_memory(client, novel, mock, monkeypatch):
    job = start(client, novel)
    step()
    step()
    original = gateway.complete
    def reject(*args, **kwargs):
        result = original(*args, **kwargs)
        if args[2] == "confirm":
            data = json.loads(result)
            data["quote"] = "这段文字不在原文中"
            return json.dumps(data)
        return result
    monkeypatch.setattr(gateway, "complete", reject)
    for i in range(3):
        step()
        if i < 2:
            assert worker.claim_job() is None
            with Session() as db:
                db.get(Job, job["id"]).lease_until = now() - timedelta(seconds=1)
                db.commit()
    live = fetch(client, job)
    assert live["status"] == "failed" and live["result"]["review_ready"]
    assert not client.get(prefix(novel) + "/chapters").json()
    assert [c[0] for c in mock].count("write") == 2
    monkeypatch.setattr(gateway, "complete", original)
    resume(client, job)
    step()
    assert [c[0] for c in mock].count("write") == 2
    assert fetch(client, job)["current"] == 1


@pytest.mark.parametrize("raw", ["私密\x00输入", "不安全\udfff", "界" * 16000], ids=["null", "surrogate", "oversize"])
def test_unusable_section_never_remains_in_checkpoint(client, novel, mock, monkeypatch, raw):
    job = start(client, novel)
    step()
    step()
    monkeypatch.setattr(gateway, "complete", lambda *a, **kw: json.dumps({"title": "标题", "scenes": [{"id": 1, "content": raw}]}))
    step()
    with Session() as db:
        assert not db.get(SerialRun, job["id"]).staging
    assert fetch(client, job)["result"]["calls_used"] == 3


def test_key_required_and_oversized_count_rejected(client, novel, mock, monkeypatch):
    url = prefix(novel) + "/serial"
    assert client.post(url, json={"idempotency_key": "x", "target_words": 500, "total_words": 3_000_000}).status_code == 422
    monkeypatch.delenv("LLM_API_KEY")
    assert client.post(url, json={"idempotency_key": "x"}).status_code == 409
    assert not mock


def test_contracts_and_exact_recall_timing():
    spans = volume_ranges(1, 500)
    assert [n for span in spans for n in range(span["start"], span["end"] + 1)] == list(range(1, 501))
    value = fixture.object_for({"stage": "book_plan", "volume_ranges": spans})
    plan = checked_plan(value, 1, 500)
    threads = new_threads(plan)
    event = {"id": "F1", "status": "planted", "quote": "一把铜钥匙"}
    threads = advance_threads(threads, [event], 1)
    assert "payoff" not in relevant_threads(threads, 2, 2)[0]
    with pytest.raises(ValueError):
        advance_threads(threads, [{**event, "status": "resolved"}], 2)
    with pytest.raises(ValueError):
        advance_threads([{**threads[0], "plant": 50, "status": "planned"}], [event], 4)
    with pytest.raises(ValueError):
        advance_threads(threads, [{**event, "id": "ghost"}], 500)
    with pytest.raises(ValueError, match="重复"):
        check_repetition("可疑段落" * 180, [])
    with pytest.raises(ValueError):
        checked_plan({**value, "characters": [{"name": "不会泄露"}]}, 1, 500)
    with pytest.raises(ValueError):
        checked_arc({}, 1, 8, 1)
    assert bounded({"recalled_notes": ["否" * 30000]}) == {"recalled_notes": []}


@pytest.mark.parametrize("total,base", [(1000, 5000), (1_000_000, 2000), (3_000_000, 5000), (54321, 750), (1_000_000, 500)])
def test_measured_total_is_covered_even_if_every_chapter_hits_lower_bound(total, base):
    chapters = math.ceil(total / base)
    written = 0
    for remaining in range(chapters, 0, -1):
        target = chapter_target(total, written, remaining)
        assert 300 <= target <= 6000
        minimum, maximum = word_bounds(target, minimum_words=chapter_minimum(total, written, remaining))
        assert minimum <= target <= maximum
        written += minimum
        assert total - written <= 5400 * (remaining - 1)
    assert written >= total


@pytest.mark.parametrize("edit_while_paused", [True, False])
def test_prior_round_rebuilt_before_continuation(client, novel, mock, edit_while_paused):
    first = start(client, novel, total_words=5000)
    assert drain(client, first)["status"] == "succeeded"
    path = prefix(novel)
    if edit_while_paused:
        second = start(client, novel, idempotency_key="second", pause_after=1)
        assert drain(client, second)["current"] == 1
    chapter = client.get(path + "/chapters").json()[0]
    body = chapter["content"] + "这页是后来补上的。"
    assert client.patch("/api/chapters/" + chapter["id"], json={"revision": 1, "content": body}).status_code == 200
    assert client.get(path + "/serial").json()["stale_notes"] == (6 if edit_while_paused else 5)
    before = len(mock)
    if edit_while_paused:
        resume(client, second, refresh_context=True)
    else:
        second = start(client, novel, idempotency_key="second", max_calls=2)
        partial = drain(client, second)
        assert partial["status"] == "paused" and partial["result"]["calls_used"] == 2
        assert not partial["result"]["plan_ready"]
        resume(client, second)
    final = drain(client, second)
    assert final["status"] == "succeeded"
    assert [item[1]["number"] for item in mock[before:before+5]] == [1, 2, 3, 4, 5]
    assert mock[before][1]["content"] == body
    assert client.get(path + "/serial").json()["stale_notes"] == 0
    with Session() as db:
        assert db.get(SerialRun, first["id"]).threads[0]["last_number"] == 5
        assert db.get(SerialRun, second["id"]).threads[0]["last_number"] == 8
        assert latest_states(db, novel["id"], 9, ["秋澜"])[0]["number"] == 1
    assert final["result"]["words"] == sum(count_body_words(row["content"]) for row in
                                           client.get(path + "/chapters").json()[5:])
    assert final["result"]["calls_used"] == len(mock) - fetch(client, first)["result"]["calls_used"]

def test_usage_pause_line_is_cumulative_and_checked_before_next_request(client, novel, mock, monkeypatch):
    url = prefix(novel) + "/serial"
    assert client.post(url, json={"idempotency_key": "no-price", "cost_limit": 1}).status_code == 409
    assert client.patch("/api/settings", json={"input_price_per_million": 10,
                                               "output_price_per_million": 10}).status_code == 200
    original = gateway.complete

    def priced(novel_id, job_id, purpose, prompt, system, **kw):
        gateway.record_usage(novel_id, job_id, purpose, "fixture", gateway.settings(), 1000, 1000)
        return original(novel_id, job_id, purpose, prompt, system, **kw)
    monkeypatch.setattr(gateway, "complete", priced)
    job = start(client, novel, cost_limit=.055)
    partial = drain(client, job)
    assert partial["status"] == "paused" and partial["result"]["saved_sections"] == 1
    assert len(mock) == 3 and "金额" in partial["result"]["reason"]
    assert client.get(url).json()["spend"] == {"estimated": .06, "unpriced": 0, "needs_confirmation": False}
    assert client.post(f"/api/jobs/{job['id']}/resume", json=resume_body(client, job)).status_code == 409
    resume(client, job, cost_limit=.5)
    assert drain(client, job)["status"] == "succeeded"
    assert len(mock) == 14 and client.get(url).json()["spend"]["estimated"] == .28


def test_missing_usage_pauses_before_another_request(client, novel, mock):
    assert client.patch("/api/settings", json={"input_price_per_million": 1,
                                               "output_price_per_million": 5}).status_code == 200
    job = start(client, novel, cost_limit=1)
    partial = drain(client, job)
    assert partial["status"] == "paused" and len(mock) == 1 and "计费" in partial["result"]["reason"]
    assert client.post(f"/api/jobs/{job['id']}/resume", json=resume_body(client, job)).status_code == 409
    resume(client, job, accept_unpriced=True)
    assert drain(client, job)["status"] == "paused" and len(mock) == 2


def test_past_arcs_use_job_and_exclusive_cursor(client, novel, mock):
    job = start(client, novel)
    step()
    step()
    url = prefix(novel) + "/serial/arcs"
    assert client.get(url, params={"job_id": "other", "before": 5}).status_code == 409
    assert client.get(url, params={"job_id": job["id"], "before": 1}).json()["arcs"] == []
    page = client.get(url, params={"job_id": job["id"], "before": 2}).json()
    assert [a["start"] for a in page["arcs"]] == [1]

def test_even_serial_keeps_last_chapter_at_requested_length(client, novel, mock):
    job = start(client, novel, total_words=4000, target_words=2000)
    final = drain(client, job)
    assert final["result"]["words"] == 4000
    assert final["result"]["last_length"]["target_words"] == 2000
    audits = [item[1] for item in mock if item[0] == "audit"]
    assert [a["min_words"] for a in audits] == [1800, 2000]
    assert [a["max_words"] for a in audits] == [2200, 2200]


def test_final_chapter_under_total_is_never_published(client, novel, mock, monkeypatch):
    job = start(client, novel, total_words=2000, target_words=2000)
    step()
    step()
    real = gateway.complete

    def short(*args, **kwargs):
        data = json.loads(real(*args, **kwargs))
        if args[2] == "write":
            data["scenes"][0]["content"] = data["scenes"][0]["content"][:-10]
        return json.dumps(data)
    monkeypatch.setattr(gateway, "complete", short)
    step()
    assert fetch(client, job)["status"] == "pending"
    assert not client.get(prefix(novel) + "/chapters").json()
    assert "1990" in fetch(client, job)["result"]["reason"]
    monkeypatch.setattr(gateway, "complete", real)
    with Session() as db:
        db.get(Job, job["id"]).lease_until = now() - timedelta(seconds=1)
        db.commit()
    assert drain(client, job)["result"]["words"] == 2000
    writes = [(data["section_id"], system) for purpose, data, system in mock if purpose == "write"]
    assert [number for number, system in writes] == [1, 2, 3, 3]
    assert "重新写末节" in writes[-1][1]


def test_late_pricing_cannot_cover_a_later_missing_receipt(client, novel, mock, monkeypatch):
    assert client.patch("/api/settings", json={"input_price_per_million": 1,
                                               "output_price_per_million": 5}).status_code == 200
    original = gateway.complete
    delayed = []
    def answer(novel_id, job_id, purpose, prompt, system, **kw):
        if not delayed:
            from contextvars import copy_context
            delayed.append(copy_context())
        elif len(mock) == 1:
            # A response from the first request reaches us during the second.
            delayed[0].run(gateway.record_usage, novel_id, job_id, "outline", "fixture", gateway.settings(), 100, 100)
        else:
            gateway.record_usage(novel_id, job_id, purpose, "fixture", gateway.settings(), 100, 100)
        return original(novel_id, job_id, purpose, prompt, system, **kw)
    monkeypatch.setattr(gateway, "complete", answer)
    job = start(client, novel, cost_limit=5)
    assert drain(client, job)["status"] == "paused" and len(mock) == 1
    url = prefix(novel) + "/serial"
    assert client.get(url).json()["spend"]["needs_confirmation"]
    resume(client, job, accept_unpriced=True)
    assert drain(client, job)["status"] == "paused" and len(mock) == 2
    detail = client.get(url).json()
    assert detail["spend"] == {"estimated": .0006, "unpriced": 1, "needs_confirmation": True}
    assert "_usage_id" not in detail["job"]["result"]
    assert client.post(f"/api/jobs/{job['id']}/resume", json=resume_body(client, job)).status_code == 409
    resume(client, job, accept_unpriced=True)
    assert drain(client, job)["status"] == "succeeded"
    assert client.get(url).json()["spend"]["needs_confirmation"] is False


@pytest.mark.parametrize("content", [" " * 5 + "\n\t", "空", "旧" * 24001], ids=["whitespace", "too-short", "too-long"])
def test_unavailable_prior_notes_require_precise_consent_without_changing_text(client, novel, mock, content):
    path = prefix(novel)
    first = start(client, novel, total_words=2000)
    assert drain(client, first)["status"] == "succeeded"
    first_chapter = client.get(path + "/chapters").json()[0]
    saved = client.patch("/api/chapters/" + first_chapter["id"], json={"revision": 1, "content": content})
    assert saved.status_code == 200
    detail = client.get(path + "/serial").json()
    assert detail["unavailable_notes"] == [1] and detail["stale_notes"] == 2
    for skip in ([], [2], [1, 2]):
        refused = client.post(path + "/serial", json={"idempotency_key": "next", "skip_notes": skip})
        assert refused.status_code == 409
    before = len(mock)
    second = start(client, novel, idempotency_key="next", total_words=2000, max_calls=1, skip_notes=[1])
    assert drain(client, second)["status"] == "paused"
    assert mock[before][1]["number"] == 2
    thread = mock[before][1]["active_threads"][0]
    assert thread["allowed_events"] == ["planted"] and "payoff" not in thread
    assert client.get(path + "/serial").json()["skips_confirmed"]
    resume(client, second)
    assert drain(client, second)["status"] == "succeeded"
    detail = client.get(path + "/serial").json()
    assert detail["unavailable_notes"] == [1] and detail["stale_notes"] == 1
    assert not detail["skips_confirmed"]
    assert client.get(path + "/chapters").json()[0]["content"] == content
    with Session() as db:
        assert db.scalar(select(SerialNote).where(SerialNote.chapter_id == first_chapter["id"])).stale
        assert latest_states(db, novel["id"], 2, ["秋澜"]) == []


def test_resuming_after_edit_accepts_5500_word_final_chapter(client, novel, mock):
    path = prefix(novel)
    first = start(client, novel, total_words=10000, target_words=5000, pause_after=1)
    assert drain(client, first)["status"] == "paused"
    row = client.get(path + "/chapters").json()[0]
    saved = client.patch("/api/chapters/" + row["id"], json={"revision": 1, "content": row["content"][:4500]})
    assert saved.status_code == 200
    resume(client, first, refresh_context=True)
    final = drain(client, first)
    assert final["status"] == "succeeded"
    assert final["result"]["words"] == 10000
    assert final["result"]["last_length"]["target_words"] == 10000 - count_body_words(saved.json()["content"])


def test_length_repair_preserves_prefix_even_across_budget_pause(client, novel, mock, monkeypatch):
    job = start(client, novel, total_words=1600, target_words=1600, max_calls=5)
    original = gateway.complete
    def short(*args, **kwargs):
        data = json.loads(original(*args, **kwargs))
        if args[2] == "write" and data["scenes"][0]["id"] == 2:
            data["scenes"][0]["content"] = "略短。"
        return json.dumps(data, ensure_ascii=False)
    monkeypatch.setattr(gateway, "complete", short)
    paused = drain(client, job)
    assert paused["status"] == "paused" and paused["result"]["saved_sections"] == 1
    assert not client.get(prefix(novel) + "/chapters").json()
    monkeypatch.setattr(gateway, "complete", original)
    resume(client, job)
    final = drain(client, job)
    assert final["status"] == "succeeded" and final["result"]["words"] == 1600
    assert [d["section_id"] for p, d, _ in mock if p == "write"] == [1, 2, 2]
    assert final["result"]["calls_used"] == 8


def test_non_retryable_invalid_parameters_stop_with_one_reservation(client, novel, mock, monkeypatch):
    def rejected(*args, **kwargs):
        raise ValueError("模型拒绝请求参数，请核对模型设置中的单次输出上限")
    monkeypatch.setattr(gateway, "complete", rejected)
    job = start(client, novel)
    stopped = drain(client, job)
    assert stopped["status"] == "failed" and stopped["result"]["calls_used"] == 1
    assert "参数" in stopped["error"]
    assert worker.claim_job() is None

def test_outline_edits_take_priority_without_spoiling_future_volumes(client, novel, mock):
    job = start(client, novel, total_words=41_000, pause_after=-1)
    assert drain(client, job)["status"] == "paused"
    path = prefix(novel)
    outline = client.get(path).json()["outline"]
    assert outline["title"] == novel["title"]
    outline["world"] = "每次开闸都会带走一段记忆。"
    outline["ending"] = "最后的闸门在火山岛。"
    outline["style"]["voice"] = "第一人称回忆录。"
    outline["volumes"][1]["summary"] = "秘密航标在天空。"
    outline["threads"][0]["payoff"] = "潮痕暗藏地图。"
    assert client.patch(path, json={"outline": outline}).status_code == 200
    resume(client, job, refresh_context=True, pause_after=1)
    assert drain(client, job)["current"] == 1
    for _, spec, _ in mock:
        if not spec.get("context") or spec.get("stage") == "book_plan":
            continue
        ctx = spec["context"]
        assert ctx["world"] == outline["world"] and ctx["style"]["voice"] == outline["style"]["voice"]
        assert not ctx["author_outline"]
        assert "planned_ending" not in ctx
        packet = json.dumps(ctx, ensure_ascii=False)
        assert all(secret not in packet for secret in (outline["ending"], outline["volumes"][1]["summary"],
                                                       outline["threads"][0]["payoff"]))
    progress = client.get(path + "/serial").json()
    assert progress["plan"] == outline and progress["threads"][0]["status"] == "planted"
    assert "_created_outline" not in progress["job"]["result"]
    outline["threads"][0]["plant"] = 5
    assert client.patch(path, json={"outline": outline}).status_code == 200
    rejected = client.post(f"/api/jobs/{job['id']}/resume", json=resume_body(client, job, refresh_context=True))
    assert rejected.status_code == 409 and "自动伏笔" in rejected.text
    assert client.get(path + "/serial").json()["plan"]["threads"][0]["plant"] == 1
    assert len(client.get(path + "/chapters").json()) == 1


def test_revised_ending_reaches_final_volume(client, novel, mock):
    job = start(client, novel, pause_after=-1)
    assert drain(client, job)["status"] == "paused"
    path = prefix(novel)
    outline = client.get(path).json()["outline"]
    outline["ending"] = "她为海港留下一艘木船。"
    assert client.patch(path, json={"outline": outline}).status_code == 200
    resume(client, job, refresh_context=True)
    assert drain(client, job)["status"] == "succeeded"
    assert all(data["context"]["planned_ending"] == outline["ending"] for role, data, _ in mock if role == "write")


def test_retains_preexisting_author_outline_and_uses_its_world(client, novel, mock):
    path = prefix(novel)
    earlier = {"world": "没有人能重返旧大陆。", "ending": "旧世界坍塌。", "volumes": [{"title": "旧稿"}]}
    assert client.patch(path, json={"outline": earlier}).status_code == 200
    job = start(client, novel, total_words=41_000, pause_after=1)
    assert drain(client, job)["current"] == 1
    assert mock[0][1]["context"]["author_outline"] == earlier
    assert client.get(path).json()["outline"] == earlier
    ctx = next(data["context"] for role, data, _ in mock if role == "write")
    assert ctx["world"] == earlier["world"] and not ctx["author_outline"] and "planned_ending" not in ctx


@pytest.mark.parametrize("key, bad_value", [("threads", None), ("threads", [{"id": "F2"}]),
                                               ("volumes", []), ("world", []), ("title", None)])
def test_malformed_outline_refresh_returns_actionable_conflict(client, novel, mock, key, bad_value):
    job = start(client, novel, pause_after=-1)
    assert drain(client, job)["status"] == "paused"
    path = prefix(novel)
    outline = client.get(path).json()["outline"]
    outline[key] = bad_value
    assert client.patch(path, json={"outline": outline}).status_code == 200
    rejected = client.post(f"/api/jobs/{job['id']}/resume", json=resume_body(client, job, refresh_context=True))
    assert rejected.status_code == 409 and "同步本轮大纲" in rejected.text
    assert len(mock) == 1


def test_varied_fixture_only_injects_one_short_last_scene():
    spec = {"context": {"title": "模拟波动验收 · 雾港", "chapter_number": 37},
            "section_id": 3, "section_count": 3, "section_target_words": 667}
    def size(guide):
        result = fixture.answer(json.dumps(spec), guide)
        return len(json.loads(result)["scenes"][0]["content"])
    assert size("") == 100
    assert size("重新写末节") == 667
    spec["context"]["title"] = "普通模拟验收"
    assert size("") == 667

@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize("independent", [False, True])
def test_edited_outline_resume_across_generations(client, novel, mock, legacy, independent):
    path = prefix(novel)
    if independent:
        earlier = {"synopsis": "海港循环。", "ending": "旧城市坍塌。",
                   "volumes": [{"title": "旧稿", "summary": "原先的结局。"}]}
        if legacy:
            earlier["volumes"][0].update(start=1, end=3, number=1)
            earlier.update(style={"voice": "自编口吻"}, threads=[{"id": "作者伏笔"}])
        assert client.patch(path, json={"outline": earlier}).status_code == 200
    job = start(client, novel, pause_after=1)
    assert drain(client, job)["current"] == 1
    if legacy:
        with Session() as db:
            record = db.get(Job, job["id"])
            record.result = {k: v for k, v in record.result.items() if k not in ("_created_outline", "_outline_parts")}
            db.commit()
    outline = client.get(path).json()["outline"]
    outline["ending"] = "救生船上只有一只猫。"
    outline["volumes"][0].update(title="潮汐后的第一天", summary="她在大雾中听见猫叫。")
    assert client.patch(path, json={"outline": outline}).status_code == 200
    resume(client, job, refresh_context=True)
    assert drain(client, job)["status"] == "succeeded"
    ctx = [data["context"] for role, data, _ in mock if role == "write"][-1]
    assert ctx["planned_ending"] == outline["ending"]
    assert ctx["volume"]["summary"] == outline["volumes"][0]["summary"]
    assert ctx["volume"]["title"] == outline["volumes"][0]["title"]
    assert client.get(path).json()["outline"] == outline


def test_serial_protects_outline_from_manual_generation_and_retry(client, novel, mock):
    path = prefix(novel)
    with Session() as db:
        previous = Job(novel_id=novel["id"], kind="outline", status="failed")
        db.add(previous)
        db.flush()
        previous_id = previous.id
        db.commit()
    job = start(client, novel, pause_after=-1)
    assert drain(client, job)["status"] == "paused"
    assert client.post(path + "/jobs", json={"kind": "outline"}).status_code == 409
    assert client.post(f"/api/jobs/{previous_id}/retry").status_code == 409
    assert len(mock) == 1
    assert client.post(f"/api/jobs/{job['id']}/finish").status_code == 200
    assert client.post(path + "/jobs", json={"kind": "outline"}).status_code == 200


def test_refuse_unmapped_author_volume_change_before_any_call(client, novel, mock):
    path = prefix(novel)
    outline = {"volumes": [{"title": "原卷"}]}
    assert client.patch(path, json={"outline": outline}).status_code == 200
    job = start(client, novel, pause_after=-1)
    assert drain(client, job)["status"] == "paused"
    assert client.patch(path, json={"outline": {"volumes": [{"title": "新卷"}, {"title": "续卷"}]}}).status_code == 200
    r = client.post(f"/api/jobs/{job['id']}/resume", json=resume_body(client, job, refresh_context=True))
    assert r.status_code == 409 and "卷数" in r.json()["detail"]
    assert len(mock) == 1
    assert client.patch(path, json={"outline": outline}).status_code == 200
    resume(client, job, refresh_context=True)
    assert drain(client, job)["status"] == "succeeded"

def test_author_supplied_ending_and_volume_survive_planner_and_are_scoped_to_this_round(client, novel, mock):
    path = prefix(novel)
    earlier = {"world": "港口只有冬天。", "ending": "海边种满落叶松。",
               "volumes": [{"title": "原卷", "summary": "她在远海找到松果。"}]}
    assert client.patch(path, json={"outline": earlier}).status_code == 200
    job = start(client, novel)
    assert drain(client, job)["status"] == "succeeded"
    for role, data, _ in mock:
        if role == "write":
            ctx = data["context"]
            assert ctx["planned_ending"] == earlier["ending"]
            assert ctx["volume"]["summary"] == earlier["volumes"][0]["summary"]
    assert client.get(path).json()["outline"] == earlier


def test_new_round_does_not_repeat_previous_ending(client, novel, mock):
    path = prefix(novel)
    first = start(client, novel, pause_after=-1)
    assert drain(client, first)["status"] == "paused"
    outline = client.get(path).json()["outline"]
    outline["ending"] = "上部的结局不应再次指定。"
    assert client.patch(path, json={"outline": outline}).status_code == 200
    resume(client, first, refresh_context=True)
    assert drain(client, first)["status"] == "succeeded"
    second = start(client, novel, idempotency_key="next-book")
    assert drain(client, second)["status"] == "succeeded"
    ctx = [data["context"] for role, data, _ in mock if role == "write"][-1]
    assert ctx["planned_ending"] != outline["ending"]
