const fs = require("node:fs");
const path = require("node:path");
const assert = require("node:assert/strict");
const { chromium } = require("playwright");
const counts = [10, 100, 1000, 5000];

async function run() {
  const browser = await chromium.launch({channel: "msedge"});
  const results = [];
  try {
    for (const count of counts) {
      const context = await browser.newContext();
      const session = "synthetic-export-" + count;
      const page = await context.newPage();
      await page.goto("http://localhost:3181/logs/?session=" + session);
      const measured = await page.evaluate(({count, session}) => {
        const start = Date.UTC(2026, 11, 4);
        const key = "drive-demo-log-" + session;
        let serializedStorageBytes = 0;
        const encoder = new TextEncoder();
        const started = performance.now();
        function put(name, value) {
          const serialized = JSON.stringify(value);
          localStorage.setItem(name, serialized);
          serializedStorageBytes += encoder.encode(name).length + encoder.encode(serialized).length;
        }
        put(key, {start, entries: [], competition: true,
          shiftStart: "2025-12-22 23:55:00", shiftEnd: "2025-12-23 00:05:00"});
        for (let i = 0; i < count; i++) {
          const id = String(i);
          const event = {speaker: "assistant", action: "info",
            text: 'Заказ рядом, подача "500 метров".', real: start + i * 10};
          put(key + ":" + id, {id, assistant: event, assistantSegments: [event]});
        }
        return {serializedStorageBytes, fixtureWriteMs: performance.now() - started};
      }, {count, session});
      await page.reload();
      const button = page.getByRole("button", {name: "Скачать LEDOROOB_log.csv", exact:true});
      await button.waitFor({timeout: 20000});
      const cdp = await context.newCDPSession(page);
      await cdp.send("Performance.enable");
      const stats = () => cdp.send("Performance.getMetrics").then(result =>
        Object.fromEntries(result.metrics.map(x => [x.name, x.value])));
      const before = await stats();
      const started = performance.now();
      const pending = page.waitForEvent("download", {timeout: 15000});
      await button.click({timeout: 15000});
      const download = await pending;
      const ms = performance.now() - started;
      const after = await stats();
      assert.equal(download.suggestedFilename(), "LEDOROOB_log.csv");
      const downloadPath = await download.path();
      const csv = fs.readFileSync(downloadPath);
      assert.equal(csv.toString("utf8").split("\r\n").length - 2, count);
      results.push({rows: count, ...measured, bytes: csv.length, download_event_ms: ms,
        renderer_task_ms: (after.TaskDuration - before.TaskDuration) * 1000,
        renderer_js_heap_before_bytes: before.JSHeapUsedSize,
        renderer_js_heap_after_bytes: after.JSHeapUsedSize});
      await context.close();
    }
  } finally {
    fs.writeFileSync(path.join(__dirname, "browser-performance.json"), JSON.stringify(results, null, 2) + "\n");
    await browser.close();
  }
}
run().catch(error => { console.error(error); process.exitCode = 1; });
