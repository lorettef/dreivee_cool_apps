// Start frontend-dev first. Run with npm run test:voice after npx playwright install chromium.
const assert = require("node:assert/strict");
const { writeFileSync } = require("node:fs");
const { before, after, test } = require("node:test");
const { chromium } = require("playwright");

let browser;
before(async () => {
  browser = await chromium.launch({
    channel: process.env.PLAYWRIGHT_CHANNEL || undefined,
    args: ["--autoplay-policy=no-user-gesture-required"],
  });
});
after(async () => { await browser?.close(); });

async function setup(t, options = {}) {
  const page = await browser.newPage({ viewport: { width: options.width || 360, height: 800 },
    ...(options.mobileAudio && { userAgent: "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X)" }) });
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  t.after(async () => { await page.close(); assert.deepEqual(errors, []); });
  page.setDefaultTimeout(6000);
  page.setDefaultNavigationTimeout(30000);
  await page.addInitScript(({ slowPermission, denied, holdSpeech, realPlayer, cabinBackground, mobileAudio, disableBargeIn }) => {
    if (disableBargeIn) localStorage.setItem("drive-barge-in", "0");
    if (mobileAudio) Object.defineProperty(navigator, "audioSession", { value: { type: "auto" } });
    window.tracks = [];
    window.requests = 0;
    window.playedSources = [];
    navigator.mediaDevices.getUserMedia = async constraints => {
      // These tests exercise the conversation microphone, with wake-word capture disabled.
      if (constraints.audio?.channelCount === 1) throw new DOMException("Wake disabled", "NotAllowedError");
      window.requests++;
      if (denied) throw new DOMException("Permission denied", "NotAllowedError");
      if (slowPermission) await new Promise(resolve => { window.grant = resolve; });
      const context = window.testAudio ??= new AudioContext();
      await context.resume();
      const destination = context.createMediaStreamDestination();
      if (cabinBackground) {
        for (const hz of [196, 247, 294]) {
          const note = context.createOscillator();
          const volume = context.createGain();
          volume.gain.value = 0.012;
          note.frequency.value = hz;
          note.connect(volume).connect(destination);
          note.start();
        }
        window.testMic = destination;
      }
      const tone = context.createOscillator();
      const gain = context.createGain();
      gain.gain.value = 0;
      tone.connect(gain).connect(destination);
      tone.start();
      window.level = gain.gain;
      window.tracks.push(destination.stream.getAudioTracks()[0]);
      return destination.stream;
    };
    if (realPlayer) {
      const NativeAudio = window.Audio;
      window.Audio = function () {
        const player = window.streamPlayer = new NativeAudio();
        player.addEventListener("playing", () => {
          const source = player.currentSrc;
          window.playedSources.push(source.startsWith("blob:") ? source : new URL(source).pathname);
        });
        return player;
      };
      return;
    }
    // These session tests simulate playback on browsers without MP3 MediaSource support.
    window.MediaSource = undefined;
    window.Audio = class extends EventTarget {
      onended() { this.dispatchEvent(new Event("ended")); }
      async play() {
        if (this.src.startsWith("data:audio/wav")) {
          this.unlocked = navigator.userActivation.isActive;
          return;
        }
        if (!this.unlocked) throw new DOMException("Tap to enable playback", "NotAllowedError");
        if (!this.src.startsWith("blob:") && !this.src.startsWith("/voice/")) throw new Error("Expected server audio");
        const source = this.src;
        if (mobileAudio) window.routeAtPlayback = {
          type: navigator.audioSession.type, recording: window.tracks.some(track => track.readyState === "live"),
        };
        window.playback = this;
        if (!holdSpeech) setTimeout(() => { if (window.playback === this && this.src === source) this.onended(); }, 30);
      }
      pause() { if (window.playback === this) window.playback = null; }
    };
  }, options);
  const demo = new URL(process.env.VOICE_TEST_URL || "http://localhost:3000");
  if (options.disableEarly) demo.searchParams.set("early_stt", "0");
  await page.goto(demo.href, { waitUntil: "domcontentloaded" });
  if (options.waitForAvatar) await page.locator(".assistant-entry svg").first().waitFor({ timeout: 30000 });
  else await page.getByRole("article", { name: "Заказ · Анна" }).waitFor();
  await page.route("**/api/voice/answer/**", async route => {
    const { transcript } = route.request().postDataJSON();
    assert.ok(transcript);
    if (options.realCommands || ["Сообщить пассажиру, что я на месте", "Отмена", "Отправь"].includes(transcript)) {
      return route.continue();
    }
    await route.fulfill({ json: { status: "ok", answer: "Ответ сервера о спросе." } });
  });
  await page.route("**/api/voice/synthesize/**", route => {
    assert.ok(route.request().postDataJSON().text);
    return route.fulfill({ contentType: "audio/mpeg", body: Buffer.from("test audio") });
  });
  if (options.startOnMap) return page;
  await enterAssistant(page);
  if (options.startInChat) await page.locator(".voice-exit").click();
  else await page.getByRole("button", { name: "Вернуться к разговору" }).click();
  return page;
}

async function startOnMap(page) {
  await page.getByRole("button", { name: "Начать голосовой разговор на карте", exact: true }).dblclick();
}

test("compact avatar holds its thinking hand until the reply starts", async t => {
  const page = await setup(t, { startOnMap: true, waitForAvatar: true, holdSpeech: true });
  let receiveAnswer;
  const answerRequested = new Promise(resolve => { receiveAnswer = resolve; });
  await page.route("**/api/voice/answer/**", route => { receiveAnswer(route); });
  let finishTranscription;
  const transcriptionGate = new Promise(resolve => { finishTranscription = resolve; });
  await page.route("**/api/voice/transcribe/**", async route => {
    await transcriptionGate;
    await route.fulfill({ json: { transcript: "Где спрос?", model: "test", stt_latency_ms: 10 } });
  });
  const button = page.locator(".assistant-entry");
  const caption = page.locator(".map-compact-voice-status");
  await button.click();
  await speak(page);
  const hand = button.locator('[data-avatar-state="thinking"] .voice-orb-hand');
  await hand.waitFor();
  assert.ok((await hand.boundingBox()).width >= 12);
  assert.equal(await caption.innerText(), "Распознаю речь…");
  const originalHand = await hand.elementHandle();
  finishTranscription();
  await caption.getByText("Готовлю ответ", { exact: true }).waitFor();
  assert.ok(await hand.evaluate((current, original) => current === original, originalHand));
  assert.equal(await button.getAttribute("aria-expanded"), "false");
  const answer = await answerRequested;
  await answer.fulfill({ json: { status: "ok", answer: "Ответ сервера о спросе." } });
  await button.locator('[data-avatar-state="speaking"] [data-part="mouth"]').waitFor();
  assert.equal(await hand.count(), 0);
  assert.equal(await caption.innerText(), "Отвечаю");
});

test("voice advice waits until the driver ends the conversation and opts in", async t => {
  const page = await setup(t, { startOnMap: true, waitForAvatar: true });
  let polls = 0;
  const claims = [];
  const audible = [];
  await page.route("**/api/demo/recommendation/", route => {
    const data = route.request().postDataJSON();
    if (data.audio_started) {
      audible.push(data.audio_started);
      return route.fulfill({ status: 204 });
    }
    if (data.candidate) {
      claims.push(data.request_id);
      return route.fulfill({ json: { claim: data.request_id } });
    }
    polls++;
    return route.fulfill({ json: { order: "2517", bid: 600, answer: "Можно предложить 600 рублей. Предложить?" } });
  });
  const orb = page.locator(".assistant-entry");
  await orb.click();
  await orb.locator('[data-avatar-state="listening"]').waitFor();
  await page.waitForTimeout(3200);
  assert.equal(polls, 0);
  await orb.click();
  await page.getByRole("button", { name: "Начать голосовой разговор на карте", exact: true }).waitFor();
  await page.getByRole("button", { name: "Настройки", exact: true }).click();
  const preference = page.getByRole("checkbox", { name: "Голосовые советы между разговорами" });
  assert.equal(await preference.isChecked(), false);
  await preference.check();
  await page.getByRole("dialog").getByRole("button", { name: "Закрыть" }).click();
  await page.waitForTimeout(1700);
  assert.equal(polls, 0, "busy status also blocks an opted-in poll");
  const acknowledged = page.waitForResponse(response => response.url().endsWith("/api/demo/recommendation/") &&
    Boolean(response.request().postDataJSON()?.audio_started) && response.status() === 204);
  await page.getByRole("switch", { name: "Уведомления о новых заказах" }).click();
  await acknowledged;
  await orb.locator('[data-avatar-state="listening"]').waitFor();
  assert.equal(polls, 1);
  assert.equal(claims.length, 1);
  assert.deepEqual(audible, claims);
});

async function enterAssistant(page) {
  await startOnMap(page);
  await page.getByRole("button", { name: "Открыть чат", exact: true }).click();
}

async function openFareSheet(page, passenger) {
  await page.getByRole("article", { name: `Заказ · ${passenger}` })
    .locator('button[aria-haspopup="dialog"]').click();
  return page.getByRole("dialog");
}

async function proposeFare(page, passenger, fare) {
  const sheet = await openFareSheet(page, passenger);
  await sheet.getByRole("button", { name: "Ввести свою сумму" }).click();
  await sheet.getByRole("textbox", { name: "Ваша цена в рублях" }).fill(String(fare));
  await sheet.getByRole("button", { name: "Предложить", exact: true }).click();
}

