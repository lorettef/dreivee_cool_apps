import assert from "node:assert/strict";
import { test } from "node:test";
import { createReplayClock, isCurrentSnapshot } from "../app/replay-clock.ts";

test("calibrates on the request midpoint and advances independently of Date.now", () => {
  const clock = createReplayClock();
  clock.observe(100000, 10, 210);
  assert.equal(clock.now(210), 100100);
  assert.equal(clock.now(1210), 101100);
  clock.observe(99000, 50, 900);
  assert.equal(clock.now(1210), 101100);
  const utteranceOffset = clock.epochOffset();
  clock.observe(102000, 1000, 1300);
  assert.equal((utteranceOffset + 1400) - (utteranceOffset + 1300), 100);
});

test("rejects older snapshots even with the same revision", () => {
  const newest = { revision: 5, snapshot_at_ms: 10050 };
  assert.equal(isCurrentSnapshot(newest, { revision: 5, snapshot_at_ms: 10001 }), false);
  assert.equal(isCurrentSnapshot(newest, { revision: 4, snapshot_at_ms: 10100 }), false);
  assert.equal(isCurrentSnapshot(newest, { revision: 5, snapshot_at_ms: 10051 }), true);
  assert.equal(isCurrentSnapshot(newest, { revision: 6, snapshot_at_ms: 10051 }), true);
  assert.equal(isCurrentSnapshot(newest, { revision: 6, snapshot_at_ms: 10001 }), true);
});
