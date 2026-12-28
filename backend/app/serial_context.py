"""A bounded author packet. Never feed a model an accumulated manuscript."""
import re

from sqlalchemy import case, func, literal, select

from .db import Chapter, Foreshadow, SerialNote, SerialState
from .serial_plan import STYLES, bounded, packed, relevant_threads
from .services import retrieve_memory
from .story import foreshadow_data

RULES = ("作者给出的设定和已审核的正式记忆优先。计划、拟定结局与作者伏笔尚未发生；"
         "机器笔记是可核对的衔接提示，不是已定稿的设定，不代表人物知情。"
         "若笔记和原文冲突，以原文为准。不得让角色直接知道作者的规划。")


def manual_hints(db, novel_id, number):
    rows = db.scalars(select(Foreshadow).where(Foreshadow.novel_id == novel_id)
                      .order_by(func.abs(Foreshadow.target_chapter - number).asc().nulls_last()).limit(12))
    hints = []
    for row in rows:
        hint = foreshadow_data(db, row)
        if hint["needs_review"] or hint["status"] in ("abandoned", "resolved"):
            continue
        item = {"title": row.title, "target": row.target_chapter, "status": hint["status"]}
        if len(row.description) <= 750:
            item["description"] = row.description
        hints.append(item)
    return hints[:6]


def recall(db, novel_id, number, focus):
    valid = (SerialNote.novel_id == novel_id, SerialNote.number < number,
             SerialNote.stale.is_(False), SerialNote.chapter_id == Chapter.id,
             SerialNote.source_revision == Chapter.revision)
    base = select(SerialNote).join(Chapter, SerialNote.chapter_id == Chapter.id).where(*valid)
    recent = db.scalars(base.order_by(SerialNote.number.desc()).limit(3)).all()
    milestones = db.execute(select(SerialNote.number, SerialNote.milestone).join(
        Chapter, SerialNote.chapter_id == Chapter.id).where(*valid, SerialNote.milestone != "")
        .order_by(SerialNote.number.desc()).limit(4)).all()
    # Rank across the whole history before limiting. Only fetch matching notes;
    # the manuscript's contents never enter the ranking query.
    terms = []
    for part in re.findall(r"[\u3400-\u9fff]{2,}|[A-Za-z0-9]{2,}", focus):
        if part.isascii():
            terms.append(part[:50])
        else:
            terms.extend(part[i:i + 2] for i in range(len(part) - 1))
    terms = list(dict.fromkeys(terms))[:18]
    rank = literal(0)
    for term in terms:
        rank = rank + case((SerialNote.summary.contains(term, autoescape=True), 1), else_=0)
    related = []
    if terms and number > 4:
        related = db.scalars(base.where(SerialNote.number < number - 3, rank > 0)
                             .order_by(rank.desc(), SerialNote.number.desc()).limit(4)).all()
    def compact(row):
        return {"number": row.number, "summary": row.summary, "evidence": row.quote,
                "states": [{k: x[k] for k in ("name", "state")} for x in row.states[:5]]}
    return {"recent_notes": [compact(row) for row in recent],
            "milestones": [{"through": n, "result": result} for n, result in milestones],
            "recalled_notes": [compact(row) for row in related]}


def latest_states(db, novel_id, before, names):
    if not names:
        return []
    # One most recent *valid* source per active character, even hundreds of
    # chapters later when its state was never mentioned in a summary.
    rank = func.row_number().over(partition_by=SerialState.name, order_by=SerialState.number.desc())
    rows = select(SerialState.name, SerialState.number, SerialState.state,
                  SerialState.quote, rank.label("rank")).join(
        SerialNote, SerialNote.id == SerialState.note_id).join(
        Chapter, Chapter.id == SerialNote.chapter_id).where(
        SerialState.novel_id == novel_id, SerialState.number < before,
        SerialNote.stale.is_(False), SerialNote.source_revision == Chapter.revision,
        SerialState.name.in_(names[:8])).subquery()
    found = {row.name: {"name": row.name, "number": row.number, "state": row.state, "quote": row.quote}
             for row in db.execute(select(rows).where(rows.c.rank == 1))}
    return [found[name] for name in names[:8] if name in found]


