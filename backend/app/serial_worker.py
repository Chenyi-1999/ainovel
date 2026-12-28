"""Run one fair unit of long-form work, with no database locks held over HTTP."""
import hashlib
from contextlib import contextmanager
from datetime import timedelta

from sqlalchemy import delete, select

from . import gateway
from .db import Chapter, Job, Novel, SerialArc, SerialNote, SerialRun, SerialState, Session, now, uid
from .length import count_body_words, require_word_range
from .serial_api import job_spend, stop, topology_matches
from .serial_context import make_context
from .serial_plan import (ARC_GUIDE, NOTE_GUIDE, PLAN_GUIDE, allowed_events, chapter_minimum, chapter_target, check_repetition,
                          checked_arc, checked_note, checked_plan, initial_author_plan, new_threads, outline_parts, packed, volume_ranges)
from .worker import JSON_SYSTEM, Cancelled, Superseded, lock_job, write_chapter


@contextmanager
def owned(job, *, book_lock=False):
    """Consistent Novel → Job lock ordering, short fenced commits."""
    with Session() as db:
        if book_lock:
            db.scalar(select(Novel.id).where(Novel.id == job.novel_id).with_for_update())
        live = lock_job(db, job.id, job.owner_token)
        if live.cancel_requested:
            raise Cancelled()
        run = db.get(SerialRun, job.id)
        yield db, live, run
        db.commit()


def reserve(job, phase):
    """Persist a conservative upper bound before a request, even on timeout/crash."""
    with owned(job) as (db, live, _run):
        used = live.result["calls_used"]
        limit = live.payload.get("cost_limit")
        spend = job_spend(db, live) if limit is not None else None
        if spend and spend["needs_confirmation"]:
            stop(live, "paused", "部分调用缺少完整计费信息，请核对供应商账单后继续")
            blocked = True
        elif spend and spend["estimated"] >= limit:
            stop(live, "paused", "本轮已达到估算金额暂停线，请核对供应商账单后调整金额")
            blocked = True
        elif used >= live.payload["max_calls"]:
            stop(live, "paused", "已达到本轮调用上限，请核对用量并增加累计上限后继续")
            blocked = True
        else:
            usage_id = uid()
            checked = {"_cost_checked_through": used} if spend is not None else {}
            live.result = {**live.result, **checked, "_usage_id": usage_id,
                           "phase": phase, "calls_used": used + 1, "reason": ""}
            live.lease_until = now() + timedelta(minutes=10)
            blocked = False
    if blocked:
        raise Superseded()
    gateway.bind_usage(job.id, usage_id)


def yield_queue(live, phase):
    """One chapter cannot monopolize the queue; accounting survives reclaims."""
    live.status, live.lease_until, live.owner_token = "pending", None, ""
    live.updated_at = now()
    live.result = {**live.result, "phase": phase, "reason": "", "attempt": 0}
    if live.result["calls_used"] >= live.payload["max_calls"]:
        stop(live, "paused", "已达到本轮调用上限，请核对用量并增加累计上限后继续")


def repairable_prefix(staged):
    """Preserve a usable opening for one targeted length repair after the audit."""
    sections = staged.get("scenes", [])
    budgets = staged.get("budgets", [])
    if len(sections) < 2 or len(sections) != len(budgets):
        return {}
    deficit = staged["target"] - sum(count_body_words(s) for s in sections[:-1])
    # Rewriting one short closing scene cannot fix an oversized opening or
    # substitute for several missing scenes. Re-plan the chapter in that case.
    if not 200 <= deficit <= 1600:
        return {}
    return {**staged, "scenes": sections[:-1], "budgets": budgets[:-1], "repair_last": True}


