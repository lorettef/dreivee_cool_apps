// Run against the isolated Compose stack. Requires Playwright Chromium or PLAYWRIGHT_CHANNEL=msedge.
const assert = require("node:assert/strict");
const { test } = require("node:test");
const { performance } = require("node:perf_hooks");
const { randomUUID } = require("node:crypto");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { chromium } = require("playwright");

const origin = process.env.SHIFT_E2E_ORIGIN || "http://localhost:3181";
const seconds = Number(process.env.SHIFT_E2E_SECONDS || 600);
assert.ok(Number.isInteger(seconds) && seconds >= 8 && seconds <= 1200);
assert.ok(["localhost", "127.0.0.1"].includes(new URL(origin).hostname));

function stamp(offset) {
  return new Date(Date.UTC(2025, 11, 1, 23, 59, 57 + offset)).toISOString().slice(0, 19).replace("T", " ");
}

test("final fragment prepares, resumes, exports and restarts in the browser", { timeout: (seconds + 120) * 1000 }, async () => {
  const browser = await chromium.launch({ channel: process.env.PLAYWRIGHT_CHANNEL || undefined });
  try {
    const context = await browser.newContext();
    const page = await context.newPage();
    page.setDefaultTimeout(20000);
    await page.goto(`${origin}/replay/`);
    const files = {
      zone_distances: readFileSync(join(__dirname, "../../qa/dataset-acceptance/stage-08-02/fixture/final_shift/zone_distances.csv"), "utf8"),
      feed_snapshots: `ts,order_ids,pickup_m\n${stamp(0)},984123,500\n${stamp(5)},984124,300\n${stamp(seconds)},984124,200\n`,
      smart_notifications: `sent_ts,order_id,pickup_m,price\n${stamp(0)},984123,500,450\n`,
      orders: `order_id,created_ts,from_zone,to_zone,passenger_price,recommended_price,trip_duration_s\n984123,${stamp(-60)},20,29,450,500,300\n984124,${stamp(4)},21,30,550,600,300\n`,
    };
    for (const [name, csv] of Object.entries(files)) {
      await page.locator(`input[name="${name}"]`).setInputFiles({
        name: `${name}.csv`, mimeType: "text/csv", buffer: Buffer.from(csv),
      });
    }

    const preparing = performance.now();
    const uploadPromise = page.waitForResponse(response => new URL(response.url()).pathname === "/api/demo/replay/final/"
      && response.request().method() === "POST");
    await page.getByRole("button", { name: "Подготовить смену" }).click();
    const upload = await uploadPromise;
    assert.equal(upload.status(), 201, await upload.text());
    const start = page.getByRole("button", { name: "Начать смену" });
    await start.waitFor();
    console.log(`Preparation to ready control: ${Math.round(performance.now() - preparing)} ms`);
    const finalUrl = page.url();
    const session = new URL(finalUrl).searchParams.get("final");
    assert.ok(session);
    const snapshotUrl = `${origin}/api/demo/replay/${session}/`;
    const read = async () => {
      const response = await page.request.get(snapshotUrl);
      assert.equal(response.status(), 200);
      return (await response.json()).state;
    };
    assert.equal((await read()).replay.started_at, null);
    await page.reload();
    await start.waitFor();
    assert.equal((await read()).replay.started_at, null);
    let startRequests = 0;
    page.on("request", request => {
      if (request.url() === snapshotUrl && request.method() === "PATCH") startRequests++;
    });
    const responsePromise = page.waitForResponse(response => response.url() === snapshotUrl && response.request().method() === "PATCH");
    await start.dblclick();
    const started = (await (await responsePromise).json()).state;
    assert.deepEqual(started.feed_ids, ["984123"]);
    assert.deepEqual(started.smart_order_ids, ["984123"]);
    assert.equal(startRequests, 1);

    const sameTab = await context.newPage();
    await sameTab.goto(finalUrl);
    assert.equal(await sameTab.getByRole("button", { name: "Начать смену" }).count(), 0);
    assert.equal((await read()).replay.started_at, started.replay.started_at);
    await sameTab.close();
    await context.setOffline(true);
    await new Promise(resolve => setTimeout(resolve, 5500));
    await context.setOffline(false);
    const updated = await page.waitForResponse(async response => {
      if (response.url() !== snapshotUrl || response.request().method() !== "GET" || !response.ok()) return false;
      return (await response.json()).state.feed_ids.includes("984124");
    });
    assert.equal((await updated.json()).state.replay.started_at, started.replay.started_at);
    const busy = await page.request.post(`${origin}/api/demo/command/`, { data: {
      session, revision: (await read()).revision, request_id: randomUUID(), action: "smart_disable",
    } });
    assert.equal(busy.status(), 200);
    assert.equal((await busy.json()).state.smart_enabled, false);
    await page.reload();
    await page.getByRole("heading", { name: "Финальная смена" }).waitFor();
    const status = page.getByRole("switch", { name: "Уведомления о новых заказах" });
    await status.waitFor();
    assert.equal(await status.getAttribute("aria-checked"), "false");
    assert.equal((await read()).replay.started_at, started.replay.started_at);

    const active = await read();
    assert.equal(active.replay_ended, false);
    const toUtc = value => Date.parse(value.replace(" ", "T") + "Z");
    assert.equal(toUtc(active.replay.end) - toUtc(active.replay.start), (seconds + 15) * 1000);

    // Exercise the real download with a fixture entry. This run has no speech provider.
    await page.evaluate(() => {
      const key = sessionStorage.getItem("drive-active-log");
      const log = JSON.parse(sessionStorage.getItem(key));
      log.entries.push({ id: "export-fixture", assistant: {
        speaker: "assistant", action: "info", text: "Проверка экспорта", real: log.start,
      } });
      sessionStorage.setItem(key, JSON.stringify(log));
    });
    await page.goto(`${origin}/logs`);
    const downloadPromise = page.waitForEvent("download");
    await page.getByRole("button", { name: "Скачать LEDOROOB_log.csv" }).click();
    const download = await downloadPromise;
    assert.equal(download.suggestedFilename(), "LEDOROOB_log.csv");
    const chunks = [];
    for await (const chunk of await download.createReadStream()) chunks.push(chunk);
    const csv = Buffer.concat(chunks).toString("utf8").replace(/^\uFEFF/, "");
    assert.match(csv, /^ts,speaker,order_id,action,bid,text,real_ts\r?\n/);
    assert.match(csv, /Проверка экспорта/);
    await page.goto(finalUrl);
    await page.getByRole("button", { name: "Начать заново" }).click();
    await start.waitFor();
    const restarted = new URL(page.url()).searchParams.get("final");
    assert.ok(restarted && restarted !== session);
    const restartedUrl = `${origin}/api/demo/replay/${restarted}/`;
    assert.equal((await (await page.request.get(restartedUrl)).json()).state.replay.started_at, null);
    const starts = await Promise.all([page.request.patch(restartedUrl), page.request.patch(restartedUrl)]);
    const restartedStates = await Promise.all(starts.map(async result => {
      assert.equal(result.status(), 200);
      return (await result.json()).state;
    }));
    assert.equal(restartedStates[0].replay.started_at, restartedStates[1].replay.started_at);
    assert.equal(restartedStates[0].revision, restartedStates[1].revision);
    assert.equal((await read()).replay.started_at, started.replay.started_at);
    const secondSession = randomUUID();
    const restartAgain = () => page.request.post(`${origin}/api/demo/replay/final/`, {
      multipart: { source_session: session, session: secondSession },
    });
    const secondRestart = await restartAgain();
    assert.equal(secondRestart.status(), 201);
    assert.equal((await secondRestart.json()).session, secondSession);
    const retry = await restartAgain();
    assert.equal(retry.status(), 200);
    assert.equal((await retry.json()).session, secondSession);
    assert.equal((await read()).replay.started_at, started.replay.started_at);
  } finally {
    await browser.close();
  }
});