test("voice starts on the first SSE phrase and speaks the remainder once", async t => {
  const page = await setup(t, { holdSpeech: true });
  await page.evaluate(() => {
    const fetchImpl = window.fetch.bind(window);
    window.spoken = [];
    window.fetch = (url, options) => {
      if (String(url).includes("/voice/answer/")) {
        const encoder = new TextEncoder();
        const body = new ReadableStream({ start(controller) {
          const phrase = encoder.encode('event: speech\ndata: {"text":"Я рядом."}\n\n');
          controller.enqueue(phrase.slice(0, -4));
          controller.enqueue(phrase.slice(-4));
          window.completeAnswer = () => {
            controller.enqueue(encoder.encode('event: answer\ndata: {"status":"ok","answer":"Я рядом. Жду.","tts_text":"Я рядом. Жду."}\n\n'));
            controller.close();
          };
        } });
        return Promise.resolve(new Response(body, {headers: {"Content-Type": "text/event-stream"}}));
      }
      if (String(url).includes("/voice/synthesize/")) window.spoken.push(JSON.parse(options.body).text);
      return fetchImpl(url, options);
    };
  });
  const input = page.getByRole("textbox", { name: "Сообщение водителя" });
  await input.fill("Где машина?");
  await input.press("Enter");
  await page.waitForFunction(() => window.playback && window.spoken.length === 1);
  await page.evaluate(() => {
    window.firstPlayer = window.playback;
    window.firstSource = window.playback.src;
    window.completeAnswer();
  });
  await page.waitForFunction(() => window.spoken.length === 2);
  assert.ok(await page.evaluate(() => window.firstPlayer === window.playback));
  await page.evaluate(() => window.firstPlayer.onended());
  await page.waitForFunction(() => window.playback === window.firstPlayer && window.playback.src !== window.firstSource);
  assert.deepEqual(await page.evaluate(() => window.spoken), ["Я рядом.", "Жду."]);
});

test("interrupting a streaming answer keeps the next command and suppresses the late reply", async t => {
  const page = await setup(t, { holdSpeech: true });
  let uploaded;
  const capture = new Promise(resolve => { uploaded = resolve; });
  await page.route("**/api/voice/transcribe/**", route => {
    uploaded();
    return route.fulfill({ json: { transcript: "Начинаем поездку", model: "test", stt_latency_ms: 1 } });
  });
  await page.evaluate(() => {
    const original = window.fetch.bind(window);
    window.commands = [];
    window.spoken = [];
    window.fetch = (url, options) => {
      if (String(url).includes("/voice/synthesize/")) window.spoken.push(JSON.parse(options.body).text);
      if (!String(url).includes("/voice/answer/")) return original(url, options);
      window.commands.push(JSON.parse(options.body).transcript);
      if (window.commands.length > 1) return Promise.resolve(Response.json({ status: "ok", answer: "Начали поездку." }));
      const encoder = new TextEncoder();
      return Promise.resolve(new Response(new ReadableStream({ start(controller) {
        controller.enqueue(encoder.encode('event: speech\ndata: {"text":"Вы на месте."}\n\n'));
        window.completeAnswer = () => {
          controller.enqueue(encoder.encode('event: answer\ndata: {"status":"ok","answer":"Поздний ответ."}\n\n'));
          controller.close();
        };
      } }), { headers: { "Content-Type": "text/event-stream" } }));
    };
  });
  const input = page.getByRole("textbox", { name: "Сообщение водителя" });
  await input.fill("Я на месте");
  await input.press("Enter");
  await page.waitForFunction(() => window.playback && window.level);
  await page.waitForTimeout(400);
  await page.evaluate(() => { window.level.value = 0.4; });
  await page.waitForFunction(() => !window.playback, undefined, { timeout: 1200 });
  await page.evaluate(() => { window.level.value = 0; });
  await Promise.race([capture, page.waitForTimeout(6000).then(() => { throw new Error("Missing interruption recording"); })]);
  await page.evaluate(() => window.completeAnswer());
  await page.waitForFunction(() => window.spoken.length === 2);
  assert.deepEqual(await page.evaluate(() => window.commands), ["Я на месте", "Начинаем поездку"]);
  assert.deepEqual(await page.evaluate(() => window.spoken), ["Вы на месте.", "Начали поездку."]);
});

test("MP3 plays before the stream ends and closing voice cancels the download", async t => {
  const page = await setup(t, { realPlayer: true });
  await page.evaluate(() => {
    const nativeFetch = window.fetch.bind(window);
    window.fetch = (url, options) => {
      if (!String(url).includes("/api/voice/synthesize/")) return nativeFetch(url, options);
      const body = new ReadableStream({
        start(controller) {
          // Valid silent MPEG-1 Layer III frames. Keep the HTTP body open until cancellation.
          const frame = new Uint8Array(417);
          frame.set([0xff, 0xfb, 0x90, 0x00]);
          for (let i = 0; i < 120; i++) controller.enqueue(frame);
          options.signal.addEventListener("abort", () => {
            window.streamCancelled = true;
            controller.error(new DOMException("Aborted", "AbortError"));
          });
        },
      });
      return Promise.resolve(new Response(body, { headers: { "Content-Type": "audio/mpeg" } }));
    };
  });
  await page.getByRole("textbox", { name: "Сообщение водителя" }).fill("Проверка потока");
  await page.getByRole("textbox", { name: "Сообщение водителя" }).press("Enter");
  await page.waitForFunction(() => window.streamPlayer?.currentTime > 0.05, null, { timeout: 6000 });
  await page.getByRole("button", { name: "Завершить голосовой режим" }).click();
  await page.waitForFunction(() => window.streamCancelled && window.streamPlayer.paused);
});

test("after reload the demo avatar appears only when the presentation avatar lands", async t => {
  const page = await setup(t, { startOnMap: true, width: 1100 });
  await page.emulateMedia({ reducedMotion: "no-preference" });
  await page.goto(new URL("#assistant-intro", page.url()).href);
  await page.addInitScript(() => {
    window.introFrames = { intro: 0, flight: 0, overlap: false };
    function observe() {
      const orb = document.querySelector("#assistant-intro .voice-orb");
      const launcher = document.querySelector("#demo .assistant-entry");
      if (orb && launcher) {
        const moving = orb.parentElement.getAnimations().some(animation => animation.playState === "running");
        window.introFrames[moving ? "flight" : "intro"]++;
        const style = getComputedStyle(launcher);
        if (style.visibility !== "hidden" && style.opacity !== "0") window.introFrames.overlap = true;
      }
      if (!orb && window.introFrames.flight) return;
      requestAnimationFrame(observe);
    }
    requestAnimationFrame(observe);
  });
  await page.reload();
  await page.locator("#assistant-intro .voice-orb").scrollIntoViewIfNeeded();
  await page.waitForFunction(() => window.introFrames.flight > 0 && !document.querySelector("#assistant-intro .voice-orb"));
  const frames = await page.evaluate(() => window.introFrames);
  assert.ok(frames.intro > 0);
  assert.equal(frames.overlap, false);
  await page.getByRole("button", { name: "Начать голосовой разговор на карте" }).waitFor();
});

test("mobile presentation opens the embedded map without prompting for an unavailable wake service", async t => {
  const page = await setup(t, { startOnMap: true });
  const hint = page.getByText("Скажите «Привет, Драйви»", { exact: true });
  assert.equal(await page.getByRole("link", { name: "Открыть демо", exact: true }).count(), 0);
  await page.locator("#demo .assistant-entry svg").waitFor();
  assert.equal(await hint.count(), 0);
  const phone = await page.locator("#demo .demo-device-screen").boundingBox();
  const footer = await page.getByRole("navigation", { name: "Разделы приложения" }).boundingBox();
  assert.ok(phone.width >= 300 && phone.x >= 0 && phone.x + phone.width <= 360);
  assert.equal(phone.height, 800);
  assert.ok(footer.y >= phone.y && footer.y + footer.height <= phone.y + phone.height);
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), 360);
  await page.getByRole("button", { name: "Открыть карту спроса" }).click();
  await page.getByRole("button", { name: "Вернуться в ленту" }).click();
  assert.equal(await hint.count(), 0);
  await page.reload();
  await page.locator("#demo .assistant-entry svg").waitFor();
  assert.equal(await hint.count(), 0);
  assert.equal(await page.evaluate(() => window.requests), 0);
});

test("single taps play the greeting and farewell; a double tap only expands the conversation", async t => {
  const page = await setup(t, { startOnMap: true, waitForAvatar: true, realPlayer: true });
  const greetings = require("../public/voice/greetings.json");
  const farewell = "/voice/11ad355397f76dc2de0949f5.mp3";
  const toggle = page.locator(".assistant-entry");
  await toggle.click();
  await page.waitForFunction(clip => window.playedSources.includes(clip), greetings[0].url);
  await toggle.locator('[data-avatar-state="listening"]').waitFor();
  await toggle.click();
  await page.waitForFunction(clip => window.playedSources.includes(clip) &&
    window.tracks.every(track => track.readyState === "ended"), farewell);
  await toggle.dblclick();
  await page.waitForFunction(clip => window.playedSources.includes(clip), greetings[1].url);
  await page.locator('.map-controls[data-expanded="true"]').waitFor();
  assert.deepEqual(await page.evaluate(() => window.playedSources.filter(src => src.startsWith("/voice/"))),
    [greetings[0].url, farewell, greetings[1].url]);
});

