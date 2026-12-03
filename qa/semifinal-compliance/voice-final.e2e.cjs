const assert = require("node:assert/strict");
const { createHash, randomUUID } = require("node:crypto");
const { execFileSync } = require("node:child_process");
const { mkdirSync, readFileSync, writeFileSync } = require("node:fs");
const { join, relative } = require("node:path");
const { test } = require("node:test");
const { chromium } = require("playwright");
const ts = require("typescript");
const [clip] = require("../../frontend/public/voice/greetings.json");

const origin = "http://localhost:3181";
const root = join(__dirname, "../..");
const fullWindow = process.env.VOICE_QA_WALL_END === "1";
const interruptAdvice = process.env.VOICE_QA_INTERRUPT === "1";
const multiOrder = process.env.VOICE_QA_MULTI === "1";
const wordBid = process.env.VOICE_QA_WORD_BID === "1";
const output = process.env.VOICE_QA_ARTIFACT_DIR || __dirname;
const stage53 = process.env.VOICE_QA_ARTIFACT_DIR || join(__dirname, "stage-05-03");
const manifestOutput = process.env.VOICE_QA_MANIFEST_DIR;
const sha256 = bytes => createHash("sha256").update(bytes).digest("hex");

async function saveRunManifest(download, prepared, state, files, browser) {
  const started = state.replay.started_at;
  assert.ok(Number.isFinite(started));
  const historicalStart = files.feed_snapshots.split("\n")[1].split(",")[0];
  const historicalEnd = new Date(Date.parse(historicalStart.replace(" ", "T") + "Z") + 600_000)
    .toISOString().slice(0, 19).replace("T", " ");
  mkdirSync(manifestOutput, { recursive: true });
  const packageDir = join(manifestOutput, "package");
  mkdirSync(packageDir, { recursive: true });
  const packageHashes = {};
  for (const [name, csv] of Object.entries(files)) {
    const filename = name + ".csv";
    writeFileSync(join(packageDir, filename), csv);
    packageHashes[filename] = sha256(Buffer.from(csv));
  }
  const log = join(manifestOutput, "LEDOROOB_log.csv");
  await download.saveAs(log);
  const manifest = {
    run_id: randomUUID(),
    session_id: prepared.session,
    origin: "synthetic_fixture",
    run_type: "synthetic",
    app_version: process.env.VOICE_QA_APP_VERSION
      || execFileSync("git", ["rev-parse", "HEAD"], { cwd: root, encoding: "utf8" }).trim(),
    captured_at: new Date().toISOString(),
    shift_start: historicalStart,
    shift_end: historicalEnd,
    real_start: new Date(started * 1000).toISOString().slice(0, -1),
    browser: { channel: process.env.PLAYWRIGHT_CHANNEL || "msedge", version: browser.version() },
    device: { platform: process.platform, architecture: process.arch, viewport: "390x844" },
    providers: { stt: "fixture transcript", llm: "disabled", tts: "fixture MP3" },
    label_source: null,
    reviewer: "Codex QA",
    diagnostics: [relative(manifestOutput, join(output, "mock-final-metrics.json")).replaceAll("\\", "/")],
    package_sha256: packageHashes,
    log_sha256: sha256(readFileSync(log)),
  };
  writeFileSync(join(manifestOutput, "run-manifest.json"), JSON.stringify(manifest, null, 2) + "\n");
}

