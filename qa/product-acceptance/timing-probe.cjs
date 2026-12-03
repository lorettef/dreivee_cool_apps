const assert = require("node:assert/strict");
const { randomUUID } = require("node:crypto");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { request } = require("playwright");

const origin = "http://localhost:3181";
const names = ["orders.csv", "feed_snapshots.csv", "smart_notifications.csv", "zone_distances.csv"];
const files = Object.fromEntries(names.map(name => [
  name.slice(0, -4),
  { name, mimeType: "text/csv", buffer: readFileSync(join(__dirname, "package", name)) },
]));
const samples = { prepare_ms: [], snapshot_ms: [], submit_accept_ms: [] };

async function checked(response, expected) {
  assert.equal(response.status(), expected, await response.text());
  return response.json();
}

async function timed(name, request, status) {
  const start = performance.now();
  const body = await checked(await request(), status);
  samples[name].push(Number((performance.now() - start).toFixed(3)));
  return body;
}

async function main() {
  for (let run = 0; run < 7; run++) {
    const api = await request.newContext({ baseURL: origin });
    try {
      const { session } = await timed("prepare_ms", () => api.post("/api/demo/replay/final/", {
        multipart: { ...files, defer_start: "true" },
      }), 201);
      const replay = `/api/demo/replay/${session}/`;
      await checked(await api.patch(replay), 200);
      const { state } = await timed("snapshot_ms", () => api.get(replay), 200);
      const accepted = await timed("submit_accept_ms", () => api.post("/api/demo/command/", {
        data: {
          session, revision: state.revision, request_id: randomUUID(), action: "accept",
          order: "101", order_version: state.order_versions["101"],
        },
      }), 200);
      assert.deepEqual(accepted.state.earnings.offer, { order: "101", price: 500 });
    } finally {
      await api.dispose();
    }
  }
  const median = values => [...values].sort((a, b) => a - b)[Math.floor(values.length / 2)];
  console.log(JSON.stringify({
    samples, median: Object.fromEntries(Object.entries(samples).map(([name, values]) => [name, median(values)])),
  }, null, 2));
}

main().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
