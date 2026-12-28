"""Authenticated long-form control. Each resumption keeps its cumulative call ledger."""
import math
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import case, func, select, update
from sqlalchemy.exc import IntegrityError

from . import gateway, provider
from .auth import require_auth
from .db import Chapter, Job, Novel, SerialArc, SerialNote, SerialRun, Usage, now, serialize, uid
from .dependencies import database
from .length import count_body_words
from .prompts import selected_snapshot
from .serial_plan import (advance_threads, edited_author_plan, edited_plan, initial_author_plan, linked_outline,
                          new_threads, outline_parts)
from .services import assert_idle, get_or_404, wake_worker
from .story import fingerprint

router = APIRouter(prefix="/api", dependencies=[Depends(require_auth)])
RESUMABLE = ("paused", "failed", "cancelled")


class SerialInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    total_words: int = Field(default=1_000_000, ge=1000, le=3_000_000)
    target_words: int = Field(default=2000, ge=500, le=5000)
    style_preset: Literal["auto", "mystery", "adventure", "literary", "romance", "epic", "comedy"] = "auto"
    instructions: str = Field(default="", max_length=1500)
    pause_after: Literal[-1, 0, 1] = 1
    max_calls: int = Field(default=50, ge=1, le=50000)
    cost_limit: float | None = Field(default=None, gt=0, le=10000000, allow_inf_nan=False)
    skip_notes: list[int] = Field(default_factory=list, max_length=10000)
    prompt_template_id: str | None = Field(default=None, max_length=36)
    idempotency_key: str = Field(min_length=1, max_length=150)


class ResumeInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    max_calls: int = Field(ge=1, le=50000)
    pause_after: Literal[0, 1] = 1
    refresh_context: bool = False
    skip_notes: list[int] = Field(default_factory=list, max_length=10000)
    cost_limit: float | None = Field(default=None, gt=0, le=10000000, allow_inf_nan=False)
    accept_unpriced: bool = False
    expected_updated_at: str = Field(min_length=1, max_length=64)


def serial_public(job):
    data = serialize(job)
    if job.kind == "serial":
        data["payload"] = {key: value for key, value in job.payload.items()
                           if key not in ("prompt_snapshot", "instructions", "idempotency_key", "skip_notes")}
        data["result"] = {key: value for key, value in job.result.items() if not key.startswith("_")}
        data.pop("owner_token", None)
        data.pop("request_fingerprint", None)
    return data


def latest(db, novel_id):
    return db.scalar(select(Job).where(Job.novel_id == novel_id, Job.kind == "serial")
                     .order_by(Job.created_at.desc(), Job.id.desc()).limit(1))


def last_number(db, novel_id):
    return db.scalar(select(func.max(Chapter.number)).where(Chapter.novel_id == novel_id)) or 0


def checked_key():
    if not gateway.has_api_key():
        raise HTTPException(409, "请先在模型设置中保存 API 密钥和模型，再开始长篇写作")


def job_spend(db, job):
    # Count even requests with missing usage, including a crash between reservation
    # and network response. No token estimates are fabricated for these attempts.
    valid = (Usage.input_tokens > 0) & (Usage.output_tokens > 0) & (Usage.estimated_cost > 0)
    amount, priced = db.execute(select(func.sum(Usage.estimated_cost),
        func.sum(case((valid, 1), else_=0))).where(
        Usage.novel_id == job.novel_id, Usage.job_id == job.id)).one()
    used = job.result["calls_used"]
    missing = max(0, used - (priced or 0))
    reviewed = job.result.get("_cost_checked_through", 0)
    needs_confirmation = missing > 0 and used > reviewed
    # Each capped reservation checks every previous attempt. Only the next one
    # may be outstanding. A late receipt for an older attempt cannot cover it.
    if needs_confirmation and used == reviewed + 1 and job.result.get("_usage_id"):
        needs_confirmation = not db.scalar(select(Usage.id).where(
            Usage.id == job.result["_usage_id"], Usage.novel_id == job.novel_id,
            Usage.job_id == job.id, valid))
    return {"estimated": round(amount or 0, 9), "unpriced": missing,
            "needs_confirmation": needs_confirmation}


def check_cost_prices(limit):
    if limit is None:
        return
    config = gateway.settings()
    if not all(config.get(role + "_price_per_million", 0) > 0 for role in ("input", "output")):
        raise HTTPException(409, "请在模型设置中保存正数的输入、输出单价，再使用估算金额暂停功能")


def commit_wake(db, job):
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "本书已有任务或请求已提交，请刷新进度") from None
    wake_worker()
    return serial_public(job)


