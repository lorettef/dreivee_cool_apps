const assert = require("node:assert/strict");
const { randomUUID } = require("node:crypto");
const { readFileSync } = require("node:fs");
const { performance } = require("node:perf_hooks");

const origin = "http://localhost:3181";
const samples = { prepare_ms: [], snapshot_ms: [], freshness_ms: [], submit_accept_ms: [] };
const directory = "qa/scoring/fixtures/control";

async function request(path, options, status, metric) {
  const started = performance.now();
  const response = await fetch(origin + path, options);
  const payload = await response.json();
  if (metric) samples[metric].push(performance.now() - started);
  assert.equal(response.status, status, JSON.stringify(payload));
  return { payload, cookie: response.headers.getSetCookie().map(value => value.split(";")[0]).join("; ") };
}

async function measure() {
  for (let iteration = 0; iteration < 15; iteration++) {
    const body = new FormData();
    for (const name of ["zone_distances", "feed_snapshots", "smart_notifications", "orders"]) {
      const file = name + ".csv";
      body.set(name, new Blob([readFileSync(directory + "/" + file)], { type: "text/csv" }), file);
    }
    const { payload: { session }, cookie } = await request("/api/demo/replay/final/", { method: "POST", body }, 201, "prepare_ms");
    assert.ok(cookie);
    const headers = { Cookie: cookie, "Content-Type": "application/json" };
    await request("/api/demo/replay/" + session + "/", { method: "PATCH", headers }, 200);
    const { payload: { state } } = await request("/api/demo/replay/" + session + "/", { headers }, 200, "snapshot_ms");
    const order = state.feed_ids[0];
    assert.ok(order, "first fixture frame must expose an order");
    const send = (version, metric) => request("/api/demo/command/", {
      method: "POST", headers,
      body: JSON.stringify({ action: "accept", session, order, revision: state.revision,
        order_version: version, request_id: randomUUID() }),
    }, 200, metric);
    const version = state.order_versions[order];
    const changed = (version[0] === "0" ? "1" : "0") + version.slice(1);
    const stale = await send(changed, "freshness_ms");
    assert.equal(stale.payload.state.earnings.offer, null);
    const accepted = await send(version, "submit_accept_ms");
    assert.equal(accepted.payload.state.earnings.offer?.order, order);
  }
  const metrics = Object.fromEntries(Object.entries(samples).map(([name, durations]) => {
    const values = [...durations].sort((a, b) => a - b);
    return [name, { p50: values[Math.floor(values.length / 2)], p95: values[Math.ceil(values.length * 0.95) - 1] }];
  }));
  console.log(JSON.stringify({ samples, metrics }, null, 2));
}
measure().catch(error => { console.error(error); process.exitCode = 1; });
