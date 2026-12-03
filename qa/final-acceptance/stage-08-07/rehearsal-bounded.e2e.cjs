const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { chromium } = require("playwright");
const { test } = require("node:test");
const { setTimeout: delay } = require("node:timers/promises");
const [clip] = require("../../../frontend/public/voice/greetings.json");

const origin = "http://localhost:3181";
const root = path.join(__dirname, "../../../");
const expectation = require("./expected.json");
const schedule = expectation.commands;
const fixture = ["feed_snapshots","orders","smart_notifications","zone_distances"].map(name =>
  path.join(__dirname, "fixture", name+".csv"));

async function run(kind) {
  const timer = new AbortController();
  const pause = ms => delay(Math.max(0, ms), undefined, {signal: timer.signal});
  const withCommands = kind === "commands";
  const out = path.join(__dirname, "run");
  fs.mkdirSync(out, {recursive: true});
  const browser = await chromium.launch({channel: "msedge"});
  const audit = {kind, advice: [], snapshots: [], commands: [], audio: [], requests: [], errors: []};
  let transcript = "";
  let wallStart = Date.now();
  function age() { return Math.round(Date.now() - wallStart); }
  try {
    const context = await browser.newContext({viewport: {width: 390, height: 844}});
    const page = await context.newPage();
    await page.exposeBinding("scoreQaAudio", (_, stamp) => audit.audio.push(stamp));
    await page.addInitScript(() => {
      const NativeAudio = window.Audio;
      window.Audio = class extends NativeAudio {
        constructor(...args) {
          super(...args);
          this.addEventListener("playing", () => window.scoreQaAudio({epoch_ms: Date.now(), paused: this.paused}));
        }
      };
      navigator.mediaDevices.getUserMedia = async constraints => {
        if (constraints.audio?.channelCount === 1) throw new DOMException("Wake test is separate", "NotAllowedError");
        const context = window.scoreQaContext ??= new AudioContext();
        await context.resume();
        const tone = context.createOscillator(), gain = context.createGain();
        const output = context.createMediaStreamDestination();
        gain.gain.value = 0;
        tone.connect(gain).connect(output);
        tone.start();
        window.scoreQaGain = gain.gain;
        return output.stream;
      };
    });
    await page.route("**/api/voice/synthesize/**", route => route.fulfill({
      path: path.join(root, "frontend/public", clip.url.slice(1)), contentType: "audio/mpeg",
    }));
    await page.route("**/api/voice/transcribe/**", route => route.fulfill({
      json: {transcript, model: "fixture", stt_latency_ms: 0},
    }));
    const responseTasks = [];
    page.on("response", response => {
      const url = new URL(response.url());
      if (url.origin !== origin || !url.pathname.startsWith("/api/")) return;
      const req = response.request();
      const body = req.method() === "POST" && url.pathname === "/api/demo/recommendation/" ? req.postDataJSON() : undefined;
      audit.requests.push({at_ms:age(), path:url.pathname.replace(/[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}/g, "{session}"),
        method:req.method(), status:response.status(), retry_after:response.headers()["retry-after"] ?? null,
        kind:body?.audio_started ? "audio_started" : body?.release ? "release" : body?.validate_only ? "validate" : body?.candidate ? "claim" : undefined});
    });
    page.on("response", response => {
      if (!response.url().endsWith("/api/demo/recommendation/")) return;
      const body = response.request().postDataJSON() || {};
      const at = age();
      const stage = body.audio_started ? "audio_started" : body.release ? "release" : body.candidate ? "claim" : "proposal";
      const task = (response.status() === 200 ? response.json().catch(() => ({})) : Promise.resolve({})).then(value => {
        audit.advice.push({at_ms: at, epoch_ms: wallStart + at, status: response.status(), stage,
          order: value.order || body.candidate, source: (value.deadline || body.candidate_deadline) ? "notice" : "feed",
          version: value.order_version || body.order_version, bid: value.bid || body.bid,
          claim: value.claim || body.audio_started || body.release});
      });
      responseTasks.push(task);
    });
    await page.goto(origin + "/replay/");
    await page.locator("#final-upload input[multiple]").setInputFiles(fixture);
    const prepared = page.waitForResponse(response => response.request().method() === "POST" &&
      new URL(response.url()).pathname === "/api/demo/replay/final/");
    await page.getByRole("button", {name: "Подготовить смену", exact: true}).click();
    const upload = await prepared;
    assert.equal(upload.status(), 201);
    audit.session = (await upload.json()).session;
    const endpoint = origin + "/api/demo/replay/" + audit.session + "/";
    const snapshot = async () => {
      const response = await page.request.get(endpoint, {timeout: 6500});
      assert.equal(response.status(), 200);
      const {state} = await response.json();
      return state;
    };
    assert.equal((await snapshot()).replay.started_at, null);
    await page.getByRole("button", {name:"Запустить смену", exact:true}).click();
    let state = await snapshot();
    if (state.replay.started_at === null) {
      await pause(250);
      state = await snapshot();
    }
    assert.ok(state.replay.started_at);
    wallStart = state.replay.started_at * 1000;
    audit.server_start = state.replay.started_at;
    const eventOffsets = [1,30,65,95,129,160,193,240,257,286,321,353,418,481,544,574,599];
    const snapshotTask = (async () => {
      for (const offset of eventOffsets) {
        await pause(wallStart + offset * 1000 - Date.now());
        const current = await snapshot();
        const settings = current.earnings;
        const mode = {city_only: settings.city_only, max_pickup: settings.max_pickup,
          max_pickup_m: settings.max_pickup_m, min_fare: settings.min_fare,
          enabled: settings.enabled, configuring: settings.configuring};
        const candidates = current.visible.map(id => {
          const order = current.orders[id];
          const terms = item => ({
            fare: item.fare, pickup_m: item.pickup_m, pickup_minutes: item.pickup_minutes,
            potential_hourly: 60 * item.fare / Math.max(1, item.pickup_minutes + order.trip_minutes),
          });
          return {id, version: current.order_versions[id], trip_minutes: order.trip_minutes,
            feed: current.feed_ids.includes(id) ? terms(order) : null,
            notice: current.notification_ids.includes(id) ? terms(order.notification_terms || order) : null,
            notice_deadline: order.notification_expires_at_ms};
        });
        audit.snapshots.push({scheduled_s: offset, at_ms: age(), stage: current.stage, state: current.work_state,
          mode, candidates, ended: current.replay_ended});
      }
    })();
    function project(state) {
      return {stage:state.stage, order:state.order, revision:state.revision, offer:state.earnings.offer,
        city_only:state.earnings.city_only, visible:state.visible, completed_fares:state.completed_fares,
        score:state.earnings.total, price:state.price, ended:state.replay_ended};
    }
    const commandTask = (async () => {
      if (!withCommands) return;
      for (const spec of schedule) {
        const {number, at_s, text, prior_initiative} = spec;
        await pause(wallStart + at_s * 1000 - Date.now());
        const entry={number, scheduled_s:at_s, text, attempts:0};
        audit.commands.push(entry);
        fs.writeFileSync(path.join(out, "commands-progress.json"), JSON.stringify(audit.commands, null, 2));
        try {
          if (prior_initiative) {
            const prefix = "drive-demo-log-" + audit.session + ":";
            const heard = await page.evaluate(({prefix, order}) =>
              Object.keys(localStorage).some(key => key.startsWith(prefix) &&
                JSON.parse(localStorage.getItem(key)).assistantSegments?.some(event =>
                  event.action === "recommend" && event.order_id === order)), {prefix,order:prior_initiative});
            if (!heard) throw new Error("Missing required prior audible recommendation");
          }
          await page.locator('.assistant-entry [data-avatar-state="listening"]').waitFor({timeout: 7500});
          entry.before = project(await snapshot());
          transcript = text;
          const ready = page.waitForRequest(request => request.url().includes("/api/voice/answer") &&
            request.postDataJSON()?.transcript === text, {timeout: 12000});
          void ready.catch(() => {});
          entry.attempts++;
          await page.evaluate(() => {
            const at = window.scoreQaContext.currentTime;
            window.scoreQaGain.setValueAtTime(.4, at);
            window.scoreQaGain.setValueAtTime(0, at + .65);
          });
          const request = await ready;
          entry.submitted_at_ms = age();
          const payload = request.postDataJSON();
          entry.spoken_order = payload.demo?.spoken_order;
          entry.request_id = payload.demo?.request_id;
          const responded = await Promise.race([request.response(), pause(2600).then(() => null)]);
          entry.http = responded?.status();
          if (responded) await Promise.race([responded.finished(), pause(1600)]);
          await pause(950);
          entry.after = project(await snapshot());
          entry.after_at_ms = age();
        } catch (error) {
          entry.error = String(error).split("\n")[0];
        } finally {
          fs.writeFileSync(path.join(out, "commands-progress.json"), JSON.stringify(audit.commands, null, 2));
        }
      }
    })();
    await Promise.all([snapshotTask, commandTask]);
    await pause(wallStart + 600000 - Date.now());
    for (let attempts = 0; attempts < 50; attempts++) {
      state = await snapshot();
      if (state.replay_ended) break;
      await pause(100);
    }
    audit.server_replay_ended = state.replay_ended;
    audit.end_ms = state.snapshot_at_ms - wallStart;
    audit.final_preferences = {
      city_only: state.earnings.city_only, min_fare: state.earnings.min_fare,
      max_pickup_m: state.earnings.max_pickup_m,
    };
    await page.goto(origin + "/logs/?session=" + audit.session);
    const exportStart = performance.now();
    const download = page.waitForEvent("download", {timeout: 12000});
    await page.getByRole("button", {name: "Скачать LEDOROOB_log.csv", exact:true}).click({timeout: 12000});
    const result = await download;
    assert.equal(result.suggestedFilename(), "LEDOROOB_log.csv");
    await result.saveAs(path.join(out, "LEDOROOB_log.csv"));
    audit.journal_timing = await page.evaluate(session => {
      const prefix = "drive-demo-log-" + session + ":";
      return Object.keys(localStorage).filter(key => key.startsWith(prefix)).map(key => {
        const {id, driver, assistantSegments, timing} = JSON.parse(localStorage.getItem(key));
        return {id, driver_ms: driver?.real, audio_ms: assistantSegments?.map(segment => segment.real), timing};
      });
    }, audit.session);
    await Promise.race([Promise.allSettled(responseTasks), pause(1800)]);
    audit.download_name = result.suggestedFilename();
    audit.final_export_ms = performance.now() - exportStart;
    assert.equal(audit.server_replay_ended,true);
  } finally {
    timer.abort();
    fs.writeFileSync(path.join(out, "diagnostics.json"), JSON.stringify(audit, null, 2));
    await browser.close();
  }
}

test("actual 600-second contest with numbered mock commands", {timeout: 750000}, () => run("commands"));
