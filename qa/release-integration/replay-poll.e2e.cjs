const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { test } = require("node:test");
const { chromium } = require("playwright");

const origin = "http://localhost:3181";
const names = ["orders", "feed_snapshots", "smart_notifications", "zone_distances"];

test("the browser stops polling after applying a replay-ended snapshot", { timeout: 25000 }, async () => {
  const browser = await chromium.launch({ channel: process.env.PLAYWRIGHT_CHANNEL || "msedge" });
  try {
    const page = await browser.newPage({ viewport: { width: 390, height: 844 } });
    const multipart = Object.fromEntries(names.map(field => {
      const name = field + ".csv";
      return [field, { name, mimeType: "text/csv", buffer: readFileSync(join(__dirname, "run-restored", "package", name)) }];
    }));
    const prepared = await page.request.post(origin + "/api/demo/replay/final/", { multipart });
    assert.equal(prepared.status(), 201, await prepared.text());
    const { session } = await prepared.json();
    let activePolls = 0;
    await page.route(`**/api/demo/replay/${session}/`, async route => {
      if (route.request().method() !== "GET") return route.continue();
      const response = await route.fetch();
      const data = await response.json();
      if (data.state?.replay?.started_at == null) return route.fulfill({ response });
      if (++activePolls !== 2) return route.fulfill({ response });
      const state = data.state;
      state.revision++;
      state.snapshot_at_ms = Math.round(state.replay.started_at * 1000) + 600_000;
      Object.assign(state, { replay_ended: true, orders: {}, visible: [], feed_ids: [], notification_ids: [] });
      return route.fulfill({ response, json: data });
    });
    await page.goto(origin + "/replay/?final=" + session);
    await page.getByRole("button", { name: "Запустить смену", exact: true }).click();
    await page.getByText("Смена завершена", { exact: true }).filter({ visible: true }).first().waitFor();
    await page.waitForTimeout(2400);
    assert.equal(activePolls, 2);
  } finally {
    await browser.close();
  }
});
