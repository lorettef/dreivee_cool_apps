const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { chromium } = require("playwright");
const { test } = require("node:test");
const { setTimeout: delay } = require("node:timers/promises");
const [clip] = require("../../../frontend/public/voice/greetings.json");
const origin = "http://localhost:3181";
const root = path.join(__dirname, "../../../");

test("trip, rating, gratitude, explicit silence and resume in the uploaded shift", { timeout: 155000 }, async () => {
  const browser = await chromium.launch({ channel: "msedge" });
  const trace = { actions: [], http: [], audio: [], errors: [] };
  let transcript = "";
  try {
    const page = await browser.newPage({ viewport: { width: 1280, height: 900 } });
    page.on("pageerror", error => trace.errors.push(error.message));
    const inflight = new Set();
    trace.httpPeakConcurrent = 0;
    page.on("request", request => {
      const url = new URL(request.url());
      if (url.origin !== origin || !url.pathname.startsWith("/api/")) return;
      inflight.add(request);
      trace.httpPeakConcurrent = Math.max(trace.httpPeakConcurrent, inflight.size);
    });
    page.on("requestfinished", request => inflight.delete(request));
    page.on("requestfailed", request => inflight.delete(request));
    page.on("response", response => {
      const url = new URL(response.url());
      if (url.origin !== origin || !url.pathname.startsWith("/api/")) return;
      const request = response.request();
      trace.http.push({ path: url.pathname.replace(/[a-f0-9-]{36}/g, "{session}"), method: request.method(),
        status: response.status(), ms: (request.timing().responseStart - request.timing().requestStart) });
    });
    await page.exposeBinding("sceneAudio", (_, event) => trace.audio.push(event));
    await page.addInitScript(() => {
      const AudioPlayer = window.Audio;
      let audioSequence = 0;
      window.Audio = class extends AudioPlayer {
        constructor(...args) {
          super(...args);
          const player = ++audioSequence;
          for (const event of ["playing", "pause", "ended"]) {
            this.addEventListener(event, () => window.sceneAudio({ event, player, at: Date.now() }));
          }
        }
      };
      navigator.mediaDevices.getUserMedia = async constraints => {
        if (constraints.audio?.channelCount === 1) throw new DOMException("Wake test is separate", "NotAllowedError");
        const audio = window.sceneContext ??= new AudioContext();
        await audio.resume();
        const oscillator = audio.createOscillator(), gain = audio.createGain();
        const out = audio.createMediaStreamDestination();
        gain.gain.value = 0;
        oscillator.connect(gain).connect(out);
        oscillator.start();
        window.sceneGain = gain.gain;
        return out.stream;
      };
    });
    await page.route("**/api/voice/synthesize/**", route => route.fulfill({
      path: path.join(root, "frontend/public", clip.url.slice(1)), contentType: "audio/mpeg",
    }));
    await page.route("**/api/voice/transcribe/**", route => route.fulfill({
      json: { transcript, model: "fixture", stt_latency_ms: 0 },
    }));
    await page.goto(origin + "/replay/");
    await page.locator("#final-upload input[multiple]").setInputFiles(
      ["feed_snapshots", "orders", "smart_notifications", "zone_distances"].map(name =>
        path.join(__dirname, "../stage-08-08/fixture", name + ".csv")));
    const uploaded = page.waitForResponse(item => item.request().method() === "POST" &&
      new URL(item.url()).pathname === "/api/demo/replay/final/");
    await page.getByRole("button", { name: "Подготовить смену", exact: true }).click();
    const response = await uploaded;
    assert.equal(response.status(), 201, await response.text());
    trace.session = (await response.json()).session;
    const endpoint = origin + "/api/demo/replay/" + trace.session + "/";
    const snapshot = async () => {
      const found = await page.request.get(endpoint);
      assert.equal(found.status(), 200);
      return (await found.json()).state;
    };
    async function until(sample, matches, timeout = 10000) {
      const limit = Date.now() + timeout;
      do {
        const value = await sample();
        if (matches(value)) return value;
        await delay(200);
      } while (Date.now() < limit);
      throw new Error("Expected state not reached: " + JSON.stringify(await sample()));
    }
    const logRows = () => page.evaluate(session => {
      const prefix = "drive-demo-log-" + session + ":";
      return Object.keys(localStorage).filter(key => key.startsWith(prefix)).flatMap(key =>
        JSON.parse(localStorage.getItem(key)).assistantSegments ?? []);
    }, trace.session);
    await page.getByRole("button", { name: "Начать смену", exact: true }).click();
    await page.getByRole("button", { name: "Начать голосовой разговор на карте", exact: true }).click();
    const initial = await until(snapshot, state => Boolean(state.replay.started_at));
    trace.start = initial.replay.started_at;
    const listening = page.locator('.assistant-entry [data-avatar-state="listening"]');
    const transition = async (text, check, waitForSpeech = true) => {
      await listening.waitFor({ timeout: 12000 });
      const entry = { text, before: await snapshot(), at: Date.now() };
      trace.actions.push(entry);
      transcript = text;
      await page.evaluate(() => {
        const time = window.sceneContext.currentTime;
        window.sceneGain.setValueAtTime(.4, time);
        window.sceneGain.setValueAtTime(0, time + .65);
      });
      if (check) entry.after = await until(snapshot, check);
      if (waitForSpeech) await listening.waitFor({ timeout: 12000 });
      return entry.after;
    };
    const first = await until(logRows, rows => rows.some(row => row.action === "recommend"));
    trace.initialAdvice = first.find(row => row.action === "recommend").order_id;
    await transition("Сколько ехать до пассажира", null);
    await until(logRows, rows => rows.some(row => row.order_id === trace.initialAdvice && /Подача займёт/.test(row.text)));
    await transition("Бери", s => s.earnings.offer?.order === trace.initialAdvice);
    await until(snapshot, s => s.stage === "pickup" && s.order === trace.initialAdvice);
    await transition("Я на месте", s => s.stage === "waiting");
    await transition("Поехали", s => s.stage === "trip");
    await transition("Мы на месте", s => s.trip_prompt === "finish");
    await transition("Нет", s => s.stage === "trip" && !s.trip_prompt);
    await transition("Мы на месте", s => s.trip_prompt === "finish");
    await transition("Да", s => s.stage === "completed" && s.order === trace.initialAdvice);
    const rated = await transition("5 звёзд", s => s.stage === "offer" && s.ratings[trace.initialAdvice] === 5);
    assert.deepEqual(rated.completed_fares, { [trace.initialAdvice]: 480 });
    await transition("Спасибо", s => s.revision > rated.revision && s.stage === "offer");
    await until(logRows, rows => rows.some(row => /Пожалуйста/.test(row.text)));
    const next = await until(logRows, rows => rows.find(row => row.action === "recommend" && row.order_id !== trace.initialAdvice), 52000);
    trace.nextAdvice = next.find(row => row.action === "recommend" && row.order_id !== trace.initialAdvice).order_id;
    await transition("Помолчи", null, false);
    await page.getByRole("button", { name: "Начать голосовой разговор на карте", exact: true }).waitFor();
    const before = trace.http.filter(item => item.path === "/api/demo/recommendation/").length;
    await delay(4500);
    assert.equal(trace.http.filter(item => item.path === "/api/demo/recommendation/").length, before);
    trace.quiet = true;
    await page.getByRole("button", { name: "Начать голосовой разговор на карте", exact: true }).click();
    await listening.waitFor();
    const resumed = await snapshot();
    await transition("Сколько я заработал", s => s.revision > resumed.revision && s.stage === "offer");
    trace.resumed = true;
    await page.goto(origin + "/logs/?session=" + trace.session);
    const downloading = page.waitForEvent("download");
    await page.getByRole("button", { name: "Скачать LEDOROOB_log.csv", exact: true }).click();
    const download = await downloading;
    assert.equal(download.suggestedFilename(), "LEDOROOB_log.csv");
    const out = path.join(__dirname, "scenario");
    fs.mkdirSync(out, { recursive: true });
    const file = path.join(out, "LEDOROOB_log.csv");
    await download.saveAs(file);
    const csv = fs.readFileSync(file, "utf8");
    assert.match(csv, /ts,speaker,order_id,action,bid,text,real_ts/);
    assert.match(csv, new RegExp(trace.initialAdvice + ",info,,Оценка сохранена"));
    assert.deepEqual(trace.errors, []);
    const playback = new Set();
    trace.peakPlaying = 0;
    for (const { event, player } of trace.audio) {
      if (event === "playing") playback.add(player);
      else playback.delete(player);
      trace.peakPlaying = Math.max(trace.peakPlaying, playback.size);
    }
    assert.equal(trace.peakPlaying, 1);
    await until(async () => inflight.size, size => size === 0, 4000);
    trace.pendingHttpAfterExport = inflight.size;
  } finally {
    fs.writeFileSync(path.join(__dirname, "trace.json"), JSON.stringify(trace, null, 2) + "\n");
    await browser.close();
  }
});