def handle_failure(db, live, exc):
    # Retry only a bounded set of failures. Never return raw provider/ORM diagnostics.
    attempt = live.result.get("attempt", 0)
    message = str(exc) if type(exc) is ValueError else ""
    known = ("模型", "接口", "服务器无法", "本章", "分节", "人物", "写作", "章节", "记忆", "连续性",
             "副本", "分卷", "全书", "检测", "伏笔", "资料", "有效", "长篇", "正文", "尚未")
    if not message.startswith(known) or "\n" in message:
        message = "长篇处理未完成，已保留进度。请核对模型配置或稍后继续。"
    message = message[:300]
    transient = message.startswith(("模型接口限流", "模型接口响应超时", "服务器无法连接模型网关", "模型接口返回异常"))
    repairable = message.startswith(("模型返回的", "模型必须", "模型没有返回", "分卷数量", "副本细纲", "伏笔",
                                     "章节正文字数", "连续性笔记", "本章包含重复", "本章与近期", "检测到较长",
                                     "模型返回重复", "模型返回不完整", "审稿修订", "本章分节过长", "本章含不可保存字符"))
    if message.startswith(("章节正文字数", "本章包含重复", "本章与近期", "检测到较长", "本章分节过长", "本章含不可保存字符")):
        run = db.get(SerialRun, live.id)
        keep = (repairable_prefix(run.staging)
                if attempt == 0 and message.startswith("章节正文字数") else {})
        run.staging = keep
        if keep:
            message += " 已保留前面分节，仅重写末节并重新审读。"
        live.result = {**live.result, "saved_sections": len(keep.get("scenes", [])), "review_ready": False}
    if (transient or repairable) and attempt < 2 and live.result["calls_used"] < live.payload["max_calls"]:
        delay = (20 if transient else 2) * (attempt + 1)
        live.status, live.owner_token = "pending", ""
        live.lease_until = now() + timedelta(seconds=delay)
        live.result = {**live.result, "attempt": attempt + 1,
                       "reason": f"{message} {delay} 秒后自动重试（{attempt + 1}/2，计入上限）"}
        return
    if live.result["calls_used"] >= live.payload["max_calls"]:
        stop(live, "paused", f"{message} 已达到调用上限，请增加累计上限后继续。")
    else:
        stop(live, "failed", "已保留进度，排查后可继续")
        live.error = message


def completion(job, phase, purpose, guide, data, tokens):
    correction = ""
    if job.result.get("attempt"):
        correction = "上次未通过校验。再次核实字段、范围、编号和引文，只交付要求的对象。"
    prompt = guide + correction + "\n" + packed(data)
    if len(prompt) + len(JSON_SYSTEM) > 48000:
        raise ValueError("本章资料超过单次处理上限，请缩短后重试")
    reserve(job, phase)
    return gateway.parse_json(gateway.complete(job.novel_id, job.id, purpose, prompt, JSON_SYSTEM,
                                                max_tokens=tokens))


def plan_book(job, ctx):
    start = job.result["start_number"]
    data = {"stage": "book_plan", "context": ctx, "target_words": job.payload["total_words"],
            "chapter_count": job.count, "volume_ranges": volume_ranges(start, job.count)}
    value = completion(job, "生成大纲、世界观与写作风格", "outline", PLAN_GUIDE, data, 15000)
    plan = checked_plan(value, start, job.count)
    with owned(job, book_lock=True) as (db, live, run):
        book = db.get(Novel, job.novel_id)
        if book.context_revision != run.context_revision or not topology_matches(db, live):
            raise ValueError("资料已更改，请刷新创作资料")
        if book.title in ("", "未命名小说"):
            book.title = plan["title"]
        else:
            plan["title"] = book.title
        created_outline = not book.outline
        if not created_outline:
            plan = initial_author_plan(plan, book.outline)
        run.plan, run.threads = plan, new_threads(plan)
        if created_outline:
            book.outline = plan
            book.planned_chapters = max(book.planned_chapters if start > 1 else 0, start + live.count - 1)
        book.context_revision += 1
        run.context_revision = book.context_revision
        live.result = {**live.result, "plan_ready": True, "_created_outline": created_outline,
                       "_outline_parts": outline_parts(book.outline) if not created_outline else {},
                       "phase": "全书规划已生成", "attempt": 0}
        if run.pause_at == -1:
            stop(live, "paused", "规划已完成。核对风格、分卷和伏笔后可继续写作。")
        else:
            yield_queue(live, "等待规划第一个副本")


def plan_arc(job, ctx, number, end, volume):
    data = {"stage": "arc_plan", "context": ctx, "chapter_numbers": list(range(number, end + 1))}
    value = completion(job, f"规划第 {number}–{end} 章副本与小情节", "outline", ARC_GUIDE, data, 10000)
    arc = checked_arc(value, number, end, volume)
    with owned(job) as (db, live, _run):
        db.add(SerialArc(job_id=job.id, novel_id=job.novel_id, start=number, end=end, plan=arc))
        yield_queue(live, f"等待写作第 {number} 章")


def digest(content):
    return hashlib.sha256("".join(content.split()).encode()).hexdigest()


