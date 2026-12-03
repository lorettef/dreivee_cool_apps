const fs = require("node:fs");
const root = "qa/scoring-acceptance/stage-08-04/fixture";
const stamp = offset => new Date(Date.UTC(2026, 11, 6, 9, 0, offset)).toISOString().slice(0, 19).replace("T", " ");
const rows = {orders: [], feed_snapshots: [], smart_notifications: []};
const windows = [0, 65, 130, 195, 260, 325, 430, 500, 565];
for (const [index, at] of windows.entries()) {
  const best = String(190840000000 + index * 2);
  const alternate = String(190840000001 + index * 2);
  rows.orders.push([best, stamp(at - 1), 1, index === 6 ? "other" : 4, 500 + index * 25, "", 210]);
  rows.orders.push([alternate, stamp(at - 1), 2, 5, index === 2 || index === 6 ? 390 : 32, "", 630]);
  rows.feed_snapshots.push([stamp(at), [best, alternate].join(";"), "450;800", 1]);
  if (index === 0 || index === 3) rows.feed_snapshots.push([stamp(at + 18), [best, alternate].join(";"), "170;800", 1]);
  if (index === 2) rows.smart_notifications.push([stamp(at + 22), alternate, 90, 460]);
  if (index === 4) rows.smart_notifications.push([stamp(at + 10), alternate, 50, 900]);
  rows.feed_snapshots.push([stamp(at + 46 > 599 ? 599 : at + 46), "", "", 1]);
}
const headers = {
  orders: "order_id,created_ts,from_zone,to_zone,passenger_price,recommended_price,trip_duration_s",
  feed_snapshots: "ts,order_ids,pickup_m,driver_zone",
  smart_notifications: "sent_ts,order_id,pickup_m,price",
};
for (const [name, data] of Object.entries(rows)) {
  fs.writeFileSync(root + "/" + name + ".csv", [headers[name], ...data.map(row => row.join(","))].join("\n") + "\n");
}