test("final shift recommends twice with microphone active and binds the bid to the audible order",
  { timeout: fullWindow ? 660000 : 60000 }, async () => {
  const browser = await chromium.launch({ channel: process.env.PLAYWRIGHT_CHANNEL || "msedge" });
  try {
    const page = await browser.newPage({ viewport: { width: 390, height: 844 } });
    const files = {
      zone_distances: readFileSync(join(root, "data/zone_distances.csv"), "utf8"),
      feed_snapshots: multiOrder
        ? "ts,order_ids,pickup_m,driver_zone\n2025-12-01 10:00:00,101;102,300;300,20\n"
        : "ts,order_ids,pickup_m,driver_zone\n2025-12-01 10:00:00,101,300,20\n2025-12-01 10:00:08,102,300,20\n",
      smart_notifications: "sent_ts,order_id,pickup_m,price\n",
      orders: "order_id,created_ts,from_zone,to_zone,passenger_price,recommended_price,trip_duration_s\n" +
        "101,2025-12-01 09:59:59,20,29,500,500,180\n" +
        `102,2025-12-01 ${multiOrder ? "09:59:59" : "10:00:08"},20,30,550,550,180\n`,
    };
    const pack = Object.fromEntries(Object.entries(files).map(([name, csv]) =>
      [name, { name: name + ".csv", mimeType: "text/csv", buffer: Buffer.from(csv) }]));
    const upload = await page.request.post(origin + "/api/demo/replay/final/", { multipart: pack });
    assert.equal(upload.status(), 201, await upload.text());
    const prepared = await upload.json();
    assert.equal(prepared.state.replay.started_at, null);
    await page.addInitScript(disableSharedLog => {
      if (disableSharedLog) {
        const setItem = Storage.prototype.setItem;
        Storage.prototype.setItem = function (key, value) {
          if (this === localStorage && key.startsWith("drive-demo-log-")) {
            throw new DOMException("Test shared log storage failure", "QuotaExceededError");
          }
          return setItem.call(this, key, value);
        };
      }
      navigator.mediaDevices.getUserMedia = async constraints => {
        if (constraints.audio?.channelCount === 1) throw new DOMException("Wake test is separate", "NotAllowedError");
        const context = window.voiceQaContext ??= new AudioContext();
        await context.resume();
        const tone = context.createOscillator();
        const gain = context.createGain();
        const stream = context.createMediaStreamDestination();
        gain.gain.value = 0;
        tone.connect(gain).connect(stream);
        tone.start();
        window.voiceQaGain = gain.gain;
        return stream.stream;
      };
    }, process.env.VOICE_QA_STORAGE_FAILURE === "1");
    const syntheses = [];
    await page.route("**/api/voice/synthesize/**", async route => {
      syntheses.push(route.request().postDataJSON().text);
      await route.fulfill({ path: join(root, "frontend/public", clip.url.slice(1)), contentType: "audio/mpeg" });
    });
    let transcript = "А далеко ехать?";
    await page.route("**/api/voice/transcribe/**", route => route.fulfill({
      json: { transcript, model: "fixture", stt_latency_ms: 0 },
    }));
    const readLog = async () => {
      const source = ts.transpileModule(readFileSync(join(root, "frontend/app/demo-log.ts"), "utf8"), {
        compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 },
      }).outputText;
      return page.evaluate(async code => {
        const log = await import(URL.createObjectURL(new Blob([code], { type: "text/javascript" })));
        const current = log.readDemoLog();
        return { rows: log.logRows(current), csv: log.logCsv(current) };
      }, source);
    };
    const recommendation = async id => assert.ok(await poll(async () =>
      (await readLog()).rows.some(row => row.action === "recommend" && row.order_id === id)));
    const ready = () => page.locator('.assistant-entry [data-avatar-state="listening"]').waitFor();
    await page.goto(origin + "/replay/?final=" + prepared.session);
    await page.getByRole("button", { name: "Запустить смену" }).click();
    if (multiOrder) {
      await recommendation("102");
      await ready();
      transcript = "Назови первые два заказа";
      await page.evaluate(() => {
        const now = window.voiceQaContext.currentTime;
        window.voiceQaGain.setValueAtTime(.4, now);
        window.voiceQaGain.setValueAtTime(0, now + .65);
      });
      assert.ok(await poll(async () => (await readLog()).rows.some(row => row.action === "info" && row.order_ids?.length === 2)));
      const { csv } = await readLog();
      const rows = csv.trimEnd().split(/\r?\n/).filter(row => row.includes(",assistant,") && row.includes(",info,,заказ"));
      assert.equal(rows.length, 2);
      assert.deepEqual(new Set(rows.map(row => row.split(",")[2])), new Set(["101", "102"]));
      assert.equal(rows[0].split(",").slice(5).join(","), rows[1].split(",").slice(5).join(","));
      writeFileSync(join(stage53, "multi-order-mock.csv"), csv);
      return;
    }
    // The second recommendation may begin while the first answer is still playing.
    const secondRecommendation = interruptAdvice
      ? page.waitForResponse(response => response.url().endsWith("/api/demo/recommendation/") &&
          response.request().postDataJSON()?.candidate === "102" && response.ok())
      : null;
    secondRecommendation?.catch(() => {});
    await recommendation("101");
    await ready();
    for (const [phrase, id] of [["А далеко ехать?", "101"], [wordBid ? "Предложи пятьсот рублей" : "Бери", "102"]]) {
      if (id === "102" && interruptAdvice) {
        await secondRecommendation;
        await page.locator('.assistant-entry [data-avatar-state="speaking"]').waitFor();
        const interrupted = page.waitForRequest(request => request.url().endsWith("/api/voice/answer/") &&
          request.postDataJSON()?.transcript === transcript);
        await page.evaluate(() => {
          const now = window.voiceQaContext.currentTime;
          window.voiceQaGain.setValueAtTime(.4, now);
          window.voiceQaGain.setValueAtTime(0, now + .65);
        });
        await interrupted;
        await ready();
        const artifact = await readLog();
        assert.deepEqual(artifact.rows.filter(row => row.action === "recommend").map(row => row.order_id), ["101"]);
        writeFileSync(join(output, "mock-final-interrupted-log.csv"), artifact.csv);
        return;
      }
      if (id === "102") await recommendation(id);
      await ready();
      transcript = phrase;
      const answered = page.waitForRequest(request => request.url().endsWith("/api/voice/answer/")
        && request.postDataJSON()?.transcript === phrase);
      await page.evaluate(() => {
        const now = window.voiceQaContext.currentTime;
        window.voiceQaGain.setValueAtTime(.4, now);
        window.voiceQaGain.setValueAtTime(0, now + .65);
      });
      const request = await answered;
      assert.equal(request.postDataJSON().demo.spoken_order, id);
    }
    const stateUrl = origin + "/api/demo/replay/" + prepared.session + "/";
    assert.ok(await poll(async () => {
      const state = (await (await page.request.get(stateUrl)).json()).state;
      return state.earnings.offer?.order === "102" || state.order === "102";
    }));
    await ready();
    const { csv, rows } = await readLog();
    assert.deepEqual(rows.filter(row => row.action === "recommend").map(row => row.order_id), ["101", "102"]);
    if (wordBid) {
      assert.match(csv, /,driver,102,command,500,Предложи пятьсот рублей,/u);
      writeFileSync(join(stage53, "word-bid-mock.csv"), csv);
      return;
    }
    assert.match(csv, /,driver,102,command,,Бери,\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d{3}/u);
    assert.match(csv, /,assistant,101,info,,Подача займёт около/u);
    if (fullWindow) {
      await page.goto(origin + "/logs/");
      const readState = async () => (await (await page.request.get(stateUrl)).json()).state;
      const state = await readState();
      const end = state.replay.started_at * 1000 + 600_000;
      await page.waitForTimeout(Math.max(0, end - state.snapshot_at_ms - 1500));
      const before = await readState();
      assert.equal(before.replay_ended, false);
      assert.equal(before.replay.started_at, state.replay.started_at);
      let after = before;
      const deadline = performance.now() + 5000;
      while (after.snapshot_at_ms < end && performance.now() < deadline) {
        await page.waitForTimeout(Math.max(20, end - after.snapshot_at_ms));
        after = await readState();
      }
      assert.ok(after.snapshot_at_ms >= end, "Server clock did not reach minute ten");
      assert.equal(after.replay_ended, true);
      const download = page.waitForEvent("download");
      await page.getByRole("button", { name: "Скачать LEDOROOB_log.csv" }).click();
      const file = await download;
      assert.equal(file.suggestedFilename(), "LEDOROOB_log.csv");
      const finalLog = join(output, "mock-final-at-minute-ten.csv");
      await file.saveAs(finalLog);
      assert.match(readFileSync(finalLog, "utf8"), /,driver,102,command,,Бери,/u);
      writeFileSync(join(output, "minute-ten.json"), JSON.stringify({
        before_end_ms: before.snapshot_at_ms - end, observed_end_ms: after.snapshot_at_ms - end,
        filename: file.suggestedFilename(), paidProviderRequests: 0,
      }, null, 2) + "\n");
    } else {
      writeFileSync(join(output, "mock-final-log.csv"), csv);
      writeFileSync(join(output, "mock-final-metrics.json"), JSON.stringify({
        recommendations: rows.filter(row => row.action === "recommend").map(({ order_id, ts, real_ts }) => ({ order_id, ts, real_ts })),
        syntheticEligibleOrders: 2, localSynthesisRequests: syntheses.length, paidProviderRequests: 0,
      }, null, 2) + "\n");
      const state = manifestOutput ? (await (await page.request.get(stateUrl)).json()).state : null;
      await page.goto(origin + "/logs/");
      await page.getByRole("button", { name: "Скачать LEDOROOB_log.csv" }).waitFor();
      await page.context().setOffline(true);
      const offlineDownload = page.waitForEvent("download");
      await page.getByRole("button", { name: "Скачать LEDOROOB_log.csv" }).click();
      const offlineFile = await offlineDownload;
      assert.equal(offlineFile.suggestedFilename(), "LEDOROOB_log.csv");
      await offlineFile.saveAs(join(output, "mock-final-offline-log.csv"));
      if (manifestOutput) await saveRunManifest(offlineFile, prepared, state, files, browser);
      assert.match(readFileSync(join(output, "mock-final-offline-log.csv"), "utf8"), /,driver,102,command,,Бери,/u);
    }
  } finally {
    await browser.close();
  }
});

async function poll(check) {
  for (let attempt = 0; attempt < 120; attempt++) {
    if (await check()) return true;
    await new Promise(resolve => setTimeout(resolve, 100));
  }
  return false;
}