def stage(job, data):
    encoded = packed(data)
    try:
        encoded.encode("utf8")
        if "\\u0000" in encoded:
            raise ValueError()
    except ValueError:
        raise ValueError("本章含不可保存字符，已停止写作") from None
    if (len(encoded) > 14000 or len(data.get("title", "")) > 240 or
            any(len(scene) > max(2400, budget * 3) for scene, budget in
                zip(data.get("scenes", []), data.get("budgets", [])))):
        raise ValueError("本章分节过长，已停止写作")
    with owned(job) as (_, live, run):
        run.staging = data
        live.result = {**live.result, "saved_sections": len(data.get("scenes", [])),
                       "review_ready": "draft" in data}


def extract(job, number, draft, threads, close_arc, history):
    hints = []
    for row in threads:
        allowed = allowed_events(row, number)
        if allowed:
            hint = {key: row[key] for key in ("id", "status", "title", "clue", "plant", "due")}
            if "resolved" in allowed:
                hint["payoff"] = row["payoff"]
            hints.append({**hint, "allowed_events": allowed})
    data = {"stage": "continuity", "number": number, "title": draft["title"], "content": draft["content"],
            "active_threads": hints, "close_arc": close_arc, "prior_summaries": history if close_arc else []}
    value = completion(job, f"第 {number} 章 · 核对记忆与伏笔", "confirm", NOTE_GUIDE, data, 6500)
    note, next_threads = checked_note(value, draft["content"], threads, number)
    note["milestone"] = (note["milestone"] or note["summary"]) if close_arc else ""
    return note, next_threads


def record_states(db, row):
    db.flush()
    db.execute(delete(SerialState).where(SerialState.note_id == row.id))
    for state in row.states:
        db.add(SerialState(note_id=row.id, novel_id=row.novel_id, number=row.number, **state))


