const { installSilentMicrophone } = require("./silent-microphone.cjs");
const fs = require("node:fs");
const path = require("node:path");
const assert = require("node:assert/strict");
const { createHash } = require("node:crypto");
const { test } = require("node:test");
const { chromium } = require("playwright");
const root = path.join(__dirname, "../../../");
const origin = "http://localhost:3181";
const [clip] = require("../../../frontend/public/voice/greetings.json");
const digest = value => createHash("sha256").update(value).digest("hex");

test("barge-in after the completed price omits the held continuation", {timeout: 45000}, async () => {
  const browser = await chromium.launch({channel: "msedge"});
  const out = path.join(__dirname, "between-segments");
  fs.mkdirSync(out, {recursive: true});
  let unblock;
  const gate = new Promise(resolve => { unblock = resolve; });
  try {
    const page = await browser.newPage({viewport: {width: 390, height: 844}});
    const fileNames = ["orders", "feed_snapshots", "smart_notifications", "zone_distances"];
    const fixtures = Object.fromEntries(fileNames.map(name => {
      const file = name + ".csv";
      const directory = name === "zone_distances" ? "qa/dataset-acceptance/stage-08-02/fixture/final_shift" :
        "qa/scoring-acceptance/stage-08-04/fixture";
      return [name, {name:file, mimeType:"text/csv", buffer:fs.readFileSync(path.join(root, directory, file))}];
    }));
    const response = await page.request.post(origin + "/api/demo/replay/final/", {multipart: fixtures});
    assert.equal(response.status(), 201);
    const {session} = await response.json();
    await page.addInitScript(() => {
      navigator.mediaDevices.getUserMedia = async constraints => {
        if (constraints.audio?.channelCount === 1) throw new DOMException("Wake test is separate", "NotAllowedError");
        const context = window.journalQaContext ??= new AudioContext();
        await context.resume();
        const tone = context.createOscillator(), gain = context.createGain();
        const output = context.createMediaStreamDestination();
        gain.gain.value = 0;
        tone.connect(gain).connect(output);
        tone.start();
        window.journalQaGain = gain.gain;
        return output.stream;
      };
    });
    let continuation = "";
    let tails = 0;
    await page.route("**/api/voice/synthesize/**", async route => {
      const text = route.request().postDataJSON().text;
      if (/^Из зоны/u.test(text) && ++tails === 2) {
        continuation = text;
        await gate;
        return route.abort().catch(() => {});
      }
      await route.fulfill({path:path.join(root, "frontend/public", clip.url.slice(1)), contentType:"audio/mpeg"});
    });
    const transcript = "А далеко ехать?";
    await page.route("**/api/voice/transcribe/**", route => route.fulfill({
      json: {transcript, model: "fixture", stt_latency_ms: 0},
    }));
    await page.goto(origin + "/replay/?final=" + session);
    await page.getByRole("button", {name: "Запустить смену", exact:true}).click();
    await page.getByRole("button", { name: "Начать голосовой разговор на карте", exact: true }).click();
    const prefix = "drive-demo-log-" + session;
    await page.waitForFunction(prefix => Object.keys(localStorage).filter(key => key.startsWith(prefix + ":") &&
      JSON.parse(localStorage.getItem(key)).assistantSegments?.some(segment =>
        segment.action === "recommend" && segment.text.includes("500 рублей"))).length === 2,
      prefix, {timeout: 24000});
    assert.ok(continuation, "continuation was requested before first segment finished");
    const voice = page.waitForRequest(request => request.url().endsWith("/api/voice/answer/") &&
      request.postDataJSON()?.transcript === transcript, {timeout: 12000});
    void voice.catch(() => {});
    await page.evaluate(() => {
      const now = window.journalQaContext.currentTime;
      window.journalQaGain.setValueAtTime(.4, now);
      window.journalQaGain.setValueAtTime(0, now + .65);
    });
    await voice;
    unblock();
    const state = (await (await page.request.get(origin + "/api/demo/replay/" + session + "/")).json()).state;
    await page.goto(origin + "/logs/?session=" + session);
    const pending = page.waitForEvent("download", {timeout: 5000});
    await page.getByRole("button", {name: "Скачать LEDOROOB_log.csv", exact:true}).click();
    const file = await pending;
    assert.equal(file.suggestedFilename(), "LEDOROOB_log.csv");
    const original = path.join(out, "LEDOROOB_log.csv");
    await file.saveAs(original);
    const bytes = fs.readFileSync(original);
    const csv = bytes.toString("utf8");
    assert.match(csv, /,assistant,190840000000,recommend,500,Пассажир предлагает 500 рублей\./u);
    assert.equal(csv.split(continuation).length - 1, 1, "only the first fully played continuation is exported");
    const { start, end } = state.replay;
    fs.writeFileSync(path.join(out, "run-manifest.json"), JSON.stringify({
      origin:"synthetic_fixture", run_type:"synthetic", session_id:session, run_id:session,
      app_version:process.env.QA_LOG_APP_VERSION, shift_start:start, shift_end:end,
      real_start:new Date(state.replay.started_at * 1000).toISOString().slice(0, -1),
      package_sha256:Object.fromEntries(Object.values(fixtures).map(file => [file.name, digest(file.buffer)])),
      log_sha256:digest(bytes), providers:{stt:"fixture", tts:"fixture MP3", llm:"disabled"},
    }, null, 2) + "\n");
  } finally {
    unblock();
    await browser.close();
  }
});