test("360px launcher starts voice in one tap, releases the mic on close and preserves the selected order", async t => {
  const page = await setup(t, { startOnMap: true });
  const toggle = page.locator(".assistant-entry");
  const close = page.getByRole("button", { name: "Завершить голосовой разговор" });
  assert.equal(await page.evaluate(() => window.requests), 0);
  await toggle.click();
  await toggle.locator('[data-avatar-state="listening"]').waitFor();
  assert.equal(await toggle.getAttribute("aria-expanded"), "false");
  assert.equal(await page.locator("#map-assistant-actions").isVisible(), false);
  assert.equal(await page.evaluate(() => window.requests), 1);
  await toggle.dblclick();
  await page.getByText("Слушаю вас", { exact: true }).waitFor();
  const panel = await page.locator(".map-controls").boundingBox();
  assert.ok(panel.y >= 0 && panel.x >= 0 && panel.x + panel.width <= 360);
  await page.getByRole("article", { name: "Заказ · Анна" }).locator('button[aria-haspopup="dialog"]').click({ trial: true });
  await close.click({ trial: true });
  await close.click();
  assert.equal(await toggle.getAttribute("aria-expanded"), "false");
  await page.waitForFunction(() => window.tracks[0].readyState === "ended");
  assert.equal(await page.evaluate(() => window.requests), 1);
  await (await openFareSheet(page, "Иван")).getByRole("button", { name: /^Принять за / }).click();
  await page.getByRole("button", { name: "Развернуть детали" }).click();
  await enterAssistant(page);
  await page.getByRole("button", { name: "К карте заказов" }).click();
  await page.getByRole("button", { name: "Свернуть детали" }).waitFor();
  await page.getByText("У главного входа в театр", { exact: true }).waitFor();
  await page.waitForFunction(() => window.tracks.every(track => track.readyState === "ended"));
  await startOnMap(page);
  await page.getByText("Слушаю вас", { exact: true }).waitFor();
  assert.equal(await page.evaluate(() => window.requests), 3);
});

const micState = page => page.locator(".mic-toggle").getAttribute("aria-pressed");

test("the map panel can be closed immediately after opening", async t => {
  const page = await setup(t, { startOnMap: true, slowPermission: true });
  await startOnMap(page);
  await page.waitForFunction(() => Boolean(window.grant));
  await page.getByRole("button", { name: "Завершить голосовой разговор" }).click();
  await page.getByRole("button", { name: "Начать голосовой разговор на карте" }).waitFor();
  await page.evaluate(() => window.grant());
  await page.waitForFunction(() => window.tracks[0]?.readyState === "ended");
});

test("close button receives the click while a map transcription is pending", async t => {
  const page = await setup(t, { startOnMap: true });
  let pendingRequest;
  await page.route("**/api/voice/transcribe/**", route => { pendingRequest = route; });
  await startOnMap(page);
  await speak(page);
  await page.getByText("Распознаю речь…", { exact: true }).waitFor();
  await page.locator('[data-avatar-state="thinking"] .voice-orb-hand').waitFor();
  const close = page.getByRole("button", { name: "Завершить голосовой разговор" });
  await close.scrollIntoViewIfNeeded();
  const receiver = await close.evaluate(button => {
    const rect = button.getBoundingClientRect();
    const hit = document.elementFromPoint(rect.x + rect.width / 2, rect.y + rect.height / 2);
    return button.contains(hit) ? "close" : hit?.className;
  });
  assert.equal(receiver, "close");
  await close.click();
  await page.waitForFunction(() => window.tracks[0]?.readyState === "ended");
  await page.getByRole("button", { name: "Начать голосовой разговор на карте" }).waitFor();
  const response = page.waitForResponse("**/api/voice/transcribe/**");
  await pendingRequest.fulfill({ json: { transcript: "Поздняя расшифровка", model: "test", stt_latency_ms: 1 } });
  await (await response).finished();
  await enterAssistant(page);
  assert.equal(await page.getByRole("log").getByText("Поздняя расшифровка", { exact: false }).count(), 0);
});

test("map voice reacts to microphone input, transcribes and speaks without hiding orders", async t => {
  const page = await setup(t, { startOnMap: true, holdSpeech: true });
  let receiveAnswer;
  const answerRequested = new Promise(resolve => { receiveAnswer = resolve; });
  await page.route("**/api/voice/answer/**", route => { receiveAnswer(route); });
  await page.route("**/api/voice/transcribe/**", route => route.fulfill({
    json: { transcript: "Где спрос?", model: "test", stt_latency_ms: 10 },
  }));
  await startOnMap(page);
  const map = page.getByRole("region", { name: "Карта заказов" });
  const cardsBefore = await map.getByRole("article").count();
  await map.getByText("Слушаю вас", { exact: true }).waitFor();
  const orbWidth = await map.locator(".voice-orb").evaluate(el => el.offsetWidth);
  assert.ok(orbWidth > 0);
  await map.locator('[data-avatar-state="listening"] svg path').first().waitFor({ state: "attached" });
  assert.ok(await map.locator(".voice-orb > svg:first-child").evaluate(svg => svg.getBBox().width > svg.viewBox.baseVal.width / 2));
  await page.evaluate(() => { window.level.value = 0.42; });
  await page.waitForFunction(() => {
    const waves = document.querySelector('.map-controls[data-voice="true"] .voice-orb-waves');
    return waves && Number(getComputedStyle(waves).opacity) > 0;
  });
  await (await openFareSheet(page, "Иван")).getByRole("button", { name: "Закрыть", exact: true }).click();
  await page.evaluate(() => { window.level.value = 0; });
  await map.locator('[data-avatar-state="thinking"] .voice-orb-hand').waitFor();
  const pendingAnswer = await answerRequested;
  assert.equal(pendingAnswer.request().postDataJSON().transcript, "Где спрос?");
  await pendingAnswer.fulfill({ json: { status: "ok", answer: "Ответ сервера о спросе." } });
  await page.waitForFunction(() => window.playback);
  await map.getByText("Отвечаю", { exact: true }).waitFor();
  await map.locator('[data-avatar-state="speaking"] svg').waitFor();
  await map.getByRole("button", { name: "Завершить голосовой разговор" }).click();
  await page.waitForFunction(() => window.tracks[0].readyState === "ended");
  assert.equal(await map.getByRole("article").count(), cardsBefore);
  assert.equal(await page.evaluate(() => window.requests), 1);
  await enterAssistant(page);
  await page.locator(".phone-history").getByText(/Ответ сервера о спросе/).waitFor();
});
async function speak(page) {
  await page.getByText("Слушаю вас", { exact: true }).waitFor();
  await page.evaluate(() => { window.level.value = 0.4; });
  await page.waitForTimeout(650);
  await page.evaluate(() => { window.level.value = 0; });
}

test("noisy cabin ignores an unaddressed bid, then sends the addressed bid once", async t => {
  const page = await setup(t, { startOnMap: true, waitForAvatar: true, cabinBackground: true });
  const commands = [];
  let recognized = "Ставь 700";
  await page.route("**/api/voice/transcribe/**", route => route.fulfill({
    json: { transcript: recognized, model: "test", stt_latency_ms: 20 },
  }));
  await page.route("**/api/voice/answer/**", async route => {
    commands.push(route.request().postDataJSON().transcript);
    await route.fulfill({ json: { status: "ok", answer: "Предложение отправлено." } });
  });
  await page.getByRole("button", { name: "Настройки", exact: true }).click();
  await page.getByRole("checkbox", { name: /Шумный салон/ }).check();
  await page.getByRole("button", { name: "Закрыть", exact: true }).click();
  await page.locator(".assistant-entry").click();
  const hint = page.getByText("Начните с «Драйви»", { exact: true });
  await hint.waitFor();
  async function utterance() {
    await page.waitForTimeout(350);
    await page.evaluate(async () => {
      const context = window.testAudio;
      const clip = await fetch("/voice/af8558060c81b32be5416e9f.mp3");
      const voice = context.createBufferSource();
      voice.buffer = await context.decodeAudioData(await clip.arrayBuffer());
      voice.connect(window.testMic);
      await new Promise(resolve => { voice.onended = resolve; voice.start(); });
      voice.disconnect();
    });
  }
  const ignored = page.waitForRequest(req => req.url().includes("/voice/timing/") && req.postDataJSON().outcome === "cancelled");
  await utterance();
  await ignored;
  assert.deepEqual(commands, []);
  recognized = "Драйви, ставь 550";
  const answer = page.waitForResponse(res => res.url().includes("/voice/answer/"));
  await hint.waitFor();
  await utterance();
  await answer;
  assert.deepEqual(commands, ["ставь 550"]);
});

test("driver voice enrollment gates the full microphone turn and survives reload", async t => {
  const page = await setup(t, { startOnMap: true, waitForAvatar: true });
  const settings = page.getByRole("button", { name: "Настройки", exact: true });
  const close = page.getByRole("button", { name: "Закрыть", exact: true });
  const commands = [];
  let probes = 0;
  let plainUploads = 0;
  await page.route("**/api/voice/transcribe/**", route => { plainUploads++; return route.abort(); });
  await page.route("**/api/voice/driver/**", route => {
    const payload = route.request().postDataBuffer();
    assert.ok(payload.includes(Buffer.from("RIFF")));
    if (!payload.includes(Buffer.from('name="profile"'))) {
      return route.fulfill({ json: { decision: "enrolled", profile: "test-profile" } });
    }
    assert.ok(payload.includes(Buffer.from("test-profile")));
    probes++;
    return route.fulfill({ json: probes === 1 ? { decision: "uncertain" } :
      { decision: "matched", transcript: probes === 2 ? "Погода сегодня хорошая. Бери." : "Ставь 550",
        speech_overlap: probes === 2, stt_latency_ms: 10 } });
  });
  await page.route("**/api/voice/answer/**", route => {
    const { demo, transcript, history } = route.request().postDataJSON();
    if (demo.speech_overlap) {
      assert.equal(transcript, "Погода сегодня хорошая. Бери.");
      return route.fulfill({ json: { status: "ok", answer: "Слышу несколько голосов. Повторите команду, пожалуйста." } });
    }
    assert.ok(history.every(turn => !turn.content.includes("Бери.")));
    commands.push(transcript);
    return route.fulfill({ json: { status: "ok", answer: "Предложение отправлено." } });
  });
  await settings.click();
  await page.getByRole("checkbox", { name: /Шумный салон/ }).check();
  await page.getByRole("button", { name: "Записать мой голос" }).click();
  const remove = page.getByRole("button", { name: "Удалить голосовой профиль" });
  await remove.waitFor({ timeout: 16000 });
  await page.reload();
  await settings.click();
  await remove.waitFor();
  await close.click();
  await page.locator(".assistant-entry").click();
  await page.getByText("Слушаю водителя", { exact: true }).waitFor();
  async function say() {
    await page.waitForTimeout(300);
    await page.evaluate(() => { window.level.value = 0.4; });
    await page.waitForTimeout(650);
    await page.evaluate(() => { window.level.value = 0; });
  }
  await say();
  await page.getByText("Голос не подтверждён", { exact: true }).waitFor();
  assert.deepEqual(commands, []);
  const mixed = page.waitForResponse(res => res.url().includes("/voice/answer/"));
  await say();
  await mixed;
  await page.getByText("Слушаю водителя", { exact: true }).waitFor();
  assert.deepEqual(commands, []);
  const answered = page.waitForResponse(res => res.url().includes("/voice/answer/"));
  await say();
  await answered;
  assert.deepEqual(commands, ["Ставь 550"]);
  assert.equal(plainUploads, 0);
  await settings.click();
  await remove.click();
  await page.getByRole("button", { name: "Записать мой голос" }).waitFor();
  assert.equal(await page.evaluate(() => localStorage.getItem("drive-driver-voice-campplus-v1")), null);
});

