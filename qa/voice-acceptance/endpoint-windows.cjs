const {readFileSync} = require("node:fs");
const {join} = require("node:path");
const {runInNewContext} = require("node:vm");
const ts = require("typescript");
const source = readFileSync(join(__dirname, "../../frontend/app/early-transcription.ts"), "utf8");
const baseline = JSON.parse(readFileSync(join(__dirname, "mock-native-timing.json"), "utf8"))
  .filter(row => row.outcome === "playing").map(row => row.elapsed_ms - 1000);
const cases = [
  ["take first", [[0, "accept"]], "accept"],
  ["bid 500", [[0, "bid500"]], "bid500"],
  ["correct amount", [[0, "bid500"], [815, "bid550"]], "bid550"],
  ["internal pause", [[0, "clarify"], [915, "accept"]], "accept"],
  ["unfinished", [[0, "clarify"]], "clarify"],
  ["negation after pause", [[0, "accept"], [775, "none"]], "none"],
  ["clarification", [[0, "clarify"]], "clarify"],
  ["interrupt and correct", [[0, "bid500"], [675, "bid550"]], "bid550"],
  ["overlap flagged by STT", [[0, "none"]], "none"],
  ["slow speaker", [[0, "clarify"], [920, "bid550"]], "bid550"],
  ["failed early upload", [[0, "bid500"]], "bid500"],
  ["safe lookup", [[0, "lookup"]], "lookup"]
];

async function simulate(create, [name, parts, expected]) {
  const early = create();
  let part = 0;
  let posted = false;
  let uploads = 0;
  for (let time = 0; time <= 2500; time += 5) {
    if (parts[part + 1]?.[0] === time) {
      early.cancel();
      posted = false;
      part++;
    }
    const silence = time - parts[part][0];
    const label = parts[part][1];
    if (silence >= early.silenceMs(result => result.fastEnd)) {
      const partial = await early.take();
      const cut = part < parts.length - 1;
      const outcome = partial?.label ?? label;
      return {
        name, cut, expected, outcome, silence_ms: silence, uploads: uploads + Number(!partial),
        first_turn_matches: !cut && outcome === expected,
        possible_false_write: /^(bid|accept)/.test(outcome) && outcome !== expected
      };
    }
    if (!posted && silence >= 220) {
      posted = true;
      uploads++;
      early.start(() => name === "failed early upload" ? Promise.reject(new Error("synthetic transport failure")) :
        Promise.resolve({label, fastEnd: label === "lookup"}));
      await Promise.resolve();
    }
  }
  throw new Error("Missing endpoint for " + name);
}

(async () => {
  const results = [];
  for (const window of [1000, 900, 800, 700, 600]) {
    const candidate = source.replace("export const finalSilenceMs = 1000;", "export const finalSilenceMs = " + window + ";");
    const exports = {};
    runInNewContext(ts.transpile(candidate, {module: ts.ModuleKind.CommonJS}),
      {exports, AbortController, setTimeout, clearTimeout});
    if (exports.finalSilenceMs !== window) throw new Error("Unexpected default silence");
    const rows = [];
    for (const fixture of cases) rows.push(await simulate(exports.createEarlyTranscription, fixture));
    const estimated = baseline.map(ms => ms + window).sort((a, b) => a - b);
    const quantile = p => estimated[Math.ceil(estimated.length * p) - 1];
    results.push({
      window_ms: window, cases: rows.length, cutoffs: rows.filter(row => row.cut).length,
      first_turn_matches: rows.filter(row => row.first_turn_matches).length,
      possible_false_writes: rows.filter(row => row.possible_false_write).length,
      projected_browser_ms: {p50: quantile(.5), p95: quantile(.95), p99: quantile(.99)},
      rows
    });
  }
  console.log(JSON.stringify({kind: "offline fixture simulation and browser baseline projection", results}, null, 2));
})().catch(error => { console.error(error); process.exitCode = 1; });