test("failed TTS before playback leaves no recommendation text in the journal", {timeout: 30000}, async () => {
  const browser = await chromium.launch({channel: "msedge"});
  try {
    const page = await browser.newPage({viewport: {width: 390, height: 844}});
    await installSilentMicrophone(page);
    const fileNames = ["orders", "feed_snapshots", "smart_notifications", "zone_distances"];
    const fixtures = Object.fromEntries(fileNames.map(name => {
      const file = name + ".csv";
      const directory = name === "zone_distances" ? "qa/dataset-acceptance/stage-08-02/fixture/final_shift" :
        "qa/scoring-acceptance/stage-08-04/fixture";
      return [name, {name:file, mimeType:"text/csv", buffer:fs.readFileSync(path.join(root, directory, file))}];
    }));
    const response = await page.request.post(origin + "/api/demo/replay/final/", {multipart: fixtures});
    assert.equal(response.status(), 201);
    const {session} = await response.json();
    await page.route("**/api/demo/recommendation/", async route => {
      const response = await route.fetch();
      if (response.status() === 200 && !route.request().postDataJSON()?.candidate) {
        const { price_audio_url, ...proposal } = await response.json();
        await route.fulfill({ response, json: proposal });
      } else {
        await route.fulfill({ response });
      }
    });
    await page.route("**/api/voice/synthesize/**", route => route.fulfill({status: 503}));
    const failure = page.waitForResponse(item =>
      item.url().includes("/api/voice/synthesize/") && item.status() === 503 && /500 рублей/u.test(item.request().postDataJSON()?.text ?? ""), {timeout: 12000});
    const acks = [];
    page.on("request", item => {
      if (item.url().endsWith("/api/demo/recommendation/") && item.postDataJSON()?.audio_started) acks.push(item.url());
    });
    await page.goto(origin + "/replay/?final=" + session);
    await page.getByRole("button", {name: "Запустить смену", exact:true}).click();
    await page.getByRole("button", { name: "Начать голосовой разговор на карте", exact: true }).click();
    await failure;
    const prefix = "drive-demo-log-" + session;
    await page.goto(origin + "/logs/?session=" + session);
    await page.getByRole("heading", {name:"Журнал этой смены"}).waitFor();
    assert.deepEqual(acks, []);
    const segments = await page.evaluate(prefix => Object.keys(localStorage)
      .filter(key => key.startsWith(prefix + ":"))
      .flatMap(key => JSON.parse(localStorage.getItem(key)).assistantSegments ?? []), prefix);
    assert.deepEqual(segments, []);
    fs.writeFileSync(path.join(__dirname, "tts-failure.json"),
      JSON.stringify({session, mock_tts:503, audio_acknowledgements:acks.length,
        recorded_segments:segments.length}, null, 2) + "\n");
  } finally {
    await browser.close();
  }
});
