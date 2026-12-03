const assert = require("node:assert/strict");
const { writeFileSync, readFileSync } = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");
const { chromium } = require("playwright");
const ts = require("typescript");
const greetings = require("../public/voice/greetings.json");

const origin = process.env.SHIFT_E2E_ORIGIN || "http://localhost:3181";
assert.ok(["localhost", "127.0.0.1"].includes(new URL(origin).hostname));
const out = process.env.VOICE_QA_ARTIFACT_DIR || path.join(__dirname, "../../qa/voice-acceptance");

async function experimentWindow(page, windowMs) {
  assert.ok([1000, 900, 800, 700, 600].includes(windowMs));
  const expression = /(silenceMs:\w+=>[^,{}]{1,100}\?700:)(?:1e3|1000)(?=})/g;
  let matches = 0;
  await page.route(new URL("/_next/static/chunks/**/*.js", origin).href, async route => {
    const response = await route.fetch();
    const body = (await response.text()).replace(expression, (_, prefix) => {
      matches++;
      return prefix + windowMs;
    });
    const headers = { ...response.headers() };
    delete headers["content-encoding"];
    delete headers["content-length"];
    await route.fulfill({ status: response.status(), headers, body });
  });
  return () => assert.equal(matches, 1, "The experimental browser must patch exactly one endpoint expression");
}

function trace(page) {
  if (!process.env.VOICE_ACCEPTANCE_DEBUG) return;
  page.on("pageerror", error => console.log("page error", error.message));
  page.on("console", message => { if (message.type() === "error") console.log("browser", message.text()); });
  page.on("response", response => {
    if (/\/api\/voice\/|wake-capture/.test(response.url())) console.log("response", response.status(), response.url());
  });
}

test("mocked wake word activates the conversation microphone", { timeout: 35000 }, async () => {
  const browser = await chromium.launch({ channel: process.env.PLAYWRIGHT_CHANNEL || undefined,
    args: ["--autoplay-policy=no-user-gesture-required"] });
  try {
    const page = await browser.newPage({ viewport: { width: 390, height: 844 } });
    trace(page);
    await page.addInitScript(() => {
      window.wakeTracks = [];
      window.conversationTracks = [];
      const NativeContext = window.AudioContext;
      window.AudioContext = class extends NativeContext {
        constructor(options) {
          super(options);
          if (options?.sampleRate === 16000) window.wakeContext = this;
        }
        resume() { return this === window.wakeContext ? Promise.resolve() : super.resume(); }
        get audioWorklet() { return { addModule: async () => {} }; }
      };
      window.AudioWorkletNode = class extends GainNode {
        constructor(context) {
          super(context);
          this.port = { onmessage: null, close() {} };
          window.wakePort = this.port;
        }
      };
      navigator.mediaDevices.getUserMedia = async constraints => {
        const wake = constraints.audio?.channelCount === 1;
        const context = wake ? window.wakeContext : new AudioContext();
        const destination = context.createMediaStreamDestination();
        const tracks = wake ? window.wakeTracks : window.conversationTracks;
        tracks.push(...destination.stream.getAudioTracks());
        return destination.stream;
      };
    });
    let tokens = 0;
    await page.route("http://localhost/**", async route => {
      const request = new URL(route.request().url());
      if (request.pathname === "/api/voice/wake-token/") {
        tokens++;
        return route.fulfill({ json: { token: "fixture-token", ws_url: "ws://localhost/mock-wake" } });
      }
      return route.fulfill({ response: await route.fetch({ url: origin + request.pathname + request.search }) });
    });
    let authenticated = false;
    let sentBinary = false;
    await page.routeWebSocket("ws://localhost/mock-wake", socket => {
      socket.onMessage(message => {
        if (typeof message !== "string") {
          sentBinary = true;
          return;
        }
        const request = JSON.parse(message);
        if (request.type === "auth") {
          authenticated = request.token === "fixture-token";
          socket.send(JSON.stringify({ type: "ready" }));
        } else if (request.type === "speech.end") {
          socket.send(JSON.stringify({ type: "wake.detected", segment_id: request.segment_id }));
        }
      });
    });
    await page.goto("http://localhost/#demo", { waitUntil: "domcontentloaded" });
    const microphone = page.getByRole("button", { name: "Микрофон", exact: true });
    await microphone.waitFor();
    assert.equal(await microphone.getAttribute("aria-pressed"), "false");
    assert.equal(await page.evaluate(() => window.wakeTracks.length), 0);
    await microphone.click();
    if (process.env.VOICE_ACCEPTANCE_DEBUG) {
      await page.waitForTimeout(500);
      console.log(await page.evaluate(() => ({
        wake: window.wakeTracks.map(track => track.readyState), controls: document.querySelector(".map-controls")?.innerText,
      })));
    }
    await page.waitForFunction(() => typeof window.wakePort?.onmessage === "function", null, { timeout: 8000 });
    await page.evaluate(() => {
      for (let i = 0; i < 40; i++) window.wakePort.onmessage({ data: new Int16Array(320).fill(1000) });
      for (let i = 0; i < 24; i++) window.wakePort.onmessage({ data: new Int16Array(320) });
    });
    await page.getByRole("button", { name: "Завершить голосовой разговор", exact: true }).waitFor();
    await page.waitForFunction(() => window.conversationTracks.length === 1 &&
      window.wakeTracks.every(track => track.readyState === "ended"));
    assert.equal(tokens, 1);
    assert.ok(authenticated);
    assert.ok(sentBinary);
    await page.reload();
    await microphone.waitFor();
    assert.equal(await microphone.getAttribute("aria-pressed"), "false");
    assert.equal(await page.evaluate(() => window.wakeTracks.length), 0);
    assert.equal(await page.getByRole("button", { name: "Завершить голосовой разговор", exact: true }).count(), 0);
    await microphone.click();
    await page.waitForFunction(() => window.wakeTracks.length > 0);
  } finally {
    await browser.close();
  }
});