test("main demo retries initial feed creation with the same session", { timeout: 30000 }, async () => {
  const browser = await chromium.launch({ channel: process.env.PLAYWRIGHT_CHANNEL || undefined });
  try {
    const page = await browser.newPage();
    const openUrls = [];
    await page.route("**/api/demo/feed/**", async route => {
      openUrls.push(route.request().url());
      if (openUrls.length === 1) await route.abort("internetdisconnected");
      else await route.continue();
    });
    await page.goto(origin);
    await page.getByRole("article", { name: "Заказ · Анна" }).waitFor();
    assert.equal(openUrls.length, 2);
    assert.equal(openUrls[0], openUrls[1]);
  } finally {
    await browser.close();
  }
});

test("switching between historical previews starts the selected replay", { timeout: 30000 }, async () => {
  const browser = await chromium.launch({ channel: process.env.PLAYWRIGHT_CHANNEL || undefined });
  try {
    const page = await browser.newPage();
    const open = async id => {
      const started = page.waitForResponse(response => new URL(response.url()).pathname === "/api/demo/replay/"
        && response.request().method() === "POST");
      await page.goto(`${origin}/replay/?shift=${id}`);
      const response = await started;
      assert.ok(response.ok());
      const snapshot = await response.json();
      assert.equal(snapshot.state.replay.shift_id, id);
      assert.equal(typeof snapshot.state.replay.started_at, "number");
      assert.equal(await page.getByRole("button", { name: "Начать смену" }).count(), 0);
      return snapshot;
    };
    const first = await open(70736);
    const second = await open(65266);
    const reopened = await open(70736);
    assert.notEqual(second.session, first.session);
    assert.notEqual(reopened.session, first.session);
    const preserved = await page.request.get(`${origin}/api/demo/replay/${first.session}/`);
    assert.equal(preserved.status(), 200);
    assert.equal((await preserved.json()).state.replay.started_at, first.state.replay.started_at);
  } finally {
    await browser.close();
  }
});