test("lost transcription upload asks to repeat and the next utterance works", async t => {
  const page = await setup(t, { startOnMap: true, waitForAvatar: true });
  await page.evaluate(() => window.history.replaceState(null, "", "?early_stt=0"));
  const commands = [];
  let connected = false;
  await page.route("**/api/voice/transcribe/**", route => connected
    ? route.fulfill({ json: { transcript: "Где выше спрос?", model: "test", stt_latency_ms: 20 } })
    : route.abort("internetdisconnected"));
  await page.route("**/api/voice/answer/**", async route => {
    commands.push(route.request().postDataJSON().transcript);
    await route.fulfill({ json: { status: "ok", answer: "В центре." } });
  });
  await page.locator(".assistant-entry").click();
  await speak(page);
  await page.getByText("Связь прервалась. Проверьте сеть и повторите команду.", { exact: true }).waitFor();
  assert.deepEqual(commands, []);
  connected = true;
  await page.waitForTimeout(250);
  const answer = page.waitForResponse(res => res.url().includes("/voice/answer/"));
  await page.evaluate(() => { window.level.value = 0.4; });
  await page.waitForTimeout(520);
  await page.evaluate(() => { window.level.value = 0; });
  await answer;
  assert.deepEqual(commands, ["Где выше спрос?"]);
});

for (const delivered of [false, true]) {
  for (const recovered of [false, true]) {
    test(`voice bid outage: delivered=${delivered}, online for retry=${recovered}`, async t => {
      const page = await setup(t);
      const requests = [];
      const replies = [];
      let online = false;
      await page.route("**/api/voice/transcribe/**", route => route.fulfill({
        json: { transcript: "Предложи Анне 500", model: "test", stt_latency_ms: 1 },
      }));
      await page.route("**/api/voice/answer/**", async route => {
        const body = route.request().postDataJSON();
        requests.push(body);
        const first = requests.length === 1;
        if (!first && recovered) online = true;
        if ((first && delivered) || online) {
          const response = await route.fetch({ headers: { ...route.request().headers(), accept: "application/json" } });
          assert.equal(response.status(), 200);
          replies.push(await response.json());
          if (online) return route.fulfill({ response });
        }
        return route.abort("internetdisconnected");
      });
      await speak(page);
      const expected = recovered ? "Отклик отправлен. Ждём ответа пассажира." :
        "Связь прервалась. Не удалось проверить статус команды.";
      await page.getByText(expected, { exact: true }).waitFor();
      assert.equal(requests.length, 2);
      assert.deepEqual(requests[0], requests[1]);
      for (const reply of replies) {
        assert.deepEqual(reply.state.earnings.offer, { order: "market", price: 500 });
        assert.equal(reply.state.revision, requests[0].demo.revision + 1);
      }
      await page.context().setOffline(true);
      online = true;
      await page.context().setOffline(false);
      await page.waitForTimeout(1000);
      assert.equal(requests.length, 2);
      const session = requests[0].demo.session;
      const response = await page.request.get(new URL(`/api/demo/replay/${session}/`, page.url()).href);
      assert.equal(response.status(), 200);
      const { state } = await response.json();
      if (!delivered && !recovered) assert.equal(state.earnings.offer, null);
      else assert.ok(state.earnings.offer?.price === 500 || (state.order === "market" && state.price === 500));
      t.diagnostic(`session ${session}, request ${requests[0].demo.request_id}, committed replies ${replies.length}`);
    });
  }
}

test("a corrected bid gets a second early upload and dispatches only the complete command", async t => {
  const page = await setup(t, { startOnMap: true });
  const commands = [];
  const uploads = [];
  await page.route("**/api/voice/transcribe/**", async route => {
    uploads.push(route.request().postDataBuffer().length);
    const transcript = uploads.length === 1 ? "Предложи 500" : "Предложи 500, нет, 550";
    await route.fulfill({ json: { transcript, model: "test", stt_latency_ms: 1 } });
  });
  await page.route("**/api/voice/answer/**", async route => {
    commands.push(route.request().postDataJSON().transcript);
    await route.fulfill({ json: { status: "ok", answer: "Отклик на 550 рублей отправлен." } });
  });
  await startOnMap(page);
  await page.getByText("Слушаю вас", { exact: true }).waitFor();
  await page.evaluate(() => {
    window.earlyFlushes = 0;
    const flush = MediaRecorder.prototype.requestData;
    MediaRecorder.prototype.requestData = function () {
      window.earlyFlushes++;
      return flush.call(this);
    };
    const now = window.testAudio.currentTime;
    for (const [offset, level] of [[0, .4], [.65, 0], [1.465, .4], [2.065, 0]]) {
      window.level.setValueAtTime(level, now + offset);
    }
  });
  await page.waitForRequest("**/api/voice/answer/**");
  await page.getByText("Слушаю вас", { exact: true }).waitFor();
  assert.equal(await page.evaluate(() => window.earlyFlushes), 2);
  assert.equal(uploads.length, 3);
  assert.ok(uploads[1] > uploads[0] && uploads[2] >= uploads[1]);
  assert.deepEqual(commands, ["Предложи 500, нет, 550"]);
});

test("an explicit farewell closes on the short silence window", async t => {
  const page = await setup(t, { startOnMap: true });
  await page.route("**/api/voice/transcribe/**", route => route.fulfill({
    json: { transcript: "Заверши разговор.", model: "test", stt_latency_ms: 1 },
  }));
  await startOnMap(page);
  await page.getByText("Слушаю вас", { exact: true }).waitFor();
  await page.evaluate(() => {
    const stop = MediaRecorder.prototype.stop;
    MediaRecorder.prototype.stop = function () {
      if (window.silenceBegan !== undefined) window.firstStop ??= performance.now();
      return stop.call(this);
    };
    window.level.value = .4;
  });
  await page.waitForTimeout(650);
  await page.evaluate(() => {
    window.level.value = 0;
    window.silenceBegan = performance.now();
  });
  await page.waitForFunction(() => window.firstStop !== undefined);
  const silence = await page.evaluate(() => window.firstStop - window.silenceBegan);
  assert.ok(silence >= 400 && silence < 750, `Recorder stopped after ${silence} ms`);
  await page.getByRole("button", { name: "Начать голосовой разговор на карте", exact: true }).waitFor();
});

test("chat selects a specific order, reload clears chat and restores the trip", async t => {
  const page = await setup(t, { startOnMap: true, realCommands: true });
  async function openChat() {
    assert.equal(await page.getByRole("button", { name: /Открыть.*чат/ }).count(), 0);
    await enterAssistant(page);
    await page.getByRole("button", { name: "Завершить голосовой режим" }).click();
  }
  async function send(text, expected) {
    const input = page.getByRole("textbox", { name: "Сообщение водителя" });
    await input.fill(text);
    await input.press("Enter");
    await page.getByRole("log").getByText(expected).last().waitFor();
  }
  await openChat();
  await send("Прими заказ", /Назови имя пассажира/);
  await send("Иван", /Отклик отправлен/);
  await page.reload();
  await page.getByText("Двигайтесь к пассажиру", { exact: true }).waitFor();
  await openChat();
  assert.equal(await page.locator(".phone-turn").count(), 0);
  await send("Я на месте", /Прибытие отмечено/);
  await send("Начни поездку", /Поездка началась/);
  await send("Заверши поездку", /Поездка завершена/);
  await send("Четыре звезды", /Оценка сохранена: 4/);
  await page.getByRole("button", { name: "К карте заказов" }).click();
  await page.getByRole("article", { name: "Заказ · Анна" }).waitFor();
  assert.ok(await page.evaluate(() => window.tracks.every(track => track.readyState === "ended")));
});

