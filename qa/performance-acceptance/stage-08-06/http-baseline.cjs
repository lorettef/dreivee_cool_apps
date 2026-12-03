const fs = require("node:fs");
const path = require("node:path");
const assert = require("node:assert/strict");
const { randomUUID } = require("node:crypto");
const origin = "http://localhost:3181";
const root = path.join(__dirname, "../../../qa/scoring/fixtures/control");
const names = ["orders","feed_snapshots","smart_notifications","zone_distances"];
const shape = () => ({prepare: [], start: [], snapshot: [], stale: [], accept: []});
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
const outcomes = {};
function count(response) {
  outcomes[response.status] = (outcomes[response.status] ?? 0) + 1;
  return response;
}
const call = (...args) => fetch(...args).then(count);
const measures = {idle: shape(), overlapping_proposals: shape()};

async function record(fn, samples, traffic = null) {
  const started = performance.now();
  const proposal = traffic?.();
  const result = await fn();
  samples?.push(performance.now()-started);
  if (proposal) await proposal;
  return result;
}

async function trial(result, overlapped) {
  const body = new FormData();
  for (const name of names) body.set(name, new Blob([fs.readFileSync(path.join(root,name+".csv"))],
    {type:"text/csv"}), name+".csv");
  const imported = await record(() => call(origin + "/api/demo/replay/final/", {method:"POST",body}), result.prepare);
  assert.equal(imported.status,201);
  const cookie = imported.headers.getSetCookie().map(value => value.split(";")[0]).join("; ");
  const {session} = await imported.json();
  const headers = {Cookie:cookie,"Content-Type":"application/json"};
  const url = origin + "/api/demo/replay/" + session + "/";
  const started = await record(() => call(url,{method:"PATCH",headers}), result.start);
  const initial = (await started.json()).state;
  const post = (endpoint, data) => call(origin + "/api/demo/" + endpoint + "/", {
    method:"POST",headers,body:JSON.stringify({session,revision:initial.revision,request_id:randomUUID(),...data}),
  });
  const traffic = overlapped ? async () => {
    const responses = await Promise.all([post("recommendation", {}),post("recommendation", {})]);
    assert.ok(responses.every(response => [200,204].includes(response.status)));
  } : null;
  const visible = await record(async () => (await (await call(url,{headers})).json()).state, result.snapshot, traffic);
  const order = visible.feed_ids[0], version = visible.order_versions[order];
  const old = (version[0] === "0" ? "1" : "0") + version.slice(1);
  const readCommand = async data => {
    const response = await post("command", data);
    const payload = await response.json();
    assert.ok(payload.state, `HTTP ${response.status} for command, retry after ${response.headers.get("retry-after")}`);
    return payload.state;
  };
  const bad = await record(() => readCommand({
    action:"accept",order,order_version:old,from_feed:true}), result.stale, traffic);
  assert.equal(bad.earnings.offer,null);
  const accepted = await record(() => readCommand({
    action:"accept",order,order_version:version,from_feed:true}), result.accept, traffic);
  assert.equal(accepted.earnings.offer.order,order);
}
function describe(values) {
  values.sort((a,b)=>a-b);
  const p = q=>values[Math.ceil(q*values.length)-1];
  return {n:values.length,p50:p(.5),p95:p(.95),p99:p(.99),max:p(1)};
}
(async () => {
  const warmup = shape();
  for (let i=0;i<4;i++) {
    await trial(warmup, i % 2);
    await sleep(1750);
  }
  for (let i=0;i<100;i++) {
    await trial(measures[i%2 ? "overlapping_proposals" : "idle"], Boolean(i%2));
    await sleep(1750);
    await trial(measures[i%2 ? "idle" : "overlapping_proposals"], !Boolean(i%2));
    await sleep(1750);
  }
  const summaries = condition => Object.fromEntries(Object.entries(condition).map(([op,values]) => [op,describe(values)]));
  console.log(JSON.stringify({outcomes,warmup:summaries(warmup),conditions:Object.fromEntries(
    Object.entries(measures).map(([name,value]) => [name,summaries(value)])), raw:measures},null,2));
})().catch(err=>{console.error(err);console.error(JSON.stringify({outcomes,measures}));process.exitCode=1;});