@router.post("/novels/{novel_id}/serial")
def start(novel_id: str, body: SerialInput, db=Depends(database)):
    provider.lock_configuration(db)
    book = get_or_404(db, Novel, novel_id)
    db.refresh(book, with_for_update=True)
    spec = body.model_dump(exclude={"idempotency_key"})
    if body.cost_limit is None:
        spec.pop("cost_limit", None)  # preserve keys from the first schema-3 release
    if not body.skip_notes:
        spec.pop("skip_notes")
    fingerprint_value = fingerprint({"kind": "serial", **spec})
    duplicate = db.scalar(select(Job).where(Job.novel_id == novel_id,
                                            Job.idempotency_key == body.idempotency_key))
    if duplicate:
        if duplicate.kind != "serial" or duplicate.request_fingerprint != fingerprint_value:
            raise HTTPException(409, "幂等键已用于不同任务")
        return serial_public(duplicate)
    assert_idle(db, novel_id)
    existing = latest(db, novel_id)
    if existing and existing.status in RESUMABLE:
        raise HTTPException(409, "上轮长篇仍可继续，请先恢复或结束本轮")
    count = math.ceil(body.total_words / body.target_words)
    if count > 2000:
        raise HTTPException(422, "单轮最多 2000 章，请提高每章字数或缩短本轮目标")
    checked_key()
    check_cost_prices(body.cost_limit)
    check_skipped_notes(db, novel_id, body.skip_notes)
    prepare_prior_threads(db, novel_id)
    payload = spec
    snapshot = selected_snapshot(db, body.prompt_template_id, book, "write", body.instructions)
    if snapshot:
        if len(snapshot["rendered"]) > 11000:
            raise HTTPException(422, "长篇创作需为跨卷记忆预留空间，请选用渲染后不超过 11000 字的写作模板")
        payload["prompt_snapshot"] = {k: snapshot[k] for k in ("id", "revision", "rendered")}
    job = Job(id=uid(), novel_id=novel_id, count=count, kind="serial", payload=payload,
              result={"start_number": last_number(db, novel_id) + 1, "words": 0, "calls_used": 0,
                      "phase": "等待全书规划", "plan_ready": False, "reason": "", "attempt": 0},
              idempotency_key=body.idempotency_key, request_fingerprint=fingerprint_value)
    db.add(job)
    db.flush()
    db.add(SerialRun(job_id=job.id, novel_id=novel_id, context_revision=book.context_revision,
                     pause_at=body.pause_after))
    return commit_wake(db, job)


def load_control(db, job_id, *, configuration=False):
    if configuration:
        provider.lock_configuration(db)
    novel_id = db.scalar(select(Job.novel_id).where(Job.id == job_id, Job.kind == "serial"))
    if not novel_id:
        raise HTTPException(404, "长篇任务不存在")
    book = db.scalar(select(Novel).where(Novel.id == novel_id).with_for_update())
    job = db.scalar(select(Job).where(Job.id == job_id).with_for_update())
    if not book or not job:
        raise HTTPException(404, "长篇任务不存在")
    return book, job, db.get(SerialRun, job_id)


def stop(job, status, reason):
    job.status, job.lease_until, job.owner_token = status, None, ""
    job.cancel_requested = False
    job.result = {**job.result, "reason": reason}


@router.post("/jobs/{job_id}/pause")
def pause(job_id: str, db=Depends(database)):
    _, job, _ = load_control(db, job_id)
    if job.status not in ("pending", "running", "paused"):
        raise HTTPException(409, "当前长篇任务没有在运行")
    if job.status != "paused":
        stop(job, "paused", "已暂停。已发出的请求可能计费，返回内容不会写入。")
        db.commit()
    return serial_public(job)


@router.post("/jobs/{job_id}/finish")
def finish(job_id: str, db=Depends(database)):
    _, job, _ = load_control(db, job_id)
    if job.status not in RESUMABLE:
        raise HTTPException(409, "请先暂停，再结束本轮")
    stop(job, "stopped", "已结束本轮，已保存的章节保留")
    db.commit()
    return serial_public(job)


def topology_matches(db, job):
    return last_number(db, job.novel_id) == job.result["start_number"] + job.current - 1


def stale_count(db, novel_id):
    return db.scalar(select(func.count()).select_from(SerialNote).where(
        SerialNote.novel_id == novel_id, SerialNote.stale.is_(True)))


