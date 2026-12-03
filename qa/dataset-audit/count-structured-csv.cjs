// Count physical records in the six structured case CSVs, whose fields are scalar.
// The Parquet feed and its original CSV are checked by the separate feed audit.
const fs = require("node:fs");
const path = require("node:path");

const directory = process.argv[2] ?? "data";
const names = ["orders", "shifts", "bids", "smart_notifications", "zone_demand", "zone_distances"];

async function count(name) {
  const file = path.join(directory, name + ".csv");
  let newlines = 0;
  let bytes = 0;
  let lastByte = -1;
  for await (const chunk of fs.createReadStream(file)) {
    bytes += chunk.length;
    lastByte = chunk.at(-1);
    for (let at = chunk.indexOf(10); at >= 0; at = chunk.indexOf(10, at + 1)) {
      newlines++;
    }
  }
  return { file: name + ".csv", bytes, records: bytes ? newlines + Number(lastByte !== 10) - 1 : 0 };
}

(async () => {
  const files = [];
  for (const name of names) files.push(await count(name));
  console.log(JSON.stringify(files, null, 2));
})().catch(error => {
  console.error(error.message);
  process.exitCode = 1;
});