test("synthetic microphone, mock STT, real Fast Path and native audio", { timeout: 60000 }, async () => {
  const browser = await chromium.launch({ channel: process.env.PLAYWRIGHT_CHANNEL || undefined });
  try {
    const page = await browser.newPage({ viewport: { width: 390, height: 844 } });
    trace(page);
    const verifyWindow = process.env.VOICE_QA_SILENCE_MS ?
      await experimentWindow(page, Number(process.env.VOICE_QA_SILENCE_MS)) : undefined;
    await page.addInitScript(() => {
      const fetchImpl = window.fetch.bind(window);
      window.acceptanceReplies = {};
      window.fetch = async (input, init) => {
        const response = await fetchImpl(input, init);
        if (String(input).endsWith("/api/voice/answer/") && init?.body) {
          const phrase = JSON.parse(init.body).transcript;
          void response.clone().text().then(text => { window.acceptanceReplies[phrase] = text; });
        }
        return response;
      };
      navigator.mediaDevices.getUserMedia = async constraints => {
        if (constraints.audio?.channelCount === 1) throw new DOMException("Wake uses a separate test", "NotAllowedError");
        const context = window.acceptanceAudio ??= new AudioContext();
        await context.resume();
        const microphone = context.createMediaStreamDestination();
        const tone = context.createOscillator();
        const gain = context.createGain();
        gain.gain.value = 0;
        tone.connect(gain).connect(microphone);
        tone.start();
        window.acceptanceGain = gain.gain;
        return microphone.stream;
      };
    });
    const timings = [];
    let transcript = "";
    let sttFailed = false;
    await page.route("**/api/voice/transcribe/**", route => sttFailed
      ? route.fulfill({ status: 502, json: { detail: "Mock STT unavailable" } })
      : route.fulfill({ json: { transcript, model: "fixture", stt_latency_ms: 0 } }));
    await page.route("**/api/voice/synthesize/**", route => route.fulfill({
      path: path.join(__dirname, "../public", greetings[0].url.slice(1)), contentType: "audio/mpeg",
    }));
    await page.route("**/api/voice/timing/**", route => {
      timings.push(route.request().postDataJSON());
      return route.fulfill({ status: 204 });
    });
    await page.goto(origin);
    await page.getByRole("button", { name: "Начать голосовой разговор на карте" }).click();
    verifyWindow?.();
    const orb = page.locator(".assistant-entry");
    const turns = [
      ["Какой заказ лучше?", "offer"],
      ["Бери его", "offer", "pickup"],
      ["Я на месте", "waiting"],
      ["Начни поездку", "trip"],
    ];
    async function speak() {
      await orb.locator('[data-avatar-state="listening"]').waitFor();
      await page.evaluate(() => { window.acceptanceGain.value = .4; });
      await page.waitForTimeout(650);
      await page.evaluate(() => { window.acceptanceGain.value = 0; });
    }
    for (const [phrase, stage, confirmedStage] of turns) {
      transcript = phrase;
      const answer = page.waitForResponse(r => r.url().endsWith("/api/voice/answer/") &&
        r.request().postDataJSON()?.transcript === phrase);
      const played = page.waitForResponse(r => r.url().endsWith("/api/voice/timing/") &&
        r.request().postDataJSON()?.outcome === "playing");
      await speak();
      const [response] = await Promise.all([answer, played]);
      await page.waitForFunction(text => Boolean(window.acceptanceReplies[text]), phrase);
      const raw = await page.evaluate(text => window.acceptanceReplies[text], phrase);
      const data = response.headers()["content-type"]?.includes("application/json") ? JSON.parse(raw) :
        (raw.match(/^data: .*$/gm) ?? []).map(line => JSON.parse(line.slice(6))).findLast(item => item.state);
      assert.equal(data?.state.stage, stage, data?.answer);
      if (confirmedStage) {
        assert.deepEqual(data.state.earnings.offer, { order: "market", price: 500 });
        await page.locator(`.ride-workspace[data-stage="${confirmedStage}"]`).waitFor();
      }
    }
    sttFailed = true;
    const unavailable = page.waitForResponse(r => r.url().endsWith("/api/voice/timing/") &&
      r.request().postDataJSON()?.outcome === "stt_error");
    await speak();
    await unavailable;
    assert.equal(timings.filter(item => item.outcome === "playing").length, turns.length);
    const source = ts.transpileModule(readFileSync(path.join(__dirname, "../app/demo-log.ts"), "utf8"), {
      compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 },
    }).outputText;
    const csv = await page.evaluate(async code => {
      const log = await import(URL.createObjectURL(new Blob([code], { type: "text/javascript" })));
      return log.logCsv(log.readDemoLog());
    }, source);
    writeFileSync(path.join(out, "mock-native-log.csv"), csv);
    writeFileSync(path.join(out, "mock-native-timing.json"), JSON.stringify(timings, null, 2) + "\n");
    const [header, ...rows] = csv.trimEnd().split(/\r?\n/);
    assert.equal(header, "ts,speaker,order_id,action,bid,text,real_ts");
    assert.equal(rows.filter(row => row.includes(",driver,")).length, turns.length);
    assert.equal(rows.filter(row => row.includes(",assistant,")).length, turns.length + 1);
    assert.equal(rows.filter(row => row.includes(",market,recommend,500,")).length, 1);
    assert.equal(rows.filter(row => row.includes(",market,info,500,") && row.includes("Пассажир подтвердил")).length, 1);
  } finally {
    await browser.close();
  }
});