test("one microphone session recommends, accepts, drives and skips the rating", async t => {
  const page = await setup(t, { startOnMap: true, realCommands: true, realPlayer: true });
  const trace = process.env.VOICE_QA_TRIP_TRACE;
  if (trace) await page.context().tracing.start({ screenshots: true, snapshots: true });
  const phrases = ["Какой заказ лучше?", "Бери его", "Я на месте", "Начни поездку", "Закончи поездку", "Да", "Пропусти оценку"];
  // Exercise real playback for synthesized questions without calling an external speech service.
  await page.route("**/api/voice/synthesize/**", route => route.fulfill({
    contentType: "audio/mpeg", path: require("node:path").join(__dirname, "../public/voice/006c839cb1aefe74cc9acf29.mp3"),
  }));
  await page.route("**/api/voice/transcribe/**", route => route.fulfill({
    json: { transcript: phrases[0], model: "test", stt_latency_ms: 1 },
  }));
  await startOnMap(page);
  const stages = [
    [/(?:500 рублей.*Туймаада|Туймаада.*500 рублей)/, page.getByRole("article", { name: "Заказ · Анна" })],
    [/Отклик отправлен/, page.getByText("Двигайтесь к пассажиру", { exact: true })],
    [/Прибытие отмечено/, page.getByRole("img", { name: "Ждём пассажира" })],
    [/Поездка началась/, page.getByText("Двигайтесь к месту назначения", { exact: true })],
    [/Вы выполнили заказ/, page.getByRole("dialog", { name: "Вы выполнили заказ?" })],
    [/Поездка завершена/, page.getByRole("dialog", { name: "Оцените заказ" })],
    [/Оценка пропущена/, page.getByRole("article", { name: "Заказ · Иван" })],
  ];
  for (const [confirmation, screen] of stages) {
    const expectedPhrase = phrases[0];
    const playedBefore = await page.evaluate(() => window.playedSources.length);
    const [result] = await Promise.all([page.waitForResponse("**/api/voice/answer/**"), speak(page)]).catch(async error => {
      t.diagnostic(JSON.stringify({
        expectedPhrase,
        transcribed: phrases[0] !== expectedPhrase,
        voiceStatus: await page.locator(".map-voice-status").allTextContents(),
      }));
      if (trace) await page.context().tracing.stop({ path: trace });
      throw error;
    });
    assert.match(result.headers()["content-type"], /text\/event-stream/);
    const phrase = result.request().postDataJSON().transcript;
    assert.equal(phrase, expectedPhrase);
    phrases.shift();
    await page.waitForFunction(({ count, phrase, pattern }) => {
      const log = JSON.parse(sessionStorage.getItem("drive-demo-log"));
      const entry = log?.entries.find(entry => entry.driver?.text === phrase && new RegExp(pattern).test(entry.assistant?.text));
      if (entry?.timing?.audio_source === "tts") {
        return window.playedSources.slice(count).some(src => src.startsWith("blob:"));
      }
      return entry?.timing?.audio_source === "clip" && window.playedSources.slice(count).some(src => /^\/voice\/[a-f0-9]{24}\.mp3$/.test(src));
    }, { count: playedBefore, phrase, pattern: confirmation.source }).catch(async error => {
      const observed = await page.evaluate(({ count, phrase }) => {
        const log = JSON.parse(sessionStorage.getItem("drive-demo-log"));
        return {
          assistant: log?.entries.find(entry => entry.driver?.text === phrase)?.assistant?.text,
          sources: window.playedSources.slice(count),
        };
      }, { count: playedBefore, phrase });
      t.diagnostic(JSON.stringify({ phrase, ...observed }));
      throw error;
    });
    await screen.waitFor();
    // Accepting a fare can play the offer and then the passenger's confirmation.
    await page.getByText("Слушаю вас", { exact: true }).waitFor({ timeout: 16000 }).catch(async error => {
      t.diagnostic(`${phrase}: ${await page.locator(".map-voice-status").allTextContents()}`);
      throw error;
    });
  }
  await page.getByRole("article", { name: "Заказ · Иван" }).waitFor();
  assert.equal(await page.evaluate(() => window.requests), 1);
  if (trace) await page.context().tracing.stop();
});

test("ending voice allows text-only chat and reloading never restarts the mic", async t => {
  const page = await setup(t, { startInChat: true });
  let uploads = 0;
  await page.route("**/api/voice/transcribe/**", route => { uploads++; return route.abort(); });
  const start = page.getByRole("button", { name: "Начать голосовой разговор" });
  await start.waitFor();
  await page.locator(".phone-compose input").fill("Где выше спрос?");
  await page.locator(".phone-compose input").press("Enter");
  await page.locator(".phone-history").getByText(/Ответ сервера о спросе/).waitFor();
  assert.equal(await page.evaluate(() => window.requests), 1);
  assert.ok(await page.evaluate(() => window.tracks.every(track => track.readyState === "ended")));
  await start.click();
  await page.getByText("Слушаю вас", { exact: true }).waitFor();
  assert.equal(await page.evaluate(() => window.requests), 2);
  await page.reload();
  await page.getByRole("region", { name: "Карта заказов" }).waitFor();
  await page.waitForTimeout(300);
  assert.equal(await page.evaluate(() => window.requests), 0);
  assert.equal(await page.locator(".mic-toggle").count(), 0);
  assert.equal(uploads, 0);
});

test("mobile can interrupt a spoken reply, discard its echo and accept the next command once", async t => {
  const page = await setup(t, { startOnMap: true, waitForAvatar: true, mobileAudio: true, holdSpeech: true });
  let transcript = "Где спрос?";
  const commands = [];
  await page.route("**/api/voice/transcribe/**", route =>
    route.fulfill({ json: { transcript, model: "test", stt_latency_ms: 1 } }));
  await page.route("**/api/voice/answer/**", route => {
    const data = route.request().postDataJSON();
    commands.push(data.transcript);
    return route.fulfill({ json: { status: "ok", answer: "Можно ехать в центр." } });
  });
  await page.locator(".assistant-entry").click();
  async function interrupt() {
    await page.waitForFunction(() => window.playback && window.level && navigator.audioSession.type === "play-and-record");
    await page.waitForTimeout(400);
    await page.evaluate(() => { window.level.value = 0.4; });
    await page.waitForFunction(() => !window.playback, undefined, { timeout: 1000 });
    await page.waitForTimeout(350);
    await page.evaluate(() => { window.level.value = 0; });
  }
  await interrupt();
  await page.waitForFunction(() => window.playback);
  transcript = "Ехать в центр";
  await interrupt();
  await page.getByText("Слушаю вас", { exact: true }).waitFor();
  await page.waitForTimeout(1300);
  assert.deepEqual(commands, ["Где спрос?"]);
  transcript = "Сколько я заработал?";
  await speak(page);
  await page.waitForFunction(() => window.playback);
  assert.deepEqual(commands, ["Где спрос?", "Сколько я заработал?"]);
});

test("mobile replies release the microphone and automatically listen for the next command", async t => {
  const page = await setup(t, { startOnMap: true, waitForAvatar: true, mobileAudio: true, holdSpeech: true, disableBargeIn: true });
  await page.route("**/api/voice/transcribe/**", route =>
    route.fulfill({ json: { transcript: "Где спрос?", model: "test", stt_latency_ms: 1 } }));
  await page.locator(".assistant-entry").click();
  // Greeting, followed by two hands-free turns.
  for (let turn = 0; turn < 3; turn++) {
    if (turn) await speak(page);
    await page.waitForFunction(() => window.playback);
    assert.deepEqual(await page.evaluate(() => window.routeAtPlayback), { type: "playback", recording: false });
    await page.evaluate(() => window.playback.onended());
    await page.waitForFunction(() => navigator.audioSession.type === "auto" &&
      window.tracks.some(track => track.readyState === "live"));
  }
});

test("processing and spoken replies keep one device and one microphone setting", async t => {
  const page = await setup(t, { holdSpeech: true, disableEarly: true });
  let release;
  let count = 0;
  await page.route("**/api/voice/transcribe/**", async route => {
    count++;
    assert.match(route.request().headers()["content-type"], /multipart\/form-data/);
    await new Promise(resolve => { release = resolve; });
    await route.fulfill({ json: { transcript: "Где спрос?", model: "test", stt_latency_ms: 1 } });
  });
  await page.waitForFunction(() => document.querySelector(".phone-caption h3")?.textContent === "Слушаю вас");
  await page.waitForTimeout(1200);
  assert.equal(count, 0);
  await speak(page);
  await page.getByText("Распознаю речь…", { exact: true }).waitFor();
  assert.equal(await micState(page), "true");
  assert.equal(await page.evaluate(() => window.tracks[0].readyState), "live");
  release();
  await page.waitForFunction(() => window.playback);
  assert.equal(await micState(page), "true");
  await page.evaluate(() => window.playback.onended());
  await page.getByText("Слушаю вас", { exact: true }).waitFor();
  assert.equal(await page.evaluate(() => window.requests), 1);
  assert.equal(count, 1);
  await speak(page);
  await page.getByText("Распознаю речь…", { exact: true }).waitFor();
  assert.equal(count, 2);
  assert.equal(await page.evaluate(() => window.requests), 1);
  release();
});

test("mute during transcription survives reply and a round trip through the orb", async t => {
  const page = await setup(t, { width: 1280, startOnMap: true });
  await page.locator("#demo").scrollIntoViewIfNeeded();
  await enterAssistant(page);
  await page.getByRole("button", { name: "Вернуться к разговору" }).click();
  let release;
  await page.route("**/api/voice/transcribe/**", async route => {
    await new Promise(resolve => { release = resolve; });
    await route.fulfill({ json: { transcript: "Проверка", model: "test", stt_latency_ms: 1 } });
  });
  await speak(page);
  await page.getByText("Распознаю речь…", { exact: true }).waitFor();
  await page.locator(".mic-toggle").click();
  await page.waitForFunction(() => window.tracks[0].readyState === "ended");
  release();
  await page.getByText("Микрофон выключен", { exact: true }).waitFor();
  await page.getByRole("button", { name: "Перейти в переписку" }).click();
  assert.equal(await micState(page), "false");
  await page.getByText("Проверка", { exact: false }).first().waitFor();
  await page.locator(".orb-return").click();
  assert.equal(await micState(page), "false");
  assert.equal(await page.evaluate(() => window.requests), 1);
  await page.locator(".mic-toggle").click();
  await page.waitForFunction(() => window.tracks.length === 2);
  assert.equal(await micState(page), "true");
});