def unavailable_notes(db, novel_id):
    """Only inspect edited sources. Original machine drafts already have valid quotations."""
    query = select(SerialNote.number, case((func.length(Chapter.content) > 24000, None),
                   else_=Chapter.content)).join(Chapter, Chapter.id == SerialNote.chapter_id).where(
        SerialNote.novel_id == novel_id, SerialNote.stale.is_(True),
        SerialNote.source_revision != Chapter.revision).order_by(SerialNote.number)
    return [number for number, body in db.execute(query.execution_options(yield_per=32))
            if body is None or len(body.strip()) < 4]


def check_skipped_notes(db, novel_id, requested):
    unavailable = unavailable_notes(db, novel_id)
    if requested != unavailable:
        raise HTTPException(409, "无法自动更新的笔记有变化。请整理原文，或刷新后确认跳过指定章节的机器笔记")
    return unavailable


def prepare_prior_threads(db, novel_id, exclude=None):
    """Replay only valid events for each affected round. Thread IDs are scoped to one round."""
    affected = select(SerialNote.job_id).where(SerialNote.novel_id == novel_id, SerialNote.stale.is_(True))
    if exclude:
        affected = affected.where(SerialNote.job_id != exclude)
    runs = {r.job_id: r for r in db.scalars(select(SerialRun).where(SerialRun.job_id.in_(affected)))}
    if not runs:
        return
    threads = {k: new_threads(run.plan) for k, run in runs.items()}
    rows = db.execute(select(SerialNote.job_id, SerialNote.number, SerialNote.events).where(
        SerialNote.novel_id == novel_id, SerialNote.job_id.in_(list(runs)), SerialNote.stale.is_(False)
    ).order_by(SerialNote.number))
    for job_id, number, events in rows:
        if events:
            threads[job_id] = advance_threads(threads[job_id], events, number)
    for key, run in runs.items():
        run.threads = threads[key]


def refresh_progress(db, job, run, book):
    """Keep valid history, invalidate only dependent draft work and re-read edits."""
    prepare_prior_threads(db, book.id, job.id)
    run.context_revision = book.context_revision
    run.staging = {}
    first = job.result["start_number"]
    next_number = first + job.current
    if run.plan:
        linked = job.result.get("_created_outline")
        if linked is None:
            linked = linked_outline(run.plan, book.outline)
        try:
            if linked:
                run.plan = edited_plan(run.plan, book.outline, first, job.count, job.current)
            else:
                previous = job.result.get("_outline_parts")
                if previous is None:
                    # No outline fingerprint was stored in earlier schema-3 runs.
                    run.plan = initial_author_plan(run.plan, book.outline)
                else:
                    run.plan = edited_author_plan(run.plan, book.outline, previous)
            job.result = {**job.result, "_created_outline": linked,
                          "_outline_parts": {} if linked else outline_parts(book.outline)}
        except ValueError as exc:
            raise HTTPException(409, f"无法同步本轮大纲。{exc}，或结束本轮重新规划") from None
    db.execute(update(SerialArc).where(SerialArc.job_id == job.id,
        SerialArc.end >= next_number).values(stale=True))
    rows = db.execute(select(SerialNote.number, SerialNote.words, SerialNote.stale,
                             SerialNote.events, SerialNote.source_revision, Chapter.revision)
                      .join(Chapter, Chapter.id == SerialNote.chapter_id)
                      .where(SerialNote.job_id == job.id).order_by(SerialNote.number)).all()
    if len(rows) != job.current:
        raise HTTPException(409, "历史记录与进度不一致，请核对章节并结束本轮")
    words = 0
    threads = new_threads(run.plan)
    for row in rows:
        if row.stale or row.source_revision != row.revision:
            content = db.scalar(select(Chapter.content).where(Chapter.novel_id == job.novel_id,
                                                               Chapter.number == row.number))
            # Start/resume already verified explicit exclusions under the book lock.
            # Even excluded chapters are author text and count towards the target.
            words += count_body_words(content)
        else:
            words += row.words
            threads = advance_threads(threads, row.events, row.number)
    remaining = job.count - job.current
    capacity = 5400 * (remaining - 1) + 6000 if remaining > 0 else 0
    if job.payload["total_words"] - words > capacity:
        raise HTTPException(409, "改稿后剩余章节无法保证目标总字数，请结束本轮后重新规划剩余篇幅")
    run.threads = threads
    job.result = {**job.result, "words": words, "last_length": None, "phase": "刷新创作资料",
                  "saved_sections": 0, "review_ready": False}


