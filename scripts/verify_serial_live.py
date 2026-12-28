"""Live acceptance against the isolated Compose fixture. Refuses real providers."""
import argparse
import hashlib
import json
import os
import time
from pathlib import Path

import requests


def chars(text):
    return sum(not c.isspace() for c in text)


def checked(client, method, url, **kwargs):
    response = client.request(method, url, timeout=45, allow_redirects=False, **kwargs)
    if response.status_code != 200:
        raise RuntimeError(f"unexpected status at {url.split('/api/')[-1]}: {response.status_code}")
    return response


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", default=18111, type=int)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--total", default=1_000_000, type=int)
    parser.add_argument("--target", default=2000, type=int)
    parser.add_argument("--varied", action="store_true", help="Vary section lengths and inject short scenes")
    parser.add_argument("--start-only", action="store_true")
    parser.add_argument("--restart-check", action="store_true")
    parser.add_argument("--check-only", action="store_true")
    args = parser.parse_args()
    if args.port not in (18111, 18112) or os.getenv("AINOVEL_ISOLATED_TEST") != "1":
        raise SystemExit("Refusing to run outside the loopback verification stack")
    if not __debug__:
        raise SystemExit("Run verification with assertions enabled")
    os.umask(0o077)
    base = f"http://127.0.0.1:{args.port}/api"
    c = requests.Session()
    c.trust_env = False
    c.headers["Origin"] = base[:-4]
    checked(c, "POST", base + "/login", json={"password": os.environ["AINOVEL_FIXTURE_LOGIN"]})
    def get(path):
        return checked(c, "GET", base + path).json()
    config = get("/settings")
    if not (config["base_url"] == "http://fixture:8090/v1" and config["transport"] == "http" and
            all(config[role + "_model"] == "serial-fixture" for role in ("outline", "writing", "memory", "review"))):
        raise SystemExit("Refusing to send material to a non-fixture provider")
    if not args.state.exists():
        assert not args.check_only and not args.restart_check
        prefix = "模拟波动验收" if args.varied else "模拟验收"
        book = checked(c, "POST", base + "/novels", json={
            "title": f"{prefix} · 雾港{args.total}字", "genre": "航海悬疑",
            "premise": "雾港被困在同一天的潮汐里，一位记录员试图救出最后一艘船。"}).json()
        path = "/novels/" + book["id"]
        request = {"total_words": args.total, "target_words": args.target,
                   "style_preset": "mystery", "max_calls": 4200, "pause_after": 0,
                   "idempotency_key": "isolated-simulation-" + book["id"]}
        job = checked(c, "POST", base + path + "/serial", json=request).json()
        duplicate = checked(c, "POST", base + path + "/serial", json=request).json()
        assert job["id"] == duplicate["id"]
        state = {"novel_id": book["id"], "job_id": job["id"], "started": time.time(),
                 "total": args.total, "target": args.target, "varied": args.varied}
        with args.state.open("x", encoding="utf8") as stream:
            json.dump(state, stream)
    else:
        state = json.loads(args.state.read_text())
    path, job_path = "/novels/" + state["novel_id"], "/jobs/" + state["job_id"]
    print(json.dumps(state), flush=True)
    if args.start_only:
        return
    last = None
    while True:
        job = get(job_path)
        if last != job["current"] and (job["current"] % 20 == 0 or last is None):
            print(json.dumps({"chapters": job["current"], "words": job["result"]["words"],
                              "calls": job["result"]["calls_used"], "status": job["status"]}), flush=True)
        last = job["current"]
        if job["status"] not in ("pending", "running"):
            break
        if args.restart_check:
            raise AssertionError("job unexpectedly running when checking persistence")
        if time.time() - state["started"] > 7200:
            raise RuntimeError("verification time bound reached")
        time.sleep(1.25)
    if job["status"] != "succeeded":
        print({k: job[k] for k in ("status", "current", "error")}, job["result"]["phase"], job["result"].get("reason"))
        raise RuntimeError("serial run incomplete")
    progress = get(path + "/serial")
    assert progress["job"]["id"] == job["id"] and not progress["changed"]
    assert progress["threads"][0]["status"] == "resolved"
    assert progress["threads"][0]["last_number"] == job["count"]
    assert progress["plan"]["style"]["voice"] and progress["plan"]["world"]
    assert progress["arc"]["end"] == job["count"]
    arcs = progress["arcs"]
    while arcs[-1]["start"] > 1:
        batch = get(path + "/serial/arcs?job_id=" + job["id"] + "&before=" + str(arcs[-1]["start"]))
        assert batch["job_id"] == job["id"] and batch["arcs"]
        assert batch["arcs"][0]["end"] < arcs[-1]["start"]
        arcs.extend(batch["arcs"])
    assert [c["number"] for arc in reversed(arcs) for c in arc["chapters"]] == list(range(1, job["count"] + 1))
    assert all(arc["end"] - arc["start"] < 8 for arc in arcs)
    assert all(arc["start"] >= progress["plan"]["volumes"][arc["volume"]-1]["start"] and
               arc["end"] <= progress["plan"]["volumes"][arc["volume"]-1]["end"] for arc in arcs)
    started = time.monotonic()
    directory_response = checked(c, "GET", base + path + "/chapters?summary=true")
    elapsed = round(1000 * (time.monotonic() - started), 1)
    directory = directory_response.json()
    assert len(directory) == job["count"] == job["current"]
    assert all("content" not in chapter for chapter in directory)
    assert [row["number"] for row in directory] == list(range(1, job["count"] + 1))
    assert len({row["id"] for row in directory}) == len(directory)
    chapters = get(path + "/chapters")
    assert all(ch["status"] == "draft" and ch["revision"] == 1 for ch in chapters)
    assert len({hashlib.sha256(ch["content"].encode()).digest() for ch in chapters}) == len(chapters)
    assert not get(path + "/memories")
    notes = []
    while True:
        chunk = get(path + "/serial" + ("?before=" + str(notes[-1]["number"]) if notes else ""))["notes"]
        if not chunk:
            break
        notes.extend(chunk)
        if len(notes) > len(chapters):
            raise AssertionError("duplicate notes")
    assert len(notes) == len(chapters)
    assert sum(bool(note["milestone"]) for note in notes) == len(arcs)
    for ch, note in zip(chapters, reversed(notes)):
        assert not note["stale"] and note["chapter_id"] == ch["id"]
        assert note["words"] == chars(ch["content"]) and note["quote"] in ch["content"]
        assert all(item["quote"] in ch["content"] for item in [*note["states"], *note["events"]])
    actual_lengths = [chars(ch["content"]) for ch in chapters]
    words = sum(actual_lengths)
    # Check every decision independently, including any accumulated shortfall.
    written, expected_calls = 0, 1 + len(arcs)
    for index, actual in enumerate(actual_lengths):
        remaining = len(actual_lengths) - index
        gap = state["total"] - written
        minimum = max(0, gap - 5400 * (remaining - 1))
        target = min(6000, max(300, (gap + remaining - 1) // remaining, minimum))
        assert max(minimum, (target * 9 + 9) // 10) <= actual <= target * 11 // 10
        expected_calls += min(8, (target + 799) // 800) + 2
        written += actual
    extra_calls = job["result"]["calls_used"] - expected_calls
    if state.get("varied"):
        if len(actual_lengths) >= 10:
            assert len(set(actual_lengths)) >= 4
        if state["total"] == 1_000_000 and state["target"] == 2000:
            # Only the omitted ending and its audit should be repeated.
            assert extra_calls == 2 * (len(actual_lengths) // 37), extra_calls
    elif state["total"] % state["target"] == 0:
        assert all(length == state["target"] for length in actual_lengths)
    assert not any(k.startswith("_") for k in job["result"])
    assert words == job["result"]["words"] and words >= state["total"]
    assert get("/chapters/" + directory[-1]["id"])["content"] == chapters[-1]["content"]
    txt = checked(c, "GET", base + path + "/export").content.decode("utf-8")
    md = checked(c, "GET", base + path + "/export?format=md").content.decode("utf-8")
    book_title = get(path)["title"]
    for media, marker in ((txt, ""), (md, "## ")):
        expected = "\n\n".join([book_title] + [marker + f"第{ch['number']}章 {ch['title']}\n\n{ch['content']}" for ch in chapters]) + "\n"
        assert media == expected
    usage = get(path + "/usage")
    assert usage["requests"] == job["result"]["calls_used"]
    print(json.dumps({"passed": True, "simulation": True, "chapters": len(chapters), "actual_words": words,
                      "varied": state.get("varied", False), "extra_calls": extra_calls,
                      "distinct_lengths": len(set(actual_lengths)),
                      "shortest": min(actual_lengths), "longest": max(actual_lengths),
                      "volume_count": len(progress["plan"]["volumes"]), "notes": len(notes), "arcs": len(arcs),
                      "milestones": sum(bool(note["milestone"]) for note in notes),
                      "requests": usage["requests"], "directory_bytes": len(directory_response.content),
                      "directory_ms": elapsed, "text_bytes": len(txt.encode()), "markdown_bytes": len(md.encode()),
                      "text_sha256": hashlib.sha256(txt.encode()).hexdigest(),
                      "evidence": "all original quotes present; planned thread resolved at final chapter",
                      "elapsed_s": round(time.time()-state["started"], 1)}), flush=True)


if __name__ == "__main__":
    main()
