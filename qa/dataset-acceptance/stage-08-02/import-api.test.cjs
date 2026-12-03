const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");
const origin = "http://localhost:3181";
const names = ["feed_snapshots", "smart_notifications", "orders", "zone_distances"];
const pack = Object.fromEntries(names.map(name => [name,
  fs.readFileSync(path.join(__dirname, "fixture/final_shift", name + ".csv"), "utf8")]));
const first = "908020000000000000000000";
const headersOnly = data => data.split("\n")[0] + "\n";
const mutate = (name, fn) => ({...pack, [name]: fn(pack[name])});
async function upload(data, duplicate) {
  const body = new FormData();
  const append = (key, value) => body.append(key, new Blob([value], {type:"text/csv"}), key + ".csv");
  Object.entries(data).forEach(([key, value]) => append(key, value));
  if (duplicate) append(duplicate, data[duplicate]);
  return fetch(origin + "/api/demo/replay/final/", {method:"POST", body});
}
async function status(data, expected, duplicate) {
  const reply = await upload(data, duplicate);
  assert.equal(reply.status, expected, await reply.text());
}
const cases = [
  ["DATA8-01 valid package", 201, pack],
  ["DATA8-02 optional matrix fallback", 201, Object.fromEntries(Object.entries(pack).slice(0, 3))],
  ["DATA8-02 missing required orders", 400, Object.fromEntries(Object.entries(pack).filter(([name]) => name !== "orders"))],
  ["DATA8-02 duplicate multipart file", 400, pack, "orders"],
  ["DATA8-03 missing column", 400, mutate("orders", s => s.replace("trip_duration_s", "invalid"))],
  ["DATA8-03 extra columns allowed", 201, mutate("orders", s => s.trimEnd().split("\n").map((row, i) => row + (i ? ",ignored" : ",extra")).join("\n"))],
  ["DATA8-03 duplicate header", 400, mutate("orders", s => s.replace("trip_duration_s", "trip_duration_s,order_id"))],
  ["DATA8-03 corrupt CSV quoting", 400, mutate("feed_snapshots", s => s.replace(first, '"' + first + '"x'))],
  ["DATA8-03 ragged row", 400, mutate("feed_snapshots", s => s.replace(",250;970,1\n", ",250;970,1,extra\n"))],
  ["DATA8-04 BOM CRLF and LF", 201, Object.fromEntries(Object.entries(pack).map(([k,v],i) => [k,i%2 ? v : "\ufeff" + v.replaceAll("\n","\r\n")]))],
  ["DATA8-04 invalid UTF-8", 400, {...pack, orders:Buffer.from([255,254,45])}],
  ["DATA8-05 exact 24-digit IDs", 201, pack],
  ["DATA8-06 negative distance", 400, mutate("feed_snapshots", s => s.replace("250;970", "-1;970"))],
  ["DATA8-06 overflow", 400, mutate("feed_snapshots", s => s.replace("250;970", "2147483648;970"))],
  ["DATA8-06 negative duration", 400, mutate("orders", s => s.replace(",85\n", ",-85\n"))],
  ["DATA8-06 invalid timestamp", 400, mutate("feed_snapshots", s => s.replace("2026-12-05", "2026-02-31"))],
  ["DATA8-07 absent order", 400, mutate("orders", s => s.split("\n").filter(row => !row.startsWith(first + ",")).join("\n"))],
  ["DATA8-07 duplicate order", 400, mutate("orders", s => s + s.split("\n")[1] + "\n")],
  ["DATA8-08 unequal lists", 400, mutate("feed_snapshots", s => s.replace("250;970", "250"))],
  ["DATA8-08 repeated ID in frame", 400, mutate("feed_snapshots", s => s.replace(first + ";908020000000000000000001", first + ";" + first))],
  ["DATA8-09 empty feed rejected", 400, mutate("feed_snapshots", headersOnly)],
  ["DATA8-09 empty snapshot accepted", 201, pack],
  ["DATA8-10 empty notifications with header", 201, mutate("smart_notifications", headersOnly)],
  ["DATA8-10 zero-byte file rejected", 400, {...pack, smart_notifications:""}],
  ["DATA8-11 missing matrix pair", 400, mutate("zone_distances", s => s.replace(/^1,2,.*\n/m, ""))],
  ["DATA8-11 nonzero diagonal", 400, mutate("zone_distances", s => s.replace("1,1,0\n", "1,1,1\n"))],
  ["DATA8-11 non-finite NaN", 400, mutate("zone_distances", s => s.replace(/^1,2,.*$/m, "1,2,NaN"))],
  ["DATA8-11 non-finite infinity", 400, mutate("zone_distances", s => s.replace(/^1,2,.*$/m, "1,2,Infinity"))],
  ["DATA8-12 duplicate matrix pair", 400, mutate("zone_distances", s => s + "1,1,0\n")],
  ["DATA8-13 unknown driver zone", 400, mutate("feed_snapshots", s => s.replace(",250;970,1\n", ",250;970,99\n"))],
  ["DATA8-13 unknown order zone", 400, mutate("orders", s => s.replace(",1,5,230,", ",999,5,230,"))],
  ["DATA8-13 other order and driver zone", 201, {...mutate("orders", s => s.replace(",1,5,230,", ",other,5,230,")),
    feed_snapshots:pack.feed_snapshots.replace(",250;970,1\n", ",250;970,other\n")}],
  ["application limit above 10 MiB", 400, mutate("orders", s => s + " ".repeat(10 * 1024 * 1024))],
];
for (const [title, expected, data, duplicate] of cases) test(title, () => status(data, expected, duplicate));