def write_one(job, inputs):
    number, ctx, staged, threads, close_arc, history, recent = inputs
    sizing = (job.payload["total_words"], job.result["words"], job.count - job.current)
    target = chapter_target(*sizing)
    floor = chapter_minimum(*sizing)
    # A paused pre-upgrade chapter may already have scenes against the old
    # slightly larger target. Honour its exact budgets without rewriting it.
    old_target = max(target, (floor * 10 + 8) // 9)
    if staged and staged.get("target") == old_target and old_target <= 6000:
        target = old_target
    final = job.current + 1 == job.count
    draft = staged.get("draft")
    if not draft:
        title, content, report, length = write_chapter(
            job, ctx, number, target=target, staged=staged, minimum_words=floor,
            reserve=lambda phase: reserve(job, phase), on_scene=lambda state: stage(job, state), finale=final)
        require_word_range(content, target, minimum_words=floor)
        try:
            content.encode("utf8")
        except ValueError:
            raise ValueError("本章含不可保存字符，已停止写作") from None
        check_repetition(content, recent)
        with Session() as db:
            if db.scalar(select(SerialNote.id).where(SerialNote.novel_id == job.novel_id,
                         SerialNote.digest == digest(content), SerialNote.stale.is_(False)).limit(1)):
                raise ValueError("检测到较长文字重复，未提交该章")
        draft = {"title": title, "content": content, "report": report[:1200], "length": length}
        stage(job, {"number": number, "target": target, "draft": draft})
    elif staged["number"] != number or staged["target"] != target:
        raise ValueError("本章缓存与进度不符，请刷新创作资料")
    note, next_threads = extract(job, number, draft, threads, close_arc, history)
    with owned(job, book_lock=True) as (db, live, run):
        book = db.get(Novel, job.novel_id)
        if (book.context_revision != run.context_revision or not topology_matches(db, live)
                or live.current != job.current or number != live.result["start_number"] + live.current):
            raise ValueError("资料或章节已变更，不能保存旧结果")
        words = require_word_range(draft["content"], target, minimum_words=floor)
        total = live.result["words"] + words
        if final and total < job.payload["total_words"]:
            raise ValueError("全书实际字数不足，未标记完成")
        chapter = Chapter(novel_id=job.novel_id, number=number, title=draft["title"], content=draft["content"])
        db.add(chapter)
        db.flush()
        row = SerialNote(job_id=job.id, novel_id=job.novel_id, chapter_id=chapter.id, number=number,
                         source_revision=chapter.revision, words=words, digest=digest(chapter.content), **note)
        db.add(row)
        record_states(db, row)
        run.threads, run.staging = next_threads, {}
        book.updated_at = now()
        live.current += 1
        pending = sum(t["status"] != "resolved" and t["due"] <= number for t in next_threads)
        live.result = {**live.result, "words": total, "phase": f"第 {number} 章已保存", "attempt": 0,
                       "report": draft["report"], "review_ready": False, "saved_sections": 0,
                       "overdue_threads": pending,
                       "last_length": {**draft["length"], "final_words": words, "chapter_id": chapter.id}}
        if final:
            reason = f"还有 {pending} 条伏笔缺少回收证据，请复核。" if pending else "本轮已达目标，请审阅草稿。"
            stop(live, "succeeded", reason)
        elif live.current == run.pause_at:
            stop(live, "paused", "试写已完成。核对正文后可继续，或调整设定再续写。")
        else:
            yield_queue(live, f"准备第 {number + 1} 章")


def refresh_note(job, old, threads, history):
    source_job_id, number, chapter_id, revision, title, content, close_arc = old
    if not content.strip() or len(content) > 24000:
        raise ValueError(f"正文第 {number} 章为空或超过 24000 字，请整理后刷新笔记")
    note, next_threads = extract(job, number, {"title": title, "content": content}, threads, close_arc, history)
    with owned(job, book_lock=True) as (db, live, run):
        chapter = db.get(Chapter, chapter_id)
        if chapter.revision != revision or run.context_revision != db.get(Novel, job.novel_id).context_revision:
            raise ValueError("正文又有变更，不能更新旧笔记")
        row = db.scalar(select(SerialNote).where(SerialNote.job_id == source_job_id,
                       SerialNote.novel_id == job.novel_id, SerialNote.chapter_id == chapter_id))
        if not row or not row.stale:
            raise ValueError("连续性笔记已更改，请刷新后重试")
        for key, value in note.items():
            setattr(row, key, value)
        row.stale, row.source_revision = False, revision
        row.words, row.digest = count_body_words(content), digest(content)
        record_states(db, row)
        source_run = run if source_job_id == job.id else db.get(SerialRun, source_job_id)
        source_run.threads = next_threads
        yield_queue(live, f"已按现有正文更新第 {number} 章笔记")


def previous_summaries(db, job_id, number):
    rows = db.execute(select(SerialNote.number, SerialNote.summary).where(
        SerialNote.job_id == job_id, SerialNote.stale.is_(False), SerialNote.number < number)
        .order_by(SerialNote.number.desc()).limit(7)).all()
    return [{"number": n, "summary": summary} for n, summary in reversed(rows)]


def run_step(job: Job):
    """Yield between phases, after each refreshed note and after each saved chapter."""
    number = job.result["start_number"] + job.current
    with Session() as db:
        book, run = db.get(Novel, job.novel_id), db.get(SerialRun, job.id)
        if not book or not run:
            raise Superseded()
        if book.context_revision != run.context_revision or not topology_matches(db, job):
            raise ValueError("资料已更改，请核对原稿并刷新创作资料")
        # Rebuild earlier rounds before planning. The active job pays for
        # each call, while quote sources and thread IDs stay in their original round.
        stale = db.scalar(select(SerialNote).where(SerialNote.novel_id == job.novel_id,
                          SerialNote.stale.is_(True), SerialNote.number < number,
                          SerialNote.number.not_in(job.payload.get("skip_notes", [])))
                          .order_by(SerialNote.number).limit(1))
        if stale:
            source = db.get(Chapter, stale.chapter_id)
            source_run = run if stale.job_id == job.id else db.get(SerialRun, stale.job_id)
            old = (stale.job_id, source.number, source.id, source.revision, source.title,
                   source.content, bool(stale.milestone))
            fn, args = refresh_note, (old, source_run.threads, previous_summaries(db, stale.job_id, source.number))
        elif not run.plan:
            fn, args = plan_book, (make_context(db, book, job, run, number),)
        else:
            arc = db.scalar(select(SerialArc).where(SerialArc.job_id == job.id,
                            SerialArc.stale.is_(False), SerialArc.start <= number,
                            SerialArc.end >= number).order_by(SerialArc.start.desc()).limit(1))
            if not arc:
                volume = next(item for item in run.plan["volumes"] if item["start"] <= number <= item["end"])
                end = min(number + 7, volume["end"])
                ctx = make_context(db, book, job, run, number, end=end)
                fn, args = plan_arc, (ctx, number, end, volume["number"])
            else:
                ctx = make_context(db, book, job, run, number, arc=arc.plan)
                recent = db.scalars(select(Chapter.content).where(Chapter.novel_id == job.novel_id,
                                    Chapter.number < number).order_by(Chapter.number.desc()).limit(3)).all()
                history = previous_summaries(db, job.id, number) if number == arc.end else []
                fn, args = write_one, ((number, ctx, run.staging, run.threads, number == arc.end, history, recent),)
    fn(job, *args)
