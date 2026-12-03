const { installSilentMicrophone } = require("./silent-microphone.cjs");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { execFileSync } = require("node:child_process");
const { test } = require("node:test");
const { chromium } = require("playwright");

const origin = "http://localhost:3181";
const container = "driveassist-shift-qa-backend-1";
const first = "908030000000000000000001";
const next = "908030000000000000000002";
const base = path.join(__dirname, "../../../qa/dataset-acceptance/stage-08-02/fixture/final_shift");
const [clip] = require("../../../frontend/public/voice/greetings.json");
const rootForLifecycle = path.join(__dirname, "../../lifecycle-acceptance/stage-08-03");
const files = [
  ...["orders", "feed_snapshots", "smart_notifications"].map(name => path.join(rootForLifecycle, "fixture", name + ".csv")),
  path.join(base, "zone_distances.csv"),
];

async function waitFor(snapshot, predicate, label, timeout = 12000) {
  const end = Date.now() + timeout;
  while (Date.now() < end) {
    const state = await snapshot();
    if (state && predicate(state)) return state;
    await new Promise(resolve => setTimeout(resolve, 120));
  }
  assert.fail(label);
}

test("browser bid, next order, rating, restart, cutoff and original CSV", {timeout: 95000}, async () => {
  const browser = await chromium.launch({channel: "msedge"});
  try {
    const page = await browser.newPage({viewport: {width: 1280, height: 900}});
    await installSilentMicrophone(page);
    await page.route("**/api/voice/synthesize/**", route => route.fulfill({
      path: path.join(__dirname, "../../../frontend/public", clip.url.slice(1)), contentType: "audio/mpeg",
    }));
    await page.goto(origin + "/replay/");
    await page.locator("#final-upload input[multiple]").setInputFiles(files);
    const prepared = page.waitForResponse(response => response.request().method() === "POST" &&
      new URL(response.url()).pathname === "/api/demo/replay/final/");
    await page.getByRole("button", {name: "Подготовить смену", exact: true}).click();
    const response = await prepared;
    assert.equal(response.status(), 201);
    const session = (await response.json()).session;
    const endpoint = origin + "/api/demo/replay/" + session + "/";
    const snapshot = async () => {
      try {
        const response = await page.request.get(endpoint);
        return response.ok() ? (await response.json()).state : null;
      } catch {
        return null;
      }
    };
    assert.equal((await snapshot()).replay.started_at, null);
    await page.getByRole("button", {name: "Запустить смену", exact: true}).click();
    await page.getByRole("button", {name: "Начать голосовой разговор на карте", exact: true}).click();
    const initial = await waitFor(snapshot, state => state.orders[first]?.pickup_m === 380, "first updated order");
    assert.equal(initial.recorded_sources.frame.orders[0].price, 450);
    await page.waitForFunction(({session, first}) => Object.keys(localStorage).some(key =>
      key.startsWith("drive-demo-log-" + session + ":") &&
      JSON.parse(localStorage.getItem(key)).assistantSegments?.some(segment =>
        segment.action === "recommend" && segment.order_id === first)), {session, first}, {timeout: 7500});
    await page.getByRole("article", {name: "Заказ · Заказ №" + first, exact: true}).getByRole("button").click();
    await page.getByRole("button", {name: "Ввести свою сумму", exact: true}).click();
    await page.getByRole("textbox", {name: "Ваша цена в рублях", exact: true}).fill("470");
    await page.getByRole("button", {name: "Предложить", exact: true}).click();
    const pickup = await waitFor(snapshot, state => state.stage === "pickup" && state.order === first, "first pickup");
    assert.equal(pickup.price, 470);
    await page.getByRole("button", {name: "Я на месте", exact: true}).click();
    await page.getByRole("button", {name: "Начать поездку", exact: true}).click();
    const nextCard = page.getByRole("dialog", {name: "Новый заказ", exact: true});
    await nextCard.getByRole("button", {name: "Принять за 530 ₽", exact: true}).click();
    const confirmed = await waitFor(snapshot, state => state.earnings.offer?.confirmed === true, "next order confirmed");
    assert.equal(confirmed.earnings.offer.order, next);
    assert.deepEqual([confirmed.stage, confirmed.order, confirmed.price], ["trip", first, 470]);
    await page.getByRole("button", {name: "Завершить поездку", exact: true}).click();
    await page.getByRole("dialog", {name: "Вы выполнили заказ?"}).getByRole("button", {name: "Да", exact: true}).click();
    const rating = page.getByRole("dialog", {name: "Оцените заказ"});
    await rating.getByRole("button", {name: "5 из 5", exact: true}).click();
    const promoted = await waitFor(snapshot, state => state.stage === "pickup" && state.order === next, "next pickup after rating");
    assert.equal(promoted.price, 530);
    assert.deepEqual(promoted.completed_fares, {[first]: 470});
    assert.equal(promoted.ratings[first], 5);
    await page.context().setOffline(true);
    await new Promise(resolve => setTimeout(resolve, 2200));
    await page.context().setOffline(false);
    await page.reload();
    const recovered = await waitFor(snapshot, state => state.order === next, "session recovered after network loss");
    assert.equal(recovered.replay.started_at, initial.replay.started_at);
    assert.ok(recovered.snapshot_at_ms - promoted.snapshot_at_ms >= 2000);
    execFileSync("docker", ["restart", container], {timeout: 25000});
    const restarted = await waitFor(snapshot, state => state.order === next, "session recovered after backend restart", 26000);
    assert.equal(restarted.replay.started_at, initial.replay.started_at);
    assert.deepEqual(restarted.completed_fares, promoted.completed_fares);
    const proof = execFileSync("docker", ["exec", "-i", container, "python", "-", session], {
      input: fs.readFileSync(path.join(__dirname, "advance-browser-clock.py")), encoding: "utf8", timeout: 10000,
    });
    const cutoff = await waitFor(snapshot, state => state.replay_ended, "competition cutoff");
    assert.deepEqual(cutoff.visible, []);
    assert.deepEqual([cutoff.stage, cutoff.order], ["pickup", next]);
    await page.goto(origin + "/logs/?session=" + session);
    const journal = page.getByRole("button", {name: "Скачать LEDOROOB_log.csv", exact: true});
    const download = page.waitForEvent("download");
    await journal.click({timeout: 15000});
    const file = await download;
    assert.equal(file.suggestedFilename(), "LEDOROOB_log.csv");
    const artifact = path.join(__dirname, "LEDOROOB_log.csv");
    await file.saveAs(artifact);
    const csv = fs.readFileSync(artifact, "utf8");
    assert.equal(csv.split(String.fromCharCode(10))[0].trim(), "ts,speaker,order_id,action,bid,text,real_ts");
    assert.ok(csv.includes(first), csv);
    fs.writeFileSync(path.join(__dirname, "browser-state.json"),
      JSON.stringify({session, initial_start: initial.replay.started_at, restarted_start: restarted.replay.started_at,
        before_cutoff: JSON.parse(proof), cutoff: cutoff.replay_ended, balances: cutoff.completed_fares}, null, 2));
  } finally {
    await browser.close();
  }
});
