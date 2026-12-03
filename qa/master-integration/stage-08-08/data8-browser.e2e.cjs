const { installSilentMicrophone } = require("./silent-microphone.cjs");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");
const { chromium } = require("playwright");

const origin = "http://localhost:3181";
const names = ["orders", "feed_snapshots", "smart_notifications", "zone_distances"];
const first = "908020000000000000000000";
const second = "908020000000000000000001";
const [clip] = require("../../../frontend/public/voice/greetings.json");

test("DATA8-28/29 import the new four-file fixture in Edge and export its session journal", {timeout: 65000}, async () => {
  const browser = await chromium.launch({channel: "msedge"});
  try {
    const page = await browser.newPage({viewport: {width: 1280, height: 900}});
    await installSilentMicrophone(page);
    await page.route("**/api/voice/synthesize/**", route => route.fulfill({
      path: path.join(__dirname, "../../../frontend/public", clip.url.slice(1)), contentType: "audio/mpeg",
    }));
    await page.goto(origin + "/replay/");
    await page.locator("#final-upload input[multiple]").setInputFiles(names.map(name =>
      path.join(__dirname, "../../dataset-acceptance/stage-08-02/fixture/final_shift", name + ".csv")));
    const upload = page.waitForResponse(response => response.request().method() === "POST" &&
      new URL(response.url()).pathname === "/api/demo/replay/final/");
    await page.getByRole("button", {name:"Подготовить смену", exact:true}).click();
    const response = await upload;
    assert.equal(response.status(), 201, await response.text());
    const {session, state: prepared} = await response.json();
    assert.equal(prepared.replay.started_at, null);
    assert.deepEqual(prepared.visible, []);
    const endpoint = origin + "/api/demo/replay/" + session + "/";
    await page.getByRole("button", {name:"Запустить смену", exact:true}).click();
    const snapshot = async () => {
      const current = await page.request.get(endpoint);
      assert.equal(current.status(), 200);
      return (await current.json()).state;
    };
    const initial = await snapshot();
    assert.ok(initial.replay.started_at);
    assert.deepEqual(initial.feed_ids, [first, second]);
    assert.equal(initial.orders[first].pickup_m, 250);
    await page.getByRole("button", {name:"Начать голосовой разговор на карте", exact:true}).click();
    await page.waitForFunction(session => Object.keys(localStorage).some(key =>
      key.startsWith("drive-demo-log-" + session + ":") &&
      JSON.parse(localStorage.getItem(key)).assistantSegments?.some(segment => segment.action === "recommend")),
      session, {timeout: 20000});
    await page.goto(origin + "/logs/?session=" + session);
    const journal = page.getByRole("button", {name:"Скачать LEDOROOB_log.csv", exact:true});
    await journal.waitFor();
    const download = page.waitForEvent("download");
    await journal.click({timeout: 22000});
    const file = await download;
    assert.equal(file.suggestedFilename(), "LEDOROOB_log.csv");
    const artifact = path.join(__dirname, "DATA8_LEDOROOB_log.csv");
    await file.saveAs(artifact);
    const contents = fs.readFileSync(artifact, "utf8");
    assert.equal(contents.split(String.fromCharCode(10))[0].trim(), "ts,speaker,order_id,action,bid,text,real_ts");
    assert.match(contents, /,assistant,9080200000000000000000[0-9][0-9],/);
    assert.ok(!contents.includes("999999"));
    await page.reload();
    const restored = await snapshot();
    assert.equal(restored.replay.started_at, initial.replay.started_at);
  } finally {
    await browser.close();
  }
});