def author_outline(book, plan):
    if not book.outline or book.outline == plan:
        return {}
    # Preserve editable top-level facts in preference to the machine snapshot.
    keys = ("synopsis", "world", "main_conflict", "style", "ending", "characters", "volumes")
    result = {}
    for name in [*keys, *[k for k in book.outline if k not in keys]]:
        if name not in book.outline:
            continue
        # The planner can read the author's entire outline. Later requests
        # only see this volume, the current beat and due thread solutions.
        if plan and (name in {"title", "threads", "volumes", "chapter_outline", "ending"}
                     or plan.get(name) == book.outline[name]):
            continue
        proposed = {**result, name: book.outline[name]}
        if len(packed(proposed)) <= 5400:
            result = proposed
    return result


def make_context(db, book, job, run, number, *, arc=None, end=None):
    end = end or number
    last = job.result["start_number"] + job.count - 1
    plan = run.plan
    recent = db.execute(select(Chapter.number, Chapter.title, Chapter.status, Chapter.memory_dirty,
                               func.substr(Chapter.content, func.greatest(1, func.length(Chapter.content) - 749)
                                           if db.get_bind().dialect.name == "postgresql" else -750, 750))
                        .where(Chapter.novel_id == book.id, Chapter.number < number)
                        .order_by(Chapter.number.desc()).limit(3)).all()
    packet = {
        "rules": RULES, "title": book.title, "genre": book.genre, "premise": book.premise[:3500],
        "author_style": book.style[:1500], "instructions": job.payload["instructions"],
        "style_guide": STYLES[job.payload["style_preset"]], "author_outline": author_outline(book, plan),
        "recent_chapters": [{"number": n, "title": t, "status": status, "memory_dirty": dirty,
                             "ending": ending} for n, t, status, dirty, ending in recent],
        "author_threads": manual_hints(db, book.id, number), "chapter_number": number, "final_chapter": last,
    }
    focus = ""
    if plan:
        volume = next(item for item in plan["volumes"] if item["start"] <= number <= item["end"])
        packet.update(synopsis=plan["synopsis"], world=plan["world"], main_conflict=plan["main_conflict"],
                      style=plan["style"], volume=volume, finale=end == last,
                      thread_instructions=relevant_threads(run.threads, number, end, finale=end == last))
        for key in ("synopsis", "world", "main_conflict"):
            value = packet["author_outline"].get(key)
            if isinstance(value, str) and value.strip():
                packet[key] = packet["author_outline"].pop(key)
        if end == volume["end"] and end < last and not arc:
            packet["next_volume"] = plan["volumes"][volume["number"]]
        if volume["end"] == last:
            packet["planned_ending"] = plan["ending"]
        if arc:
            beat = next(item for item in arc["chapters"] if item["number"] == number)
            packet["current_beat"] = beat
            packet["arc"] = {k: v for k, v in arc.items() if k != "chapters"}
            focus = beat["beat"] + " " + beat["title"] + " "
        focus += volume["summary"]
        cast = sorted(plan["characters"], key=lambda c: c["name"] not in focus)
        packet["cast"] = cast
        packet["latest_states"] = latest_states(db, book.id, number, [c["name"] for c in cast])
        focus = " ".join(c["name"] for c in cast if c["name"] in focus) + " " + focus
    focus += " " + job.payload["instructions"] + " " + book.premise
    packet.update(recall(db, book.id, number, focus))
    packet["canonical_memory"] = retrieve_memory(db, book.id, focus, 8, number)
    # Leave space for structural instructions, template, audit and current chapter.
    return bounded(packet, min(23000, 33500 - len(job.payload.get("prompt_snapshot", {}).get("rendered", ""))))