test("typing stays in voice; exit discards unfinished audio and keeps chat and draft", async t => {
  const page = await setup(t);
  let uploads = 0;
  await page.route("**/api/voice/transcribe/**", route => { uploads++; return route.abort(); });
  await page.waitForFunction(() => window.tracks.length === 1);
  const input = page.locator(".phone-compose input");
  await input.fill("Сколько я заработал?");
  assert.equal(await micState(page), "true");
  await input.press("Enter");
  await page.locator(".phone-caption").getByText(/Ответ сервера о спросе/).waitFor();
  await page.getByRole("button", { name: "Перейти в переписку" }).click();
  await page.locator(".phone-history").getByText(/Ответ сервера о спросе/).waitFor();
  await page.getByRole("button", { name: "Вернуться к разговору" }).click();
  await page.locator(".phone-caption").waitFor();
  assert.equal(await page.evaluate(() => window.requests), 1);
  assert.equal(await micState(page), "true");
  await input.fill("Черновик");
  await page.evaluate(() => { window.level.value = 0.4; });
  await page.waitForTimeout(300);
  await page.locator(".voice-exit").click();
  await page.waitForFunction(() => window.tracks.every(track => track.readyState === "ended"));
  await page.locator(".phone-history").getByText(/Ответ сервера о спросе/).waitFor();
  assert.equal(await input.inputValue(), "Черновик");
  assert.equal(await page.locator(".mic-toggle").count(), 0);
  assert.equal(uploads, 0);
});

test("chat docks its orb in the header and keeps active voice controls on one input row", async t => {
  const page = await setup(t);
  const composer = page.locator(".phone-compose");
  const input = composer.getByRole("textbox");
  const send = composer.getByRole("button", { name: "Отправить", exact: true });
  await composer.locator(".mic-toggle").waitFor();
  await composer.locator(".voice-exit").waitFor();
  assert.equal(await page.locator(".phone-header .voice-orb").count(), 0);
  await page.locator(".phone-header").getByRole("button", { name: "Откликаться за меня" }).waitFor();
  await page.locator(".orb-open").click();
  const header = page.locator(".phone-header");
  await header.getByRole("button", { name: "Вернуться к разговору" }).waitFor();
  await composer.locator(".mic-toggle").click();
  await header.getByText("Микрофон выключен").waitFor();
  assert.equal(await composer.getByRole("button").count(), 2);
  await input.fill("   ");
  assert.equal(await send.count(), 0);
  await input.fill("Где выше спрос?");
  await send.waitFor();
  const box = await input.boundingBox();
  for (const button of await composer.getByRole("button").all()) {
    const bounds = await button.boundingBox();
    assert.ok(Math.abs(bounds.y + bounds.height / 2 - box.y - box.height / 2) < 1);
  }
  await composer.locator(".voice-exit").click();
  await header.getByRole("button", { name: "Начать голосовой разговор" }).waitFor();
  assert.ok((await input.boundingBox()).width > box.width);
  await send.click();
  await page.locator(".phone-history").getByText(/Ответ сервера о спросе/).waitFor();
  assert.equal(await composer.getByRole("button").count(), 0);
});

test("exit during permission prompt releases a late stream", async t => {
  const page = await setup(t, { slowPermission: true });
  await page.waitForFunction(() => Boolean(window.grant));
  await page.locator(".voice-exit").click();
  await page.evaluate(() => window.grant());
  await page.waitForFunction(() => window.tracks[0]?.readyState === "ended");
  assert.equal(await page.evaluate(() => window.requests), 1);
});

test("voice panel stays above the ride sheet during pickup, waiting and the trip", async t => {
  const page = await setup(t, { startOnMap: true });
  await (await openFareSheet(page, "Иван")).getByRole("button", { name: /^Принять за / }).click();
  await page.locator('.ride-workspace[data-stage="pickup"]').waitFor();
  await startOnMap(page);
  for (const [stage, next] of [["pickup", "Я на месте"], ["waiting", "Начать поездку"], ["trip", null]]) {
    const screen = page.locator(`.ride-workspace[data-stage="${stage}"]`);
    await screen.waitFor();
    for (const width of [320, 360, 390]) {
      await page.setViewportSize({ width, height: 800 });
      const gap = await screen.evaluate(el =>
        el.querySelector(".ride-sheet").getBoundingClientRect().top -
        el.querySelector('.map-controls[data-voice="true"]').getBoundingClientRect().bottom);
      assert.ok(gap >= 16, `${stage}, ${width}px: gap ${gap}px`);
    }
    if (next) await screen.getByRole("button", { name: next, exact: true }).click();
  }
});

test("order cards fit the viewport, decline by command, and restart creates a fresh shift", async t => {
  for (const width of [320, 360, 1280]) {
    const page = await setup(t, { width, startOnMap: true, realCommands: true });
    const phone = page.locator(".driver-phone");
    const geometry = () => phone.locator(".ride-map-area").evaluate(el => [el.clientWidth, el.clientHeight]);
    const feed = phone.getByRole("region", { name: "Предложения пассажиров" });
    const cards = feed.getByRole("article");
    const anna = feed.getByRole("article", { name: "Заказ · Анна", exact: true });
    const before = await geometry();
    for (const name of ["Анна", "Иван", "Марина", "Алексей", "Саша", "Виктор"]) {
      assert.equal(await feed.getByRole("article", { name: "Заказ · " + name, exact: true }).count(), 1);
    }
    assert.ok(await feed.evaluate(el => el.scrollWidth <= el.clientWidth));
    await cards.last().scrollIntoViewIfNeeded();
    assert.ok(await feed.evaluate(el => el.scrollTop > 0));
    await anna.getByRole("button").click();
    await page.getByRole("dialog").locator(".demo-order-sheet-map").waitFor();
    await page.getByRole("dialog").getByRole("button", { name: "Закрыть" }).click();
    await anna.waitFor();
    await enterAssistant(page);
    const input = page.getByRole("textbox", { name: "Сообщение водителя" });
    await input.fill("Отклони заказ Анны");
    const sent = page.waitForResponse(response => response.url().endsWith("/api/voice/answer/"));
    await input.press("Enter");
    assert.ok((await sent).ok());
    await anna.waitFor({ state: "detached" });
    await page.getByRole("button", { name: "К карте заказов" }).click();
    assert.deepEqual(await geometry(), before);

    const shiftResponse = () => page.waitForResponse(response => new URL(response.url()).pathname === "/api/demo/replay/"
      && response.request().method() === "POST");
    const prepared = shiftResponse();
    await page.goto(new URL("/replay/?shift=65266", page.url()).href);
    const first = await (await prepared).json();
    assert.equal(typeof first.state.replay.started_at, "number");
    const restarted = shiftResponse();
    await page.getByRole("button", { name: "Начать заново" }).click();
    const second = await (await restarted).json();
    assert.notEqual(second.session, first.session);
    assert.equal(second.state.replay.shift_id, first.state.replay.shift_id);
    assert.equal(typeof second.state.replay.started_at, "number");
  }
});

test("driver can postpone a break or pause the shift after reporting fatigue", async t => {
  for (const [command, expected] of [["Напомни через 30 минут", "Напомню через полчаса"], ["Поставь смену на паузу", "Смена на паузе"]]) {
    const page = await setup(t, { startOnMap: true, realCommands: true });
    const origin = new URL(page.url()).origin;
    const session = await page.evaluate(() => sessionStorage.getItem("drive-demo-ride"));
    assert.ok(session);
    const feed = origin + "/api/demo/feed/" + session + "/";
    const open = async () => {
      const response = await page.request.put(feed);
      assert.ok(response.ok());
      return (await response.json()).state;
    };
    const turn = async (transcript, revision) => {
      const response = await page.request.post(origin + "/api/voice/answer/", {data: {
        transcript, demo: { session, revision, request_id: require("node:crypto").randomUUID() },
      }});
      assert.ok(response.ok());
      return response.json();
    };
    const advised = await turn("Я устала", (await open()).revision);
    assert.match(advised.answer, /сделать перерыв/u);
    await page.reload({ waitUntil: "domcontentloaded" });
    assert.equal(await page.evaluate(() => sessionStorage.getItem("drive-demo-ride")), session);
    const reopened = await open();
    assert.equal(reopened.revision, advised.state.revision);
    const answer = await turn(command, reopened.revision);
    assert.ok(answer.answer.includes(expected), answer.answer);
    if (command.includes("паузу")) assert.equal((await open()).work_state, "paused");
    else assert.equal((await open()).break_due, false);
  }
});
test("district drive hides the header, filters and bottom navigation until the driver cancels the route", async t => {
  const page = await setup(t, { startOnMap: true, waitForAvatar: true });
  const nav = page.getByRole("navigation", { name: "Разделы приложения" });
  await nav.waitFor();
  const url = new URL(page.url());
  url.searchParams.set("district", "Центр");
  await page.goto(url.href, { waitUntil: "domcontentloaded" });
  const cancel = page.getByRole("button", { name: "Отменить маршрут" });
  await cancel.waitFor();
  assert.equal(await page.locator(".demo-driver-header, .demo-driver-filters, .demo-driver-footer, .demo-device-top").count(), 0);
  await cancel.click();
  await cancel.waitFor({ state: "hidden" });
  await nav.getByRole("button", { name: "Лента заказов" }).waitFor();
  await page.getByRole("switch", { name: "Уведомления о новых заказах" }).waitFor();
  await page.getByRole("group", { name: "Тип заказов" }).waitFor();
});

