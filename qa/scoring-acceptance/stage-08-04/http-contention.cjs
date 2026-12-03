const fs = require("node:fs");
const path = require("node:path");
const assert = require("node:assert/strict");
const { randomUUID } = require("node:crypto");
const origin = "http://localhost:3181";
const root = path.join(__dirname, "../../../qa/scoring/fixtures/control");
const names = ["orders","feed_snapshots","smart_notifications","zone_distances"];
const shape = () => ({snapshot: [], stale: [], accept: []});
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
  const imported = await fetch(origin + "/api/demo/replay/final/", {method:"POST",body});
  assert.equal(imported.status,201);
  const cookie = imported.headers.getSetCookie().map(value => value.split(";")[0]).join("; ");
  const {session} = await imported.json();
  const headers = {Cookie:cookie,"Content-Type":"application/json"};
  const url = origin + "/api/demo/replay/" + session + "/";
  const started = await fetch(url,{method:"PATCH",headers});
  const initial = (await started.json()).state;
  const post = (endpoint, data) => fetch(origin + "/api/demo/" + endpoint + "/", {
    method:"POST",headers,body:JSON.stringify({session,revision:initial.revision,request_id:randomUUID(),...data}),
  });
  const traffic = overlapped ? async () => {
    const responses = await Promise.all([post("recommendation", {}),post("recommendation", {})]);
    assert.ok(responses.every(response => [200,204].includes(response.status)));
  } : null;
  const visible = await record(async () => (await (await fetch(url,{headers})).json()).state, result.snapshot, traffic);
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
  for (let i=0;i<12;i++) {
    await trial(measures[i%2 ? "overlapping_proposals" : "idle"], Boolean(i%2));
    await trial(measures[i%2 ? "idle" : "overlapping_proposals"], !Boolean(i%2));
  }
  console.log(JSON.stringify(Object.fromEntries(Object.entries(measures).map(([name,value]) =>
    [name,Object.fromEntries(Object.entries(value).map(([op,values])=>[op,describe(values)]))])),null,2));
})().catch(err=>{console.error(err);process.exitCode=1;});
