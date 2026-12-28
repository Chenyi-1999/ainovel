import { hasOutline, outlineGuard, readOutline } from "../src/outlineEditor.ts";
import test from "node:test";
import assert from "node:assert/strict";
import { serialEstimate, serialBudget, callLimit, isActiveJob, isResumableSerial, serialStatus } from "../src/serialPolicy.ts";
import { chapterSummary, filterChapterDirectory, matchesChapterRequest } from "../src/chapterDirectory.ts";

test("plans a million new characters without exceeding the supported chapter count", () => {
  assert.deepEqual(serialEstimate(1_000_000, 2000), { chapters: 500, volumes: 13, arcs: 65, fullCalls: 2566, trialCalls: 7 });
  assert.deepEqual(serialEstimate(1001, 500), { chapters: 3, volumes: 1, arcs: 1, fullCalls: 11, trialCalls: 5 });
  assert.deepEqual(serialEstimate(3_000_000, 1500), { chapters: 2000, volumes: 16, arcs: 256, fullCalls: 8257, trialCalls: 6 });
  for (const values of [[999, 500], [3_000_001, 1500], [1_000_000, 499], [1_000_000, 5001],
    [1_001_000, 500], [10_000, 500.1], [Number.NaN, 1800]]) {
    assert.equal(serialEstimate(...values), null);
  }
});

test("uses a smaller initial call budget for planning or a first-chapter trial", () => {
  assert.equal(serialBudget(500, 2000, -1), 4);
  assert.equal(serialBudget(500, 2000, 1), 15);
  assert.equal(serialBudget(500, 2000, 0), 3262);
  assert.equal(serialBudget(499, 2000, 1, 8, 15), 23);
  assert.equal(serialBudget(499, 2000, 0, 8, 15), 3264);
  assert.equal(serialBudget(1, 2000, 1, 2, 300), 300);
  assert.equal(serialBudget(500, 2000, 0, 49_000), 50_000);
});

test("restoring a paid run preserves the existing call cap and requires unspent budget", () => {
  for (const value of ["", "3.5", "oops", "200", "50001"]) assert.equal(callLimit(value, 301), null);
  assert.equal(callLimit("301", 301), 301);
  assert.equal(callLimit("50000", 50000), 50000);
  assert.equal(callLimit("50000", 50001), null);
});

test("pause, failure, cancellation and permanent stop have distinct controls", () => {
  assert.equal(serialStatus("running", true), "正在暂停");
  assert.equal(serialStatus("stopped"), "已结束");
  for (const state of ["paused", "failed", "cancelled"]) {
    assert.equal(isResumableSerial(state), true);
    assert.equal(isActiveJob(state), false);
  }
  assert.equal(isResumableSerial("stopped"), false);
  assert.equal(isResumableSerial("succeeded"), false);
  assert.equal(isActiveJob("running"), true);
  assert.equal(isActiveJob("pending"), true);
});

const chapter = (number, title) => ({
  id: String(number), novel_id: "book", number, title, content: "正文", status: "draft",
});

test("directory search jumps to an exact chapter for numeric queries and searches titles case-insensitively", () => {
  const directory = [
    chapterSummary(chapter(1, "雪夜")), chapterSummary(chapter(10, "第1个信号")),
    chapterSummary(chapter(101, "FOG 雨巷")),
  ];
  assert.deepEqual(filterChapterDirectory(directory, "  第 001 章 ").map(c => c.id), ["1"]);
  assert.deepEqual(filterChapterDirectory(directory, "10").map(c => c.id), ["10"]);
  assert.deepEqual(filterChapterDirectory(directory, " fog ").map(c => c.id), ["101"]);
  assert.deepEqual(filterChapterDirectory(directory, "雨巷").map(c => c.id), ["101"]);
  assert.deepEqual(filterChapterDirectory(directory, "第999章"), []);
  assert.equal(filterChapterDirectory(directory, ""), directory);
  assert.equal(Object.hasOwn(directory[0], "content"), false);
});

test("late or mismatched chapter details cannot replace the selected book's text", () => {
  const body = chapter(101, "雨巷");
  assert.equal(matchesChapterRequest(body, "book", "101", { novelId: "book", request: 5 }, 5), true);
  assert.equal(matchesChapterRequest(body, "book", "101", { novelId: "book", request: 6 }, 5), false);
  assert.equal(matchesChapterRequest(body, "book", "101", { novelId: "new-book", request: 5 }, 5), false);
  assert.equal(matchesChapterRequest(body, "book", "10", { novelId: "book", request: 5 }, 5), false);
  assert.equal(matchesChapterRequest({ ...body, novel_id: "wrong" }, "book", "101", { novelId: "book", request: 5 }, 5), false);
});

test("a partial last section and volume boundaries count only required model calls", () => {
  assert.equal(serialEstimate(4000, 2000).fullCalls, 12);
  assert.equal(serialEstimate(4000, 2000).trialCalls, 7);
  assert.equal(serialEstimate(1601, 1000).fullCalls, 9);
  assert.equal(serialEstimate(1000, 5000).fullCalls, 6);
  assert.equal(serialEstimate(82000, 2000).arcs, 6);
  for (const target of [500, 601, 800, 1600, 2000, 4400, 5000]) {
    for (const total of [1001, 45678, 999999, 1000000]) {
      const e = serialEstimate(total, target);
      let words = 0, calls = 1 + e.arcs;
      for (let left = e.chapters; left > 0; left--) {
        const length = Math.ceil((total - words) / left);
        words += length;
        calls += Math.ceil(length / 800) + 2;
      }
      assert.equal(e.fullCalls, calls);
      assert.ok(serialBudget(e.chapters, target, 0) >= e.fullCalls);
    }
  }
});

test("advanced outline edits preserve unseen planning fields and guard malformed previews", () => {
  const original = { world: "潮汐港", characters: [{ name: "沈遥" }], volumes: [{ title: "灯塔", start: 1 }],
    threads: [{ id: "F1", due: 57 }], metadata: { revision: 5 } };
  assert.deepEqual(readOutline(JSON.stringify(original)), { outline: original, error: "" });
  for (const raw of ["", "{", "null", "[]", '{"characters":{}}', '{"volumes":[null]}',
    '{"characters":[{"role":{}}]}', '{"world":["a"]}']) {
    assert.ok(readOutline(raw).error);
    assert.deepEqual(readOutline(raw).outline, {});
  }
});

test("every outline action respects existing plans and unsaved changes", () => {
  assert.equal(hasOutline({}), false);
  assert.equal(hasOutline(null), false);
  assert.equal(hasOutline({ synopsis: "起点" }), true);
  assert.equal(outlineGuard(false, false), "");
  assert.match(outlineGuard(true, false), /结束本轮/);
  assert.match(outlineGuard(true, true), /结束本轮/);
  assert.match(outlineGuard(false, true), /保存/);
});
