import assert from "node:assert/strict";
import { test } from "node:test";
import { baseSpeedScore, createLogEntry, logCsv, logRows, medianLatency, readDemoLog, recommendationSource, responseLatency } from "../app/demo-log.ts";

test("exports the required seven CSV columns and measures actual spoken replies", t => {
  let stored;
  const previous = Object.getOwnPropertyDescriptor(globalThis, "sessionStorage");
  Object.defineProperty(globalThis, "sessionStorage", {
    configurable: true,
    value: { getItem: () => stored, setItem: (_, value) => { stored = value; } },
  });
  t.after(() => {
    if (previous) Object.defineProperty(globalThis, "sessionStorage", previous);
    else delete globalThis.sessionStorage;
  });
  const speechEnd = Date.parse("2026-12-01T08:00:00.125Z");
  const turn = createLogEntry("command", speechEnd);
  turn.command("Подскажи, какой заказ лучше");
  turn.spoken('ТЦ «Туймаада». Используй "500", если подходит.', speechEnd + 825);
  turn.details({ action: "recommend", order_id: "market", bid: 500, source: recommendationSource() });
  turn.spoken("Подача четыре минуты.", speechEnd + 2000);
  const failed = createLogEntry("failed", speechEnd + 4000);
  failed.command("Где больше заказов?");
  failed.timing({ outcome: "audio_blocked", elapsed_ms: 1000, capture_ms: 300 });
  const announcement = createLogEntry("auto", undefined, { action: "announce", order_id: "market", bid: 500 });
  announcement.spoken("Отклик отправлен.", speechEnd + 6500);
  const smart = createLogEntry("popup", undefined, { action: "recommend", order_id: "market", bid: 550,
    source: recommendationSource(speechEnd + 20000) });
  smart.spoken("Пассажир предлагает 550 рублей.", speechEnd + 7000);

  const log = readDemoLog();
  const rows = logRows(log);
  assert.deepEqual(rows.map(row => row.action), ["command", "recommend", "command", "announce", "recommend"]);
  assert.deepEqual(rows.map(row => row.source), [undefined, "feed", undefined, undefined, "smart"]);
  assert.deepEqual(rows.map(row => row.latencyMs), [undefined, 825, undefined, undefined, undefined]);
  assert.equal(rows[0].order_id, "market");
  assert.equal(rows[1].real_ts, "2026-12-01T08:00:00.950Z");
  assert.equal(rows[1].ts, "2026-12-01 18:00:00");
  assert.deepEqual(log.entries.map(responseLatency), [825, undefined, undefined, undefined]);
  const csv = logCsv(log);
  assert.equal(csv.split("\r\n")[0], "ts,speaker,order_id,action,bid,text,real_ts");
  assert.match(csv, /"Подскажи, какой заказ лучше"/);
  assert.match(csv, /"ТЦ «Туймаада»\. Используй ""500"", если подходит\. Подача четыре минуты\."/);
});

test("speed score uses the case thresholds and the measured median", () => {
  assert.equal(baseSpeedScore(medianLatency([])), undefined);
  assert.equal(medianLatency([1001, 1000]), 1000.5);
  for (const [ms, score] of [[1000, 20], [1000.5, 16], [1500, 16], [1501, 12], [2000, 12], [2001, 6], [3000, 6], [3001, 0]]) {
    assert.equal(baseSpeedScore(ms), score);
  }
});