test("district drive uses the full smart notice while busy and continues after a skip", async t => {
  const page = await setup(t, { startOnMap: true, waitForAvatar: true });
  const url = new URL(page.url());
  url.searchParams.set("district", "Центр");
  await page.goto(url.href, { waitUntil: "domcontentloaded" });
  await page.getByRole("button", { name: "Отменить маршрут" }).waitFor();
  const notice = page.getByRole("dialog", { name: "Новый заказ" });
  await notice.waitFor({ timeout: 30000 });
  await notice.locator(".demo-order-sheet-map").waitFor();
  await notice.getByRole("button", { name: "Голосовой помощник" }).waitFor();
  assert.equal(await notice.locator(".demo-order-countdown").count(), 1);
  const accept = notice.getByRole("button", { name: /^Принять за/ });
  const passengerFare = Number((await accept.innerText()).match(/\d+/)[0]);
  const fareOptions = notice.getByRole("group", { name: "Предложить свою цену" });
  assert.equal(await fareOptions.getByRole("button", { name: "Ввести свою сумму" }).count(), 1);
  for (const label of await fareOptions.getByRole("button", { name: /^\d+ ₽$/ }).allTextContents()) {
    assert.ok(parseInt(label, 10) > passengerFare);
  }
  await notice.getByRole("button", { name: "Пропустить" }).click();
  await notice.waitFor({ state: "hidden" });
  await page.getByRole("button", { name: "Отменить маршрут" }).waitFor();
  await notice.waitFor({ timeout: 30000 });
  await notice.getByRole("button", { name: /^Принять за/ }).click();
  await page.getByText("Двигайтесь к пассажиру", { exact: true }).waitFor();
});

test("driver confirms the trip and rates the order from the feed", async t => {
  const page = await setup(t, { width: 360, startOnMap: true, waitForAvatar: true });
  const button = name => page.getByRole("button", { name, exact: true });
  await page.locator(".demo-order-row-trigger").first().click();
  await page.getByRole("dialog").getByRole("button", { name: /^Принять за/ }).click();
  await page.getByText("Предложение отправлено", { exact: true }).waitFor();
  await page.getByText("Двигайтесь к пассажиру", { exact: true }).waitFor();
  await page.getByRole("timer").waitFor();
  await button("Отменить поездку").click();
  const cancel = page.getByRole("dialog", { name: "Почему вы отменили заказ?" });
  await cancel.getByRole("button", { name: "Неверный адрес" }).waitFor();
  await cancel.getByRole("button", { name: "Отмена", exact: true }).click();
  await button("Развернуть детали").click();
  await button("Уточнить место встречи").click();
  assert.equal(await page.getByRole("textbox", { name: "Сообщение пассажиру" }).inputValue(), "У какого входа вы ждёте?");
  await button("Вернуться к заказу").click();
  await button("Я на месте").click();
  await page.getByRole("img", { name: "Ждём пассажира" }).waitFor();
  await button("Чат с пассажиром").click();
  await button("Я на месте").click();
  await button("Отправить пассажиру").click();
  await page.getByRole("log").getByText(/Я на месте/).waitFor();
  await button("Вернуться к заказу").click();
  await button("Начать поездку").click();
  await page.getByText("Двигайтесь к месту назначения", { exact: true }).waitFor();
  await button("Завершить поездку").click();
  const confirmation = page.getByRole("dialog", { name: "Вы выполнили заказ?" });
  await confirmation.getByRole("button", { name: "Нет", exact: true }).click();
  await page.getByRole("dialog", { name: /когда довезёте/ }).getByRole("button", { name: "Закрыть" }).click();
  await button("Завершить поездку").click();
  await confirmation.getByRole("button", { name: "Да", exact: true }).click();
  const rating = page.getByRole("dialog", { name: "Оцените заказ" });
  await rating.waitFor();
  assert.equal(await rating.getByRole("group", { name: "Оценка заказа" }).getByRole("button").count(), 5);
  await rating.getByRole("button", { name: "5 из 5" }).click();
  await page.getByText("Спасибо за оценку", { exact: true }).waitFor();
  await page.locator('.ride-workspace[data-stage="offer"]').waitFor();
  await page.getByRole("article", {name: "Заказ · Иван"}).waitFor();
  assert.equal(await rating.count(), 0);
});
async function optInToVoiceAdvice(page) {
  const availability = page.getByRole("switch", { name: "Уведомления о новых заказах" });
  if (await availability.getAttribute("aria-checked") === "false") await availability.click();
  await page.waitForFunction(() => document.querySelector(".demo-driver-status")?.getAttribute("aria-checked") === "true");
  await page.getByRole("button", { name: "Настройки", exact: true }).click();
  await page.getByRole("checkbox", { name: "Голосовые советы между разговорами" }).check();
  await page.getByRole("dialog").getByRole("button", { name: "Закрыть" }).click();
}
async function assertEventually(check, timeout = 10000) {
  const end = Date.now() + timeout;
  do {
    if (check()) return;
    await new Promise(resolve => setTimeout(resolve, 100));
  } while (Date.now() < end);
  assert.fail("Expected relocation speech after voice advice was explicitly enabled");
}
async function checkParkRelocation(t, confirmation) {
  const page = await browser.newPage({ viewport: { width: 360, height: 800 } });
  t.after(() => page.close());
  await page.goto(new URL("/#demo", process.env.VOICE_TEST_URL || "http://localhost:3000").href);
  await page.route("**/api/voice/synthesize/**", route => route.fulfill({
    contentType: "audio/mpeg",
    path: require("node:path").join(__dirname, "../public/voice/006c839cb1aefe74cc9acf29.mp3"),
  }));
  const button = name => page.getByRole("button", { name, exact: true });

  await page.getByRole("article", { name: "Заказ · Павел", exact: true }).getByRole("button").click();
  await page.getByRole("dialog").getByRole("button", { name: /^Принять за/ }).click();
  await button("Я на месте").click();
  await button("Начать поездку").click();
  await button("Завершить поездку").click();
  await page.getByRole("dialog", { name: "Вы выполнили заказ?" }).getByRole("button", { name: "Да", exact: true }).click();
  const adviceRequests = [];
  page.on("request", req => {
    if (req.url().includes("/synthesize/")) adviceRequests.push(req.postDataJSON()?.text ?? "");
  });
  await page.getByRole("dialog", { name: "Оцените заказ" }).getByRole("button", { name: "Пропустить" }).click();
  const smartOffer = page.getByRole("dialog", { name: "Новый заказ", exact: true });
  await page.addLocatorHandler(smartOffer, async dialog => {
    await dialog.getByRole("button", { name: "Пропустить", exact: true }).click();
  });
  await optInToVoiceAdvice(page);
  await assertEventually(() => adviceRequests.some(value => value.includes("Выше спрос в районе «Центр»")));
  assert.equal(await button("Отменить маршрут").count(), 0);
  if (confirmation === "Поехать") {
    const tracePath = process.env.VOICE_QA_RELOCATION_TRACE;
    const responses = [];
    const observe = response => {
      if (!new URL(response.url()).pathname.includes("/api/demo/")) return;
      responses.push(response.json().then(({ state }) => ({
        path: new URL(response.url()).pathname,
        method: response.request().method(),
        status: response.status(),
        revision: state?.revision,
        stage: state?.stage,
        demand: state?.demand,
        relocation: state?.zone_advice,
      })).catch(() => ({ status: response.status() })));
    };
    if (tracePath) {
      await page.context().tracing.start({ screenshots: true, snapshots: true });
      page.on("response", observe);
    }
    try {
      await button("Заказы по пути").click();
      const route = page.getByRole("dialog", { name: "Заказы по пути" });
      await route.getByRole("textbox", { name: "Адрес назначения" }).fill("Центр");
      await route.getByRole("button", { name: confirmation }).click();
      await button("Выключить заказы по пути").waitFor();
      if (tracePath) await page.context().tracing.stop();
    } catch (error) {
      if (tracePath) {
        await page.context().tracing.stop({ path: tracePath + ".zip" });
        writeFileSync(tracePath + ".json", JSON.stringify(await Promise.all(responses), null, 2));
      }
      throw error;
    } finally {
      page.off("response", observe);
    }
  } else {
    await enterAssistant(page);
    const input = page.getByRole("textbox", { name: "Сообщение водителя" });
    await input.fill(confirmation);
    await input.press("Enter");
    await button("Отменить маршрут").waitFor();
  }
  if (confirmation === "Поехать") {
    await page.locator(".enroute-control").getByText("Центр", { exact: true }).waitFor();
  } else {
    await page.getByText("В район «Центр»", { exact: true }).waitFor();
  }
}

test("after a park dropoff the driver can take the suggested route by button", t => checkParkRelocation(t, "Поехать"));
test("after a park dropoff the assistant understands Поехали туда", t => checkParkRelocation(t, "Поехали туда"));

// Expected estimates use the imported case archive (zone_demand and zone_distances).
for (const [order, title, voice] of [["54077", "Лучше переехать в зону 12", false], ["54077", "Лучше переехать в зону 12", true], ["411236", "Лучше остаться в зоне 14", false]]) {
  test(`CSV shift 65266 gives relocation advice after order ${order}${voice ? " by voice" : ""}`, { skip: !process.env.DRIVEE_TEST_ARCHIVE }, async t => {
    const page = await setup(t, { startOnMap: true, waitForAvatar: true, realCommands: true });
    await page.goto(new URL("/replay/?shift=65266", page.url()).href);
    const button = name => page.getByRole("button", { name, exact: true });

    await page.getByRole("article", { name: `Заказ · Заказ №${order}`, exact: true }).getByRole("button").click();
    await page.getByRole("dialog").getByRole("button", { name: /^Принять за/ }).click();
    await button("Я на месте").click();
    await button("Начать поездку").click();
    await button("Завершить поездку").click();
    await page.getByRole("dialog", { name: "Вы выполнили заказ?" }).getByRole("button", { name: "Да", exact: true }).click();
    const rating = page.getByRole("dialog", { name: "Оцените заказ" });
    const spoken = order === "54077" ? "Рекомендую зону 12" : "Останься в зоне 14";
    const speech = page.waitForRequest(req => req.url().includes("/synthesize/") &&
      req.postDataJSON()?.text?.includes(spoken));
    await rating.getByRole("button", { name: order === "54077" ? "Пропустить" : "5 из 5" }).click();
    await optInToVoiceAdvice(page);
    await speech;
    if (order === "54077") {
      if (voice) {
        await enterAssistant(page);
        const input = page.getByRole("textbox", { name: "Сообщение водителя" });
        await input.fill("Поехали туда");
        await input.press("Enter");
      } else {
        await button("Заказы по пути").click();
        const route = page.getByRole("dialog", { name: "Заказы по пути" });
        await route.getByRole("textbox", { name: "Зона назначения" }).fill("12");
        await route.getByRole("button", { name: "Поехать" }).click();
      }
      await page.locator(".enroute-control").getByText("Зона 12", { exact: true }).waitFor();
    }
  });
}

