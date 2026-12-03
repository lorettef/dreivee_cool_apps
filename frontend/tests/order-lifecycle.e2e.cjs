const assert = require("node:assert/strict");
const { randomUUID } = require("node:crypto");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { test } = require("node:test");
const { chromium } = require("playwright");

const origin = process.env.SHIFT_E2E_ORIGIN || "http://localhost:3181";
assert.ok(["localhost", "127.0.0.1"].includes(new URL(origin).hostname));
const order = "1973000137";
const other = "1973000138";
const stamp = seconds => new Date(Date.UTC(2025, 11, 1, 23, 59, 57, seconds * 1000))
  .toISOString().slice(0, 23).replace("T", " ");

async function openShift(page, frames, notices = []) {
  const files = {
    zone_distances: readFileSync(join(__dirname, "../../qa/dataset-acceptance/stage-08-02/fixture/final_shift/zone_distances.csv"), "utf8").trimEnd().split(/\r?\n/),
    feed_snapshots: ["ts,order_ids,pickup_m", ...frames.map(([at, ids, distance]) => [stamp(at), ids, distance].join(","))],
    smart_notifications: ["sent_ts,order_id,pickup_m,price", ...notices.map(([at, id, meters, fare]) =>
      [stamp(at), id, meters, fare].join(","))],
    orders: ["order_id,created_ts,from_zone,to_zone,passenger_price,recommended_price,trip_duration_s",
      [order, stamp(-1), 20, 29, 450, 500, 300].join(","), [other, stamp(-1), 21, 28, 550, 600, 300].join(",")],
  };
  const upload = await page.request.post(origin + "/api/demo/replay/final/", {
    multipart: { defer_start: "true", ...Object.fromEntries(Object.entries(files).map(([name, lines]) =>
      [name, { name: name + ".csv", mimeType: "text/csv", buffer: Buffer.from(lines.join("\n") + "\n") }])) },
  });
  assert.equal(upload.status(), 201, await upload.text());
  const { session } = await upload.json();
  const snapshot = () => page.request.get(origin + "/api/demo/replay/" + session + "/").then(r => r.json()).then(r => r.state);
  const command = async (action, state, extra = {}) => {
    const response = await page.request.post(origin + "/api/demo/command/", { data: {
      session, revision: state.revision, request_id: randomUUID(), action, order, ...extra,
    } });
    assert.equal(response.status(), 200, await response.text());
    return response.json();
  };
  const voice = async (tab, transcript, state, extra = {}) => {
    const response = await tab.request.post(origin + "/api/voice/answer/", { data: {
      transcript, demo: { session, revision: state.revision, request_id: randomUUID(), ...extra },
    } });
    assert.equal(response.status(), 200, await response.text());
    return response.json();
  };
  await page.goto(origin + "/replay/?final=" + session);
  await page.getByRole("button", { name: "Начать смену" }).click();
  return { snapshot, command, voice };
}

async function waitForState(snapshot, predicate, timeout = 10000) {
  const stop = performance.now() + timeout;
  while (performance.now() < stop) {
    const state = await snapshot();
    if (predicate(state)) return state;
    await new Promise(resolve => setTimeout(resolve, 100));
  }
  assert.fail("Replay never reached the expected snapshot");
}

test("final CSV keeps independent sources and resolves a submitted bid once", { timeout: 45000 }, async () => {
  const browser = await chromium.launch({ channel: process.env.PLAYWRIGHT_CHANNEL || undefined });
  try {
    const context = await browser.newContext();
    const page = await context.newPage();
    const { snapshot, command, voice } = await openShift(page, [
      [0, order, 500], [2, "", ""], [4, other, 999], [4, order, 200], [5, other, 100], [18, "", ""],
    ], [[0, order, 500, 480], [3, order, 350, 510]]);
    const overlap = await waitForState(snapshot, s => s.feed_ids.includes(order) && s.notification_ids.includes(order));
    assert.equal(overlap.orders[order].fare, 450);
    const notice = await waitForState(snapshot, s => s.orders[order]?.fare === 510);
    assert.deepEqual(notice.feed_ids, []);
    assert.deepEqual(notice.visible, [order]);
    const reappeared = await waitForState(snapshot, s => s.feed_ids.includes(order));
    assert.deepEqual(reappeared.feed_ids, [order]);
    assert.equal(reappeared.orders[order].pickup_m, 200);
    const latest = await waitForState(snapshot, s => s.feed_ids.includes(other));
    assert.equal(latest.orders[order].fare, 510);
    const secondTab = await context.newPage();
    const bidPrice = 510;
    const bidTerms = { value: bidPrice, order_version: latest.order_versions[order] };
    const [bid, otherBid] = await Promise.all([
      command("bid", latest, bidTerms),
      voice(secondTab, `Предложи ${bidPrice} рублей`, latest, {
        spoken_order: order, spoken_order_version: latest.order_versions[order],
        shown_notice: order, shown_notice_deadline: latest.orders[order].notification_expires_at_ms,
        displayed_order_versions: latest.order_versions,
      }),
    ]);
    for (const result of [bid, otherBid]) {
      assert.deepEqual(result.state.earnings.offer, { order, price: bidPrice });
      assert.equal(result.state.revision, latest.revision + 1);
    }
    assert.ok([bid, otherBid].some(result => result.log_details?.order_id === order && result.log_details.bid === bidPrice));
    const pickup = await waitForState(snapshot, s => s.stage === "pickup", 12000);
    assert.equal(pickup.order, order);
    const waiting = await command("arrive", pickup);
    assert.equal(waiting.state.stage, "waiting");
    const trip = await command("start", waiting.state);
    assert.equal(trip.state.stage, "trip");
    const completed = await command("finish", trip.state);
    assert.equal(completed.state.completed_fares[order], bidPrice);
    const empty = await waitForState(snapshot, s => !s.feed_ids.length && !s.notification_ids.length, 20000);
    assert.equal(empty.completed_fares[order], bidPrice);
    const close = await voice(page, "Заверши смену", empty);
    assert.equal(close.state.work_state, "ended");
  } finally {
    await browser.close();
  }
});

test("a delayed browser acceptance cannot apply to updated terms", { timeout: 30000 }, async () => {
  const browser = await chromium.launch({ channel: process.env.PLAYWRIGHT_CHANNEL || undefined });
  try {
    const page = await browser.newPage();
    const { snapshot } = await openShift(page, [[0, order, 500], [6, order, 200], [14, "", ""]]);
    await page.locator(".demo-order-card button[aria-haspopup=dialog], button.demo-order-card[aria-haspopup=dialog]")
      .or(page.locator("button[aria-haspopup=dialog]").filter({ hasText: "450 ₽" })).first().click();
    await page.route("**/api/demo/command/", async route => {
      if (route.request().postDataJSON().action === "accept") {
        await waitForState(snapshot, s => s.orders[order]?.pickup_m === 200);
      }
      await route.continue();
    });
    const reply = page.waitForResponse(r => r.url().endsWith("/api/demo/command/") &&
      r.request().postDataJSON()?.action === "accept");
    await page.getByRole("button", { name: "Принять за 450 ₽" }).click();
    const rejected = await (await reply).json();
    assert.match(rejected.answer, /Условия заказа изменились/);
    assert.equal(rejected.state.earnings.offer, null);
    assert.equal(rejected.state.stage, "offer");
    await page.getByText(rejected.answer, { exact: true }).waitFor();
  } finally {
    await browser.close();
  }
});
