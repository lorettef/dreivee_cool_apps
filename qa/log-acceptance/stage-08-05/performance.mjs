import { performance } from "node:perf_hooks";
import { createLogEntry, logCsv, readShiftLog, startDemoLog } from "../../../frontend/app/demo-log.ts";

class Storage {
  values = new Map();
  get length() { return this.values.size; }
  key(index) { return [...this.values.keys()][index]; }
  getItem(key) { return this.values.get(key) ?? null; }
  setItem(key, value) { this.values.set(key, value); }
  removeItem(key) { this.values.delete(key); }
}
const run = "synthetic-benchmark";
const start = Date.UTC(2026, 11, 4);
const percentiles = (values) => {
  const sorted = [...values].sort((a, b) => a - b);
  return { n: sorted.length, p50: sorted[Math.ceil(sorted.length * .5) - 1],
    p95: sorted[Math.ceil(sorted.length * .95) - 1], max: sorted.at(-1) };
};
const measurements = [];
for (const count of [10, 100, 1000, 5000]) {
  globalThis.sessionStorage = new Storage();
  globalThis.localStorage = new Storage();
  startDemoLog({session: run, start: "2025-12-22 23:55:00", end: "2025-12-23 00:05:00",
    competition: true, started_at: start / 1000});
  const writes = [], formatting = [], blobs = [];
  const cpu = process.cpuUsage();
  for (let i = 0; i < count; i++) {
    const before = performance.now();
    const entry = createLogEntry(String(i), undefined, {action: "info"});
    entry.spoken('Заказ рядом, подача "500 метров".', start + i * 10);
    writes.push(performance.now() - before);
  }
  const log = readShiftLog(run);
  let byteLength;
  for (let i = 0; i < 16; i++) {
    const before = performance.now();
    const content = logCsv(log);
    const formatted = performance.now();
    byteLength = new Blob([content], {type: "text/csv;charset=utf-8"}).size;
    formatting.push(formatted - before);
    blobs.push(performance.now() - formatted);
  }
  const usage = process.resourceUsage();
  measurements.push({count, write_ms: percentiles(writes), format_ms: percentiles(formatting),
    blob_ms: percentiles(blobs), csv_bytes: byteLength,
    serialized_storage_bytes: [...localStorage.values.entries(), ...sessionStorage.values.entries()]
      .reduce((sum, [key, value]) => sum + Buffer.byteLength(key) + Buffer.byteLength(value), 0),
    cpu_us: process.cpuUsage(cpu), rss_bytes: process.memoryUsage().rss, peak_rss_kib: usage.maxRSS});
}
console.log(JSON.stringify({runtime: process.version, model: "synthetic in-memory Web Storage adapter", measurements}, null, 2));