test("CSV demand question opens zone demand and searches the suggested zone", { skip: !process.env.DRIVEE_TEST_ARCHIVE }, async t => {
  const page = await setup(t, { startOnMap: true, waitForAvatar: true, realCommands: true });
  await page.goto(new URL("/replay/?shift=65266", page.url()).href);
  await enterAssistant(page);
  const input = page.getByRole("textbox", { name: "Сообщение водителя" });
  await input.fill("Где сейчас больше заказов?");
  await input.press("Enter");
  const demand = page.getByRole("article", { name: "Спрос по зонам" });
  const text = await demand.getByRole("status").filter({ hasText: /Зона \d+/u }).innerText();
  const zone = text.match(/Зона \d+/u)?.[0];
  assert.ok(zone, text);
  await demand.getByRole("button", { name: "Искать заказы по пути" }).click();
  await page.locator(".enroute-control").getByText(zone, { exact: true }).waitFor();
  await page.getByRole("button", { name: "Выключить заказы по пути" }).click();
  await page.getByRole("button", { name: "Открыть карту спроса" }).click();
  await demand.getByRole("button", { name: "Через полчаса" }).click();
  await demand.getByRole("status").filter({ hasText: /через полчаса/i }).waitFor();
});

test("360px order flow changes shortcuts and requires confirmation before a demo passenger message", async t => {
  const page = await setup(t, { width: 360, startOnMap: true });
  const card = page.getByRole("article", { name: "Демозаказ" });
  const suggestions = page.getByRole("group", { name: "Быстрые вопросы" });
  const offer = page.getByRole("article", { name: "Заказ · Анна" });
  await offer.getByText("500 ₽", { exact: true }).waitFor();
  await offer.getByText("1,2 км").waitFor();
  await enterAssistant(page);
  assert.deepEqual(await suggestions.getByRole("button").allTextContents(), [
    "Начнём смену", "Откликайся сама от 600 рублей", "Какой заказ лучше?", "Где выше спрос?",
    "Сколько я заработал?", "Подведи итоги смены", "Какие события сегодня?",
  ]);
  assert.equal(await card.count(), 0);
  await page.getByRole("button", { name: "К карте заказов" }).click();
  await proposeFare(page, "Анна", 550);
  await page.getByRole("region", { name: "Принятый заказ" }).waitFor();
  await card.getByText("550 ₽", { exact: true }).waitFor();
  await page.getByRole("button", { name: "Чат с пассажиром" }).click();
  await page.getByRole("heading", { name: "Анна" }).waitFor();
  await page.getByRole("button", { name: "Вернуться к заказу" }).click();
  await enterAssistant(page);
  const notify = suggestions.getByRole("button", { name: /Сообщить пассажиру/ });
  await notify.click();
  await page.getByRole("log").getByText(/Здравствуйте! Я на месте/).waitFor();
  await suggestions.getByRole("button", { name: "Отмена" }).click();
  await page.getByRole("log").getByText(/Отменено/).waitFor();
  await notify.click();
  await suggestions.getByRole("button", { name: "Отправь", exact: true }).click();
  await page.getByText(/Сообщение отправлено в демо:/).waitFor();
  assert.equal(await notify.count(), 0);
  assert.equal(await page.evaluate(() => window.requests), 2);
  await page.getByRole("button", { name: "К карте заказов" }).click();
  await page.getByRole("button", { name: "Чат с пассажиром" }).click();
  const passengerHistory = page.getByRole("log", { name: "Сообщения пассажиру" });
  await passengerHistory.getByText(/Здравствуйте! Я на месте/).waitFor();
  assert.equal(await passengerHistory.locator("p").count(), 1);
  await page.getByRole("textbox", { name: "Сообщение пассажиру" }).fill("Слева от входа.");
  await page.getByRole("button", { name: "Отправить пассажиру" }).click();
  await passengerHistory.getByText(/Слева от входа/).waitFor();
  await page.getByRole("button", { name: "Вернуться к заказу" }).click();
  await card.getByText("550 ₽", { exact: true }).waitFor();
  await enterAssistant(page);
  assert.equal(await page.locator(".phone-history").getByText(/Слева от входа/).count(), 0);

  await page.locator(".orb-return").click();
  const form = page.locator(".phone-compose");
  const metrics = await form.evaluate(form => {
    const input = form.querySelector("input");
    const style = getComputedStyle(input);
    const context = document.createElement("canvas").getContext("2d");
    context.font = style.font;
    const rect = input.getBoundingClientRect();
    const mic = form.querySelector(".mic-toggle").getBoundingClientRect();
    const exit = form.querySelector(".voice-exit").getBoundingClientRect();
    return {
      viewport: innerWidth, pageWidth: document.documentElement.scrollWidth,
      available: input.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight),
      required: context.measureText(input.placeholder).width,
      inOrder: rect.right <= mic.left && mic.right <= exit.left,
      oneRow: Math.abs(rect.y + rect.height / 2 - exit.y - exit.height / 2) < 1,
    };
  });
  assert.equal(metrics.viewport, 360);
  assert.equal(metrics.pageWidth, 360);
  assert.ok(metrics.available >= metrics.required && metrics.inOrder && metrics.oneRow, JSON.stringify(metrics));
  t.diagnostic(`360px: placeholder needs ${metrics.required.toFixed(1)}px; available ${metrics.available}px`);
});

test("permission denial offers an explicit retry and text still works", async t => {
  const page = await setup(t, { denied: true });
  await page.getByText("Микрофон выключен", { exact: true }).waitFor();
  assert.equal(await micState(page), "false");
  await page.waitForTimeout(400);
  assert.equal(await page.evaluate(() => window.requests), 1);
  await page.locator(".mic-toggle").click();
  await page.waitForFunction(() => window.requests === 2);
  await page.locator(".phone-compose input").fill("Где спрос?");
  await page.locator(".phone-compose input").press("Enter");
  await page.getByRole("button", { name: "Перейти в переписку" }).click();
  await page.locator(".phone-history").getByText(/Ответ сервера о спросе/).waitFor();
});

test("rapid mute changes while permission is pending never attach an obsolete track", async t => {
  const page = await setup(t, { slowPermission: true });
  await page.waitForFunction(() => Boolean(window.grant));
  await page.evaluate(() => { window.firstGrant = window.grant; });
  const mic = page.locator(".mic-toggle");
  await mic.click();
  await mic.click();
  await page.waitForFunction(() => window.requests === 2);
  await page.evaluate(() => window.grant());
  await page.getByText("Слушаю вас", { exact: true }).waitFor();
  await page.evaluate(() => window.firstGrant());
  await page.waitForFunction(() => window.tracks.length === 2 && window.tracks[1].readyState === "ended");
  assert.equal(await page.evaluate(() => window.tracks[0].readyState), "live");
  await mic.click();
  await page.waitForFunction(() => window.tracks.every(track => track.readyState === "ended"));
  assert.equal(await micState(page), "false");
});

test("the chat shows plain text and uses the voice version for both playback modes", async t => {
  const page = await setup(t, { startInChat: true });
  const answer = "Подача — 800 м.";
  const speech = "[спокойно] Подача — восемьсот метров.";
  await page.route("**/api/voice/answer/**", route => route.fulfill({
    json: { answer, tts_text: speech, status: "ok" },
  }));
  await page.route("**/api/voice/synthesize/**", route => route.fulfill({
    contentType: "audio/mpeg", body: Buffer.from("test audio"),
  }));

  const input = page.getByRole("textbox", { name: "Сообщение водителя" });
  await input.fill("Далеко подавать?");
  await input.press("Enter");
  await page.getByRole("log").getByText(answer, { exact: false }).waitFor();
  assert.equal(await page.getByRole("log").getByText(speech, { exact: false }).count(), 0);
  const manualPlayback = page.waitForRequest("**/api/voice/synthesize/**");
  await page.getByRole("button", { name: "Прослушать ответ" }).click();
  assert.equal((await manualPlayback).postDataJSON().text, speech);

  await page.getByRole("button", { name: "Начать голосовой разговор" }).click();
  const automaticPlayback = page.waitForRequest("**/api/voice/synthesize/**");
  await input.fill("Повтори расстояние.");
  await input.press("Enter");
  assert.equal((await automaticPlayback).postDataJSON().text, speech);
});

test("partial provider answer is shown as failure and never synthesized", async t => {
  const page = await setup(t);
  await page.route("**/api/voice/answer/**", route => route.fulfill({
    json: { answer: "Резервный ответ", status: "partial" },
  }));
  let syntheses = 0;
  page.on("request", request => { if (request.url().includes("/api/voice/synthesize/")) syntheses++; });
  await page.locator(".phone-compose input").fill("Проверка");
  await page.locator(".phone-compose input").press("Enter");
  await page.locator(".orb-open").click();
  await page.getByRole("log").getByText(/Не удалось получить ответ/).waitFor();
  assert.equal(await page.getByText("Резервный ответ").count(), 0);
  assert.equal(syntheses, 0);
});
