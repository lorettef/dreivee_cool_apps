const fs = require("node:fs");
const path = require("node:path");
const assert = require("node:assert/strict");
const { chromium } = require("playwright");
const { test } = require("node:test");
const origin = "http://localhost:3181";
const [clip] = require("../../../frontend/public/voice/greetings.json");

test("separates archival relocation state from browser speech delivery", {timeout: 30000}, async () => {
  const browser = await chromium.launch({channel: "msedge"});
  const trace = {speech: [], commands: []};
  try {
    const page = await browser.newPage({viewport: {width: 360, height: 800}});
    await page.route("**/api/voice/synthesize/**", route => {
      trace.speech.push(route.request().postDataJSON().text);
      return route.fulfill({ contentType: "audio/mpeg",
        path: path.join(__dirname, "../../../frontend/public", clip.url.slice(1)) });
    });
    const opening = page.waitForResponse(item => item.request().method() === "POST" &&
      new URL(item.url()).pathname === "/api/demo/replay/");
    await page.goto(origin + "/replay/?shift=65266");
    const opened = await (await opening).json();
    const card = page.getByRole("article", {name: "Заказ · Заказ №54077", exact: true});
    await card.getByRole("button").click();
    await page.getByRole("dialog").getByRole("button", {name: /^Принять за/}).click();
    const button = name => page.getByRole("button", {name, exact: true});
    await button("Я на месте").click();
    await button("Начать поездку").click();
    await button("Завершить поездку").click();
    await page.getByRole("dialog", {name: "Вы выполнили заказ?"}).getByRole("button", {name: "Да", exact: true}).click();
    const rated = page.waitForResponse(item => new URL(item.url()).pathname === "/api/demo/command/" &&
      item.request().postDataJSON()?.action === "skip_rating");
    await page.getByRole("dialog", {name: "Оцените заказ"}).getByRole("button", {name: "Пропустить"}).click();
    const rating = await rated;
    trace.rated = (await rating.json()).state;
    assert.equal(trace.rated.stage, "offer");
    const status = page.getByRole("switch", {name: "Уведомления о новых заказах"});
    await status.click();
    await page.waitForFunction(() => document.querySelector(".demo-driver-status")?.getAttribute("aria-checked") === "true");
    await page.getByRole("button", {name: "Настройки", exact: true}).click();
    await page.getByRole("checkbox", {name: "Голосовые советы между разговорами"}).check();
    await page.getByRole("dialog").getByRole("button", {name: "Закрыть"}).click();
    await page.waitForTimeout(3300);
    trace.browser = await page.evaluate(() => {
      const area = document.querySelector(".ride-workspace");
      const workspace = document.querySelector(".demo-workspace");
      function fiber(node) {
        return node?.[Object.keys(node).find(key => key.startsWith("__reactFiber"))];
      }
      function rideState(instance) {
        for (let cursor = instance; cursor; cursor = cursor.return) {
          for (const candidate of [cursor, cursor.alternate]) {
            const ride = candidate?.memoizedProps?.ride;
            if (ride) return { relocation: ride.relocation, workState: ride.workState, breakDue: ride.breakDue,
              replayEnded: ride.replayEnded, stage: ride.stage };
          }
        }
      }
      const parent = fiber(workspace)?.return;
      function booleanHooks(instance) {
        const flags = [];
        for (let hook = instance?.memoizedState, i = 0; hook; hook = hook.next, i++) {
          if (typeof hook.memoizedState === "boolean") flags.push([i, hook.memoizedState]);
        }
        return flags;
      }
      return {ready: area?.hasAttribute("data-advice-ready"), rects: area?.getClientRects().length,
        hidden: document.hidden, ride: rideState(fiber(area)), flags: booleanHooks(parent),
        alternateFlags: booleanHooks(parent?.alternate),
        openDialogs: Array.from(document.querySelectorAll('[role="dialog"]'), d => d.getAttribute("aria-label"))};
    });
    trace.snapshot = (await (await page.request.get(origin + "/api/demo/replay/" + opened.session + "/")).json()).state;
    assert.match(trace.rated.zone_advice?.speech ?? "", /Рекомендую зону 12/u);
    assert.ok(trace.speech.some(text => text.includes("Рекомендую зону 12")), "archival advice was not synthesized by browser");
  } finally {
    fs.writeFileSync(path.join(__dirname, "relocation-diagnostic.json"), JSON.stringify(trace, null, 2)+"\n");
    await browser.close();
  }
});
