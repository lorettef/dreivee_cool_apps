const fs = require("node:fs");
const root = "qa/dataset-acceptance/stage-08-02/fixture/final_shift";
const ts = seconds => new Date(Date.UTC(2026, 11, 5, 23, 55, seconds)).toISOString().slice(0, 19).replace("T", " ");
const order = index => (908020000000000000000000n + BigInt(index)).toString();
const csv = (name, header, rows) => fs.writeFileSync(root + "/" + name + ".csv",
  [header, ...rows.map(row => row.join(","))].join("\n") + "\n");
const orders = [], frames = [], notices = [], matrix = [];
for (let index = 0; index < 36; index++) {
  orders.push([order(index), ts(index < 2 ? -2 : Math.floor((index - 2) / 2) * 32),
    1 + index % 57, 1 + (index * 7 + 4) % 57, 230 + index * 17, index % 4 ? 260 + index * 17 : "", 85 + index * 31]);
}
frames.push([ts(0), [order(0), order(1)].join(";"), "250;970", 1]);
notices.push([ts(4), order(0), 620, 480]);
for (let step = 0; step < 17; step++) {
  const offset = step * 32, first = step * 2 + 2;
  frames.push([ts(offset + 8), [order(first), order(first + 1)].join(";"),
    (180 + step * 39) + ";" + (760 - step * 21), 1 + step % 9]);
  frames.push([ts(offset + 19), "", "", 1 + step % 9]);
  frames.push([ts(offset + 25), order(first), 95 + step * 33, 1 + step % 9]);
  if (step % 2 === 0) notices.push([ts(offset + 15), order(first), 330 + step * 29, 300 + step * 27]);
}
frames.push([ts(585), order(34), 199, 9], [ts(599), "", "", 9]);
for (let a = 1; a <= 57; a++) for (let b = 1; b <= 57; b++) {
  matrix.push([a, b, a === b ? 0 : (0.25 + 0.18 * Math.abs(a - b) + 0.01 * ((a * 3 + b) % 7)).toFixed(2)]);
}
csv("orders", "order_id,created_ts,from_zone,to_zone,passenger_price,recommended_price,trip_duration_s", orders);
csv("feed_snapshots", "ts,order_ids,pickup_m,driver_zone", frames);
csv("smart_notifications", "sent_ts,order_id,pickup_m,price", notices);
csv("zone_distances", "zone_a,zone_b,distance_km", matrix);
