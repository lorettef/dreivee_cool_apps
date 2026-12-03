import { createLogEntry, readShiftLog, startDemoLog } from "../../../frontend/app/demo-log.ts";
import assert from "node:assert/strict";
class Storage extends Map {
  fail = false;
  get length() { return this.size; }
  key(index) { return [...this.keys()][index]; }
  getItem(key) { return this.get(key) ?? null; }
  setItem(key, value) {
    if (this.fail) throw new DOMException("quota", "QuotaExceededError");
    this.set(key, value);
  }
  removeItem(key) { this.delete(key); }
}
globalThis.sessionStorage = new Storage();
globalThis.localStorage = new Storage();
const start = Date.UTC(2026, 11, 4);
startDemoLog({session: "quota-update", start: "2025-12-22 23:55:00", started_at: start / 1000, competition: true});
const log = createLogEntry("turn", start);
log.command("А далеко ехать?");
localStorage.fail = true;
log.spoken("Подача две минуты.", start + 500);
assert.equal(readShiftLog("quota-update").entries[0].assistant?.text, "Подача две минуты.");
assert.equal(readShiftLog("quota-update").entries.length, 1);
assert.ok(sessionStorage.has("drive-demo-log-quota-update:turn"));
localStorage.fail = false;
log.spoken("Маршрут свободен.", start + 850, true);
assert.equal(readShiftLog("quota-update").entries[0].assistantSegments.length, 2);
assert.equal(sessionStorage.has("drive-demo-log-quota-update:turn"), false);
console.log("Shared write, tab fallback, reread, and recovery verified without duplicate entries.");
