"""Deterministic OpenAI-compatible test fixture. Only run on an isolated test network."""
import json
from http.server import BaseHTTPRequestHandler, HTTPServer

PROBE = "只回复 OK。"


def sample_text(n, section, budget):
    # Distinct synthetic text, never a quality sample or fallback for real calls.
    prefix = f"第{n}次潮水漫过石阶，沈遥翻开第{section}册航海日志。"
    if section == 1 and n == 1:
        prefix += "铜钥匙上刻着一道潮痕。秋澜为救水手失去了右手。"
    pieces = [prefix]
    verbs = ("辨认", "描摹", "记录", "圈出", "标明", "查对", "量过", "更正")
    things = ("礁石", "渡口", "旧灯塔", "浮标", "河口", "暗流", "木桩", "海湾")
    for i in range(budget // 18 + 3):
        pieces.append(f"航次{n}的第{section}册第{i+1}页上，她{verbs[(n+i)%8]}了{things[(section+i)%8]}，把读数{n*10000+section*1000+i}递给水手。")
    return "".join(pieces)[:budget-1] + "。"


def object_for(data):
    if data.get("stage") == "book_plan":
        ranges = data["volume_ranges"]
        first, last = ranges[0]["start"], ranges[-1]["end"]
        return {"title": "雾港潮汐簿", "synopsis": "潮汐记录员追查被抹去的归航日。", "world": "海港的钟只由潮水驱动，改动潮表会失去一段记忆。",
                "main_conflict": "救回失踪船队与保全岛民记忆不可兼得。", "ending": "沈遥公开航图，用自己的记忆换回最后一艘船。",
                "style": {"voice": "贴近沈遥的第三人称限知视角。", "pacing": "调查时短句，潮退后容许停顿。",
                          "dialogue": "领航员用方位代替时间。", "avoid": "不用全知旁白提前揭谜。"},
                "characters": [{"name": "沈遥", "role": "潮汐记录员", "motivation": "找回船队", "arc": "从服从到承担选择"},
                               {"name": "秋澜", "role": "领航员", "motivation": "带船入港", "arc": "重新学会信任"}],
                "volumes": [{"title": f"一座海港的第{x['number']}次潮生", "summary": f"调查第{x['number']}片航区，选择救援次序。"} for x in ranges],
                "threads": [{"title": "潮痕铜钥匙", "clue": "铜钥匙上不合时令的潮痕", "payoff": "铜钥匙打开被人封死的归航闸。", "plant": first, "due": last}]}
    if data.get("stage") == "arc_plan":
        nums = data["chapter_numbers"]
        return {"title": f"航道 {nums[0]} 的潮汐", "location": "灯塔下的旧渔村", "goal": "争取一张图纸",
                "obstacle": "村民拒绝外人靠近", "turn": "修复灯塔后发现反向刻度", "outcome": "废弃第一张海图，转查内港",
                "chapters": [{"number": n, "title": f"海图的第{n}处缺口", "beat": f"沈遥选择核实第{n}页记录，留下新证据。",
                              "ending": "留下一个可核实的细节" if n != data["context"]["final_chapter"] else "终局，交代众人的选择和代价"} for n in nums]}
    if data.get("stage") == "continuity":
        n, body = data["number"], data["content"]
        quote = body[:min(len(body), 19)]
        events = []
        for t in data["active_threads"]:
            if n == t["due"] and "resolved" in t["allowed_events"]:
                events.append({"id": t["id"], "status": "resolved", "quote": body[-15:]})
            elif n == t["plant"]:
                clue = "铜钥匙上刻着一道潮痕。"
                events.append({"id": t["id"], "status": "planted", "quote": clue if clue in body else quote})
            elif n == t["plant"] + 2 and "advanced" in t["allowed_events"]:
                events.append({"id": t["id"], "status": "advanced", "quote": quote})
        states = [{"name": "沈遥", "state": f"已完成第{n}次测量", "quote": quote}]
        if n == 1 and "秋澜为救水手失去了右手。" in body:
            states.append({"name": "秋澜", "state": "失去了右手", "quote": "秋澜为救水手失去了右手。"})
        return {"summary": f"沈遥核查了第{n}次潮汐的异常值。", "quote": quote, "states": states,
                "events": events, "milestone": f"完成至第{n}次潮汐的核查。" if data["close_arc"] else ""}
    if "section_id" in data:
        n, section = data["context"]["chapter_number"], data["section_id"]
        content = sample_text(n, section, data["section_target_words"])
        if data["context"].get("finale") and section == data["section_count"]:
            ending = "铜钥匙打开归航闸。失踪的船队回来了。"
            content = content[:-len(ending)] + ending
        return {"title": f"潮线之下·{n}", "scenes": [{"id": section, "content": content}]}
    if "draft_words" in data:
        return {"report": "测试接口已核对章节结构。", "replacements": []}
    raise ValueError("unsupported test request")


def answer(prompt, system):
    if prompt == PROBE:
        return "OK"
    assert len(prompt) + len(system) <= 48000
    data = json.loads(prompt.rsplit("\n", 1)[-1])
    ctx = data.get("context", {})
    if "section_id" in data and ctx.get("title", "").startswith("模拟波动验收 ·"):
        n, section = ctx["chapter_number"], data["section_id"]
        last = section == data["section_count"]
        budget = data["section_target_words"]
        if n % 37 == 0 and last and "重新写末节" not in system and section > 1 and budget >= 500:
            data["section_target_words"] = 100
        elif n % 37 != 0:
            drift = 3 if ctx.get("finale") and last else (-6, -2, 3, 5, 2, -4, 0)[(n * 3 + section * 5) % 7]
            data["section_target_words"] = budget + budget * drift // 100
    return json.dumps(object_for(data), ensure_ascii=False)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send(self, value, status=200):
        raw = json.dumps(value, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        self.send({"data": [{"id": "serial-fixture"}]})

    def do_POST(self):
        if self.path != "/v1/chat/completions":
            return self.send({}, 404)
        try:
            data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            prompt, system = data["messages"][1]["content"], data["messages"][0]["content"]
            content = answer(prompt, system)
            stage = "probe"
            flags = {}
            if prompt != PROBE:
                spec = json.loads(prompt.rsplit("\n", 1)[-1])
                stage = spec.get("stage") or ("write" if "section_id" in spec else "audit")
                ctx = spec.get("context", {})
                if stage == "write":
                    flags.update(repair="重新写末节" in system, varied=ctx.get("title", "").startswith("模拟波动验收 ·"))
                if stage == "write" and ctx.get("finale"):
                    flags.update(finale="全书收官" in system,
                                 recalled=any(s["name"] == "秋澜" and s["number"] == 1
                                              for s in ctx["latest_states"]),
                                 due=any(t.get("id") == "F1" and t.get("payoff")
                                         for t in ctx["thread_instructions"]))
            print(json.dumps({"stage": stage, "size": len(prompt) + len(system), **flags}), flush=True)
            self.send({"choices": [{"finish_reason": "stop", "message": {"content": content}}],
                       "usage": {"prompt_tokens": len(prompt) + len(system), "completion_tokens": len(content)}})
        except Exception as error:
            print("Fixture error: " + type(error).__name__, flush=True)
            self.send({}, 422)


if __name__ == "__main__":
    import os
    if os.getenv("AINOVEL_ISOLATED_TEST") != "1":
        raise SystemExit("Only start in a separate verification stack with AINOVEL_ISOLATED_TEST=1.")
    HTTPServer(("0.0.0.0", 8090), Handler).serve_forever()
