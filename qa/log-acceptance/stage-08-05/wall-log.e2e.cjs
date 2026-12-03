const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { chromium } = require("playwright");
const { test } = require("node:test");
const { setTimeout: delay } = require("node:timers/promises");
const [clip] = require("../../../frontend/public/voice/greetings.json");

const origin = "http://localhost:3181";
const root = path.join(__dirname, "../../../");
const windows = [0, 65, 130, 195, 260, 325, 430, 500, 565];
const schedule = [
  ...windows.slice(0, 6).map(offset => [offset + 12, offset === 65 ? "Назови первые два заказа" : "А далеко ехать?"]),
  [332, "Ставь пятьсот пятьдесят"], [422, "В область не беру"],
  [462, "Начинай работать"], [502, "От 650 и подача не более 1 км"],
];

const fixture = ["feed_snapshots", "orders", "smart_notifications"].map(name =>
  path.join(root, "qa/scoring-acceptance/stage-08-04/fixture", name + ".csv"));
fixture.push(path.join(root, "qa/dataset-acceptance/stage-08-02/fixture/final_shift/zone_distances.csv"));

async function run(kind) {
  const readyFile = path.join(__dirname, "frontend-quota-image.txt");
  const readyDeadline = Date.now() + 120000;
  while (!fs.existsSync(readyFile) && Date.now() < readyDeadline) await delay(500);
  assert.ok(fs.existsSync(readyFile), "final QA image ready");
  const timer = new AbortController();
  const pause = ms => delay(Math.max(0, ms), undefined, {signal: timer.signal});
  const withCommands = kind === "commands";
  const out = path.join(__dirname, "wall-" + kind);
  fs.mkdirSync(out, {recursive: true});
  const browser = await chromium.launch({channel: "msedge"});
  const audit = {kind, advice: [], snapshots: [], commands: [], audio: [], errors: []};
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
      const response = await page.request.get(endpoint);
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
    const eventOffsets = [1, 19, 66, 131, 153, 167, 196, 214, 261, 271, 285, 326, 431, 501, 566, 599];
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
    const commandTask = (async () => {
      if (!withCommands) return;
      for (const [offset, text] of schedule) {
        await pause(wallStart + offset * 1000 - Date.now());
        try {
          await page.locator('.assistant-entry [data-avatar-state="listening"]').waitFor({timeout: 7500});
          transcript = text;
          const ready = page.waitForRequest(request => request.url().includes("/api/voice/answer")
            && request.postData()?.includes(text), {timeout: 12000});
          await page.evaluate(() => {
            const at = window.scoreQaContext.currentTime;
            window.scoreQaGain.setValueAtTime(.4, at);
            window.scoreQaGain.setValueAtTime(0, at + .65);
          });
          await ready;
          audit.commands.push({number: schedule.findIndex(row => row[0] === offset) + 1,
            scheduled_s: offset, submitted_at_ms: age()});
        } catch (error) {
          audit.errors.push({scheduled_s: offset, cause: String(error).split("\n")[0]});
        }
      }
    })();
    const offlineTask = (async () => {
      await pause(wallStart + 122000 - Date.now());
      const tab = await page.context().newPage();
      try {
        await tab.goto(origin + "/logs/?session=" + audit.session);
        await tab.reload();
        const button = tab.getByRole("button", {name: "Скачать LEDOROOB_log.csv", exact:true});
        await button.waitFor({timeout: 10000});
        await page.context().setOffline(true);
        const exportStart = performance.now();
        const pending = tab.waitForEvent("download", {timeout: 5000});
        await button.click({timeout: 5000});
        const partial = await pending;
        assert.equal(partial.suggestedFilename(), "LEDOROOB_log.csv");
        await partial.saveAs(path.join(out, "partial-offline.csv"));
        audit.partial_at_ms = age();
        audit.partial_export_ms = performance.now() - exportStart;
      } catch (error) {
        audit.offline_error = String(error);
      } finally {
        await page.context().setOffline(false);
        await tab.close();
      }
    })();
    await Promise.all([snapshotTask, commandTask, offlineTask]);
    await pause(wallStart + 600000 - Date.now());
    for (let attempts = 0; attempts < 50; attempts++) {
      state = await snapshot();
      if (state.replay_ended) break;
      await pause(100);
    }
    assert.equal(state.replay_ended, true);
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
    await Promise.allSettled(responseTasks);
    audit.download_name = result.suggestedFilename();
    audit.final_export_ms = performance.now() - exportStart;
  } finally {
    timer.abort();
    fs.writeFileSync(path.join(out, "diagnostics.json"), JSON.stringify(audit, null, 2));
    await browser.close();
  }
}

test("actual 600-second contest with numbered mock commands", {timeout: 750000}, () => run("commands"));
