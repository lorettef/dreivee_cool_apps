import assert from "node:assert/strict";
import { test } from "node:test";
import { baseSpeedScore, createLogEntry, logCsv, logRows, medianLatency, readDemoLog, recommendationSource, responseLatency, startDemoLog, watchShiftLog } from "../app/demo-log.ts";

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
  const manual = createLogEntry("manual");
  manual.command("Метка конца речи неизвестна");
  manual.timing({ outcome: "stt_error", elapsed_ms: 1000, capture_ms: 300 });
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
  assert.deepEqual(log.entries.map(responseLatency), [825, undefined, undefined, undefined, undefined]);
  assert.equal(log.entries.find(entry => entry.id === "manual").unmeasuredCommand, "Метка конца речи неизвестна");
  const csv = logCsv(log);
  assert.equal(csv.split("\r\n")[0], "ts,speaker,order_id,action,bid,text,real_ts");
  assert.match(csv, /"Подскажи, какой заказ лучше"/);
  assert.match(csv, /2026-12-01 08:00:00\.950\r\n/);
  assert.match(csv, /"ТЦ «Туймаада»\. Используй ""500"", если подходит\. Подача четыре минуты\."/);
  assert.doesNotMatch(csv, /Метка конца речи неизвестна/);
});

test("speed score uses the case thresholds and the measured median", () => {
  assert.equal(baseSpeedScore(medianLatency([])), undefined);
  assert.equal(medianLatency([1001, 1000]), 1000.5);
  for (const [ms, score] of [[1000, 20], [1000.5, 16], [1500, 16], [1501, 12], [2000, 12], [2001, 6], [3000, 6], [3001, 0]]) {
    assert.equal(baseSpeedScore(ms), score);
  }
});

test("competition CSV expands multi-order speech, filters bids and stops at minute ten", () => {
  const start = Date.parse("2026-12-04T08:00:00.000Z");
  const csv = logCsv({
    competition: true, start, shiftStart: "2025-12-22 07:55:00", shiftEnd: "2025-12-22 08:05:00",
    entries: [{
      id: "two-orders",
      driver: { speaker: "driver", action: "command", order_id: "00101", bid: 500, verifiedBid: true,
        text: "Предложи пятьсот рублей", real: start + 113 },
      assistantSegments: [
        { speaker: "assistant", action: "info", order_id: "00101", order_ids: ["00101", "102"], bid: 500,
          text: 'Тариф "500", рядом', real: start + 750 },
        { speaker: "assistant", action: "info", order_id: "102", bid: 500,
          text: "Подача 500 метров, всего 7 минут", real: start + 900 },
        { speaker: "assistant", action: "info", text: "Вне окна", real: start + 600000 },
      ],
    }],
  });
  assert.deepEqual(csv.trimEnd().split("\r\n").slice(1), [
    "2025-12-22 07:55:00,driver,00101,command,500,Предложи пятьсот рублей,2026-12-04 08:00:00.113",
    '2025-12-22 07:55:00,assistant,00101,info,500,"Тариф ""500"", рядом",2026-12-04 08:00:00.750',
    '2025-12-22 07:55:00,assistant,102,info,500,"Тариф ""500"", рядом",2026-12-04 08:00:00.750',
    '2025-12-22 07:55:00,assistant,102,info,,"Подача 500 метров, всего 7 минут",2026-12-04 08:00:00.900',
  ]);
});

test("the live journal updates for local and same-owner tab writes", t => {
  function storage() {
    const data = new Map();
    return { get length() { return data.size; }, key: i => [...data.keys()][i],
      getItem: key => data.get(key) ?? null, setItem: (key, value) => data.set(key, value) };
  }
  let stop;
  t.after(() => stop?.());
  const browser = new EventTarget();
  const shared = storage();
  for (const [key, value] of Object.entries({ window: browser, sessionStorage: storage(), localStorage: shared })) {
    const original = Object.getOwnPropertyDescriptor(globalThis, key);
    Object.defineProperty(globalThis, key, { configurable: true, value });
    t.after(() => original ? Object.defineProperty(globalThis, key, original) : delete globalThis[key]);
  }
  const session = "journal";
  const start = Date.parse("2026-12-01T08:00:00Z");
  startDemoLog({ session, start: "2026-12-01 17:00:00", started_at: start / 1000, competition: true });
  let log;
  stop = watchShiftLog(session, value => { log = value; });
  createLogEntry("first", start).command("Какой заказ лучше?");
  assert.deepEqual(log.entries.map(entry => entry.id), ["first"]);
  const key = "drive-demo-log-journal:second";
  shared.setItem(key, JSON.stringify({ id: "second" }));
  browser.dispatchEvent(Object.assign(new Event("storage"), { key }));
  assert.deepEqual(log.entries.map(entry => entry.id), ["first", "second"]);

  const advice = createLogEntry("advice", undefined, { action: "recommend", order_id: "101", bid: 500 });
  advice.spoken("Пассажир предлагает 500 рублей.", start + 500);
  advice.spoken("Подача две минуты. Берём?", start + 2000, true);
  assert.deepEqual(logRows(log).filter(row => row.speaker === "assistant")
    .map(({ order_id, action, bid, text, real }) => [order_id, action, bid, text, real]), [
    ["101", "recommend", 500, "Пассажир предлагает 500 рублей.", start + 500],
    ["101", "info", undefined, "Подача две минуты. Берём?", start + 2000],
  ]);
});

test("competition CSV uses a half-open window across midnight and preserves CSV text and identifiers", () => {
  const start = Date.parse("2026-12-04T08:00:00Z");
  const order = "001234567890123456789012";
  const logs = [
    [-1, "До старта"], [0, 'Заказ, "рядом"\nПродолжение'],
    [599999, "Последний"], [600000, "Граница"], [600001, "После конца"],
  ];
  const csv = logCsv({
    competition: true, start, shiftStart: "2025-12-22 23:55:00", shiftEnd: "2025-12-23 00:05:00",
    entries: logs.map(([offset, text]) => ({
      id: String(offset),
      assistant: { speaker: "assistant", action: "info", order_id: order, text, real: start + offset },
    })),
  });
  assert.equal(csv, [
    "ts,speaker,order_id,action,bid,text,real_ts",
    `2025-12-22 23:55:00,assistant,${order},info,,"Заказ, ""рядом""\nПродолжение",2026-12-04 08:00:00.000`,
    `2025-12-23 00:04:59,assistant,${order},info,,Последний,2026-12-04 08:09:59.999`,
    "",
  ].join("\r\n"));
});

test("competition CSV follows short and long replay bounds", () => {
  const start = Date.parse("2026-12-04T08:00:00Z");
  for (const [shiftEnd, duration] of [["2025-12-23 00:00:30", 45_000], ["2025-12-23 00:15:00", 915_000]]) {
    const csv = logCsv({
      competition: true, start, shiftStart: "2025-12-22 23:59:45", shiftEnd,
      entries: [-1, 0, duration - 1, duration].map((offset, index) => ({
        id: String(index),
        assistant: { speaker: "assistant", action: "info", text: ["prestart", "first", "last", "end"][index], real: start + offset },
      })),
    });
    assert.match(csv, /,first,/);
    assert.match(csv, /,last,/);
    assert.doesNotMatch(csv, /,(?:prestart|end),/);
  }
});
