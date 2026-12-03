const assert = require("node:assert/strict");
const { test } = require("node:test");
const { chromium } = require("playwright");
const { readFileSync } = require("node:fs");
const path = require("node:path");
const ts = require("typescript");
const greetings = require("../public/voice/greetings.json");

const origin = process.env.SHIFT_E2E_ORIGIN || "http://localhost:3181";
assert.ok(["localhost", "127.0.0.1"].includes(new URL(origin).hostname));

test("replay clock survives skew, delayed polling and reload", { timeout: 35000 }, async () => {
  const browser = await chromium.launch({ channel: process.env.PLAYWRIGHT_CHANNEL || undefined });
  try {
    const page = await browser.newPage({ viewport: { width: 390, height: 844 } });
    await page.addInitScript(() => {
      const localNow = Date.now;
      window.testClockSkew = 600_000;
      Date.now = () => localNow() + window.testClockSkew;
    });
    await page.route("**/api/demo/replay/**", async route => {
      if (route.request().method() === "GET") await new Promise(resolve => setTimeout(resolve, 220));
      try { await route.continue(); } catch { /* Reload may cancel a request. */ }
    });
    const response = page.waitForResponse(item => item.request().method() === "POST" &&
      new URL(item.url()).pathname === "/api/demo/replay/");
    await page.goto(`${origin}/replay/?shift=70736`);
    const opened = await response;
    assert.ok(opened.ok());
    const snapshot = (await opened.json()).state;
    assert.equal(typeof snapshot.replay.started_at, "number");
    const display = page.locator(".case-playbar .case-clock strong");
    const originTime = Date.parse(snapshot.replay.start.replace(" ", "T") + "Z");
    const elapsed = async () => Date.parse(snapshot.replay.start.slice(0, 10) + "T" + await display.innerText() + "Z") - originTime;
    assert.ok(await elapsed() >= 0 && await elapsed() < 5000);
    await page.evaluate(() => { window.testClockSkew = -3_600_000; });
    await page.waitForFunction(({ originTime, date }) => {
      const displayed = document.querySelector(".case-playbar .case-clock strong")?.textContent;
      const delta = Date.parse(date + "T" + displayed + "Z") - originTime;
      return delta >= 1000 && delta < 6500;
    }, { originTime, date: snapshot.replay.start.slice(0, 10) }, { timeout: 6500 });
    const reopened = page.waitForResponse(item => item.request().method() === "POST" &&
      new URL(item.url()).pathname === "/api/demo/replay/");
    await page.reload();
    const newState = (await (await reopened).json()).state;
    assert.ok(newState.replay.started_at >= snapshot.replay.started_at);
    await display.waitFor();
    assert.ok(await elapsed() >= 0 && await elapsed() < 5000);
  } finally {
    await browser.close();
  }
});

test("local audio starts the reply once and two tabs export the same journal", { timeout: 60000 }, async () => {
  const browser = await chromium.launch({ channel: process.env.PLAYWRIGHT_CHANNEL || undefined,
    args: ["--autoplay-policy=no-user-gesture-required"] });
  const source = file => ts.transpileModule(readFileSync(path.join(__dirname, "../app", file), "utf8"), {
    compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 },
  }).outputText;
  try {
    const context = await browser.newContext();
    const first = await context.newPage();
    const second = await context.newPage();
    const clip = greetings[0].url;
    await first.route("**/api/voice/synthesize/", route => route.fulfill({
      path: path.join(__dirname, "../public", clip.slice(1)), contentType: "audio/mpeg",
    }));
    await Promise.all([first.goto(origin + "/logs"), second.goto(origin + "/logs")]);
    const session = { session: "a06fd291-3892-45c5-9186-109dd7449793", start: "2025-12-01 23:59:58",
      end: "2025-12-02 00:01:00", started_at: Date.now() / 1000 };
    const logSource = source("demo-log.ts");
    const played = first.evaluate(async ({ logSource, player, session, clip, origin }) => {
      const log = await import(URL.createObjectURL(new Blob([logSource], { type: "text/javascript" })));
      const { playSpeech } = await import(URL.createObjectURL(new Blob([player], { type: "text/javascript" })));
      log.startDemoLog(session);
      const end = performance.timeOrigin + performance.now();
      const turn = log.createLogEntry("first", end);
      turn.command("Проверка аудиометки");
      const audio = new Audio();
      let nativeStart = 0;
      let validatedAt = 0;
      audio.addEventListener("playing", () => { nativeStart = performance.timeOrigin + performance.now(); }, { once: true });
      let starts = 0;
      await playSpeech(audio, origin, "Локальная реплика", new AbortController(), undefined, () => {
        starts++;
        turn.spoken("Локальная реплика");
      }, clip, async () => {
        validatedAt = performance.timeOrigin + performance.now();
        return true;
      });
      await playSpeech(audio, origin, "Просроченная реплика", new AbortController(), undefined, () => { starts++; },
        clip, async () => false);
      let dynamicStarts = 0;
      const dynamic = new Audio();
      await playSpeech(dynamic, origin, "Динамическая реплика", new AbortController(),
        undefined, () => { dynamicStarts++; });
      const saved = log.readDemoLog().entries.find(entry => entry.id === "first");
      return { starts, dynamicStarts, nativeStart, validatedAt, driver: saved.driver.real, assistant: saved.assistant.real,
        mediaSource: typeof MediaSource !== "undefined" && MediaSource.isTypeSupported("audio/mpeg") };
    }, { logSource, player: source("play-speech.ts"), session, clip, origin });
    const independent = second.evaluate(async ({ logSource, session }) => {
      const log = await import(URL.createObjectURL(new Blob([logSource], { type: "text/javascript" })));
      log.startDemoLog(session);
      log.createLogEntry("auto", undefined, { action: "recommend", order_id: "984123", bid: 500 })
        .spoken("Тестовая запись автосовета");
    }, { logSource, session });
    const [measurement] = await Promise.all([played, independent]);
    assert.equal(measurement.starts, 1);
    assert.equal(measurement.dynamicStarts, 1);
    assert.ok(measurement.nativeStart >= measurement.driver);
    assert.ok(measurement.nativeStart >= measurement.validatedAt);
    assert.ok(Math.abs(measurement.assistant - measurement.nativeStart) < 50);
    console.log(`Browser validation to playing: ${Math.round(measurement.nativeStart - measurement.validatedAt)} ms. Journal timestamp delta: ${Math.round(measurement.assistant - measurement.nativeStart)} ms. MediaSource MP3: ${measurement.mediaSource}`);
    for (const page of [first, second]) {
      const csv = await page.evaluate(async logSource => {
        const log = await import(URL.createObjectURL(new Blob([logSource], { type: "text/javascript" })));
        return log.logCsv(log.readDemoLog());
      }, logSource);
      assert.match(csv, /^ts,speaker,order_id,action,bid,text,real_ts\r?\n/);
      assert.equal(csv.trimEnd().split(/\r?\n/).length, 4);
      assert.match(csv, /recommend,500,Тестовая запись/);
    }
  } finally {
    await browser.close();
  }
});