@router.post("/jobs/{job_id}/resume")
def resume(job_id: str, body: ResumeInput, db=Depends(database)):
    book, job, run = load_control(db, job_id, configuration=True)
    if body.expected_updated_at != job.updated_at.isoformat():
        raise HTTPException(409, "任务进度已更新，请刷新后确认继续")
    if job.status not in RESUMABLE or latest(db, job.novel_id).id != job.id:
        raise HTTPException(409, "任务状态已变化，无法重复启动")
    assert_idle(db, book.id)
    checked_key()
    if body.max_calls < job.payload["max_calls"] or body.max_calls <= job.result["calls_used"]:
        raise HTTPException(409, "调用预算为本轮累计上限，不可调低或小于等于已使用次数")
    cost_limit = body.cost_limit if body.cost_limit is not None else job.payload.get("cost_limit")
    check_cost_prices(cost_limit)
    if cost_limit is not None:
        spend = job_spend(db, job)
        if spend["estimated"] >= cost_limit:
            raise HTTPException(409, "已达到估算金额暂停线，请核对账单后调高金额")
        if spend["needs_confirmation"] and not body.accept_unpriced:
            raise HTTPException(409, "有无法估价的调用，请先核对账单并确认后继续")
        job.payload = {**job.payload, "cost_limit": cost_limit}
        job.result = {**job.result, "_cost_checked_through": job.result["calls_used"]}
    if not topology_matches(db, job):
        raise HTTPException(409, "本轮之外新增了章节，请结束本轮，按当前正文重新规划续篇")
    changed = book.context_revision != run.context_revision
    requested = body.skip_notes if changed else body.skip_notes or job.payload.get("skip_notes", [])
    skipped = check_skipped_notes(db, book.id, requested)
    job.payload = {**job.payload, "skip_notes": skipped}
    if changed:
        if not body.refresh_context:
            raise HTTPException(409, "暂停期间正文或设定有变更，请确认刷新资料后继续")
        refresh_progress(db, job, run, book)
    run.pause_at = job.current + 1 if body.pause_after else 0
    job.status, job.error, job.cancel_requested = "pending", "", False
    job.lease_until, job.owner_token, job.updated_at = None, "", now()
    job.payload = {**job.payload, "max_calls": body.max_calls, "pause_after": body.pause_after}
    job.result = {**job.result, "reason": "", "attempt": 0}
    return commit_wake(db, job)


@router.get("/novels/{novel_id}/serial")
def progress(novel_id: str, before: int | None = Query(None, ge=1), db=Depends(database)):
    book = get_or_404(db, Novel, novel_id)
    job = latest(db, novel_id)
    stale_notes = stale_count(db, novel_id)
    unavailable = unavailable_notes(db, novel_id) if stale_notes else []
    if not job:
        return {"job": None, "plan": None, "arc": None, "arcs": [], "notes": [], "threads": [], "changed": False,
                "stale_notes": stale_notes, "unavailable_notes": unavailable, "skips_confirmed": False}
    run = db.get(SerialRun, job.id)
    stmt = select(SerialNote).where(SerialNote.job_id == job.id)
    if before:
        stmt = stmt.where(SerialNote.number < before)
    notes = db.scalars(stmt.order_by(SerialNote.number.desc()).limit(20)).all()
    arcs = db.scalars(select(SerialArc.plan).where(SerialArc.job_id == job.id, SerialArc.stale.is_(False))
                      .order_by(SerialArc.start.desc()).limit(12)).all()
    changed = book.context_revision != run.context_revision or not topology_matches(db, job)
    return {"job": serial_public(job), "plan": run.plan or None, "arc": arcs[0] if arcs else None,
            "arcs": arcs, "changed": changed, "stale_notes": stale_notes, "spend": job_spend(db, job),
            "unavailable_notes": unavailable, "skips_confirmed": not changed and job.status in RESUMABLE
            and job.payload.get("skip_notes", []) == unavailable,
            "threads": new_threads(run.plan) if changed else run.threads,
            "notes": [{k: v for k, v in serialize(note).items() if k != "digest"} for note in notes]}

@router.get("/novels/{novel_id}/serial/arcs")
def prior_arcs(novel_id: str, job_id: str = Query(min_length=1, max_length=36),
               before: int = Query(ge=1), db=Depends(database)):
    job = latest(db, novel_id)
    if not job or job.id != job_id:
        raise HTTPException(409, "当前轮次已变更，请重新读取连载资料")
    rows = db.scalars(select(SerialArc.plan).where(SerialArc.job_id == job.id, SerialArc.stale.is_(False),
                      SerialArc.start < before).order_by(SerialArc.start.desc()).limit(12)).all()
    return {"arcs": rows, "job_id": job.id}
