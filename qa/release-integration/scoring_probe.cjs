const assert = require("node:assert/strict");
const { randomUUID } = require("node:crypto");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { request } = require("playwright");

const start = "2025-12-01 10:00:00";
const created = "2025-12-01 09:59:59";
const csv = {
  feed_snapshots: `ts,order_ids,pickup_m\n${start},101;102,666;1332\n`,
  smart_notifications: "sent_ts,order_id,pickup_m,price\n",
  orders: "order_id,created_ts,from_zone,to_zone,passenger_price,recommended_price,trip_duration_s\n"
    + `101,${created},20,29,600,600,300\n102,${created},20,30,900,900,240\n`,
  zone_distances: readFileSync(join(__dirname, "../product-acceptance/package/zone_distances.csv"), "utf8"),
};
const packFiles = files => Object.fromEntries(Object.entries(files).map(([field, content]) => [
  field, { name: field + ".csv", mimeType: "text/csv", buffer: Buffer.from(content) },
]));
const pack = packFiles(csv);

async function json(response, expected) {
  assert.equal(response.status(), expected, await response.text());
  return response.json();
}

async function main() {
  const api = await request.newContext({ baseURL: "http://localhost:3181" });
  const offers = [];
  try {
    const { session } = await json(await api.post("/api/demo/replay/final/", { multipart: pack }), 201);
    const { state: started } = await json(await api.patch(`/api/demo/replay/${session}/`), 200);
    const rates = Object.fromEntries(Object.entries(started.orders).map(([id, order]) => [
      id, order.fare * 3600 / (60 * (order.pickup_minutes + order.trip_minutes)),
    ]));
    assert.ok(rates["102"] > rates["101"]);
    let state = started;
    for (let attempt = 0; attempt < 2; attempt++) {
      const { state: current, log_details: details, answer } = await json(await api.post("/api/voice/answer/", {
        data: {
          transcript: "Найди выгодный заказ",
          demo: { session, request_id: randomUUID(), revision: state.revision,
            displayed_order_versions: state.order_versions },
        },
      }), 200);
      assert.equal(details.order_id, "102");
      assert.equal(details.bid, 900);
      assert.match(answer, /900|девятьсот/i);
      offers.push({ order: details.order_id, bid: details.bid, explanation: answer });
      state = current;
    }
    const independent = await json(await api.post("/api/demo/replay/final/", { multipart: pack }), 201);
    const snapshotUrl = `/api/demo/replay/${independent.session}/`;
    state = (await json(await api.patch(snapshotUrl), 200)).state;
    const context = () => ({ session: independent.session, revision: state.revision, request_id: randomUUID() });
    const ambiguous = await json(await api.post("/api/voice/answer/", {
      data: { transcript: "Бери", demo: context() },
    }), 200);
    assert.match(ambiguous.answer, /Какой заказ|Назови номер/i);
    assert.equal(ambiguous.state.earnings.offer, null);
    state = ambiguous.state;
    const errors = [];
    for (const value of [0, 100001]) {
      const rejected = await json(await api.post("/api/demo/command/", {
        data: { ...context(), order: "102", from_feed: true, order_version: state.order_versions["102"],
          action: "bid", value },
      }), 200);
      assert.match(rejected.answer, /от 1 до 100000 рублей/);
      assert.equal(rejected.state.earnings.offer, null);
      assert.equal(rejected.state.stage, "offer");
      errors.push({ value, answer: rejected.answer });
      state = rejected.state;
    }
    const future = packFiles({
      ...csv,
      feed_snapshots: csv.feed_snapshots + "2025-12-01 10:00:20,103,10\n",
      orders: csv.orders + "103,2025-12-01 10:00:20,20,30,5000,5000,60\n",
    });
    const extended = await json(await api.post("/api/demo/replay/final/", { multipart: future }), 201);
    const { state: extendedState } = await json(await api.patch(`/api/demo/replay/${extended.session}/`), 200);
    assert.deepEqual(extendedState.visible, started.visible);
    assert.equal(extendedState.orders["103"], undefined);
    const prefix = await json(await api.post("/api/voice/answer/", {
      data: { transcript: "Найди выгодный заказ", demo: {
        session: extended.session, revision: extendedState.revision, request_id: randomUUID(),
        displayed_order_versions: extendedState.order_versions,
      } },
    }), 200);
    assert.equal(prefix.log_details.order_id, offers[0].order);
    assert.equal(prefix.log_details.bid, offers[0].bid);
    assert.equal(prefix.answer, offers[0].explanation);
    const filterContext = {
      session: extended.session, revision: prefix.state.revision, request_id: randomUUID(),
    };
    const filtered = await json(await api.post("/api/voice/answer/", {
      data: { transcript: "Запусти режим заработка, заказы от 850 рублей", demo: filterContext },
    }), 200);
    assert.equal(filtered.state.earnings.min_fare, 850);
    const declined = await json(await api.post("/api/demo/command/", {
      data: { ...filterContext, action: "decline", order: "101", from_feed: true,
        order_version: filtered.state.order_versions["101"], revision: filtered.state.revision, request_id: randomUUID() },
    }), 200);
    const disabled = await json(await api.post("/api/demo/command/", {
      data: { ...filterContext, action: "earnings_stop", revision: declined.state.revision, request_id: randomUUID() },
    }), 200);
    assert.equal(disabled.state.earnings.enabled, false);
    assert.deepEqual(disabled.state.visible, ["102"]);
    const manual = await json(await api.post("/api/demo/command/", {
      data: { ...filterContext, action: "accept", order: "102", from_feed: true,
        order_version: disabled.state.order_versions["102"], revision: disabled.state.revision, request_id: randomUUID() },
    }), 200);
    assert.deepEqual(manual.state.earnings.offer, { order: "102", price: 900 });
    console.log(JSON.stringify({ rates_rub_per_hour: rates, offers, mode: "local Fast Path",
      rejected: { ambiguous: ambiguous.answer, invalid_amounts: errors }, prefix_invariance: true,
      manual_offer_after_decline_and_filter: manual.state.earnings.offer }, null, 2));
  } finally {
    await api.dispose();
  }
}

main().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
