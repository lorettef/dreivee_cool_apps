const fs = require("node:fs");
const path = require("node:path");
const assert = require("node:assert/strict");
const { randomUUID } = require("node:crypto");
const { performance } = require("node:perf_hooks");
const origin = "http://localhost:3181";
const root = path.join(__dirname, "../../../qa/scoring/fixtures/control");
const names = ["orders","feed_snapshots","smart_notifications","zone_distances"];
const sleeper = ms => new Promise(resolve => setTimeout(resolve, ms));
const outcomes = {};
const durations = {};

async function fetchMeasured(name, url, options = {}, expected = [200]) {
  const started = performance.now();
  const response = await fetch(origin + url, options);
  const bytes = await response.arrayBuffer();
  const ended = performance.now();
  const series = durations[name] ??= [];
  series.push({ms:ended-started,status:response.status,bytes:bytes.byteLength});
  outcomes[response.status] = (outcomes[response.status] || 0) + 1;
  assert.ok(expected.includes(response.status), JSON.stringify({name,status:response.status, retry:response.headers.get("retry-after")}));
  return {body:bytes.byteLength ? JSON.parse(Buffer.from(bytes).toString()) : null,
    cookie:response.headers.getSetCookie().map(value => value.split(";")[0]).join("; ")};
}

async function startSession(archive = false) {
  const fields = new FormData();
  for (const name of names) {
    fields.set(name, new Blob([fs.readFileSync(path.join(root,name+".csv"))]), name+".csv");
  }
  const headers = {"Content-Type":"application/json"};
  const prepared = archive
    ? await fetchMeasured("archive_prepare","/api/demo/replay/",{method:"POST",headers,
        body:JSON.stringify({shift_id:archive,defer_start:true,full_archive:true})},[200,201])
    : await fetchMeasured("prepare","/api/demo/replay/final/",{method:"POST",body:fields},[201]);
  const id = prepared.body.session;
  const url = "/api/demo/replay/" + id + "/";
  const own = {...headers,Cookie:prepared.cookie};
  const started = await fetchMeasured("start",url,{method:"PATCH",headers:own});
  const rev = started.body.state.revision;
  return {
    id,
    get:(metric) => fetchMeasured(metric,url,{headers:own}),
    proposal:(metric, extra={}) => fetchMeasured(metric,"/api/demo/recommendation/",{method:"POST",headers:own,
      body:JSON.stringify({session:id,revision:rev,request_id:randomUUID(),...extra})},[200,204]),
  };
}

function summarize(rows) {
  const ordered=rows.map(row=>row.ms).sort((a,b)=>a-b);
  const p=q=>ordered[Math.ceil(q*ordered.length)-1];
  return {n:rows.length,p50:p(.5),p95:p(.95),p99:p(.99),max:p(1)};
}

(async () => {
  const a=await startSession(), b=await startSession(), archive=await startSession(379);
  for (let i=0;i<100;i++) {
    await Promise.all([a.get("B_snapshot"), a.proposal("B_proposal")]);
    await Promise.all([a.get("G_snapshot"), b.proposal("G_other_session")]);
    const [window] = await Promise.all([archive.get("H_archive_window"), a.get("H_contest_snapshot")]);
    assert.equal(window.body.state.replay.shift_id,379);
    if (i<24) {
      const current=await startSession();
      const offer=(await current.proposal("E_propose")).body;
      assert.ok(offer?.order);
      const reservation=(await current.proposal("E_claim", {
        candidate:offer.order,bid:offer.bid,order_version:offer.order_version,await_delivery:true,
      })).body;
      assert.ok(reservation?.claim);
      await Promise.all([current.get("E_snapshot"),current.proposal("E_ack",{audio_started:reservation.claim})]);
    }
    await sleeper(1500);
  }
  console.log(JSON.stringify({outcomes,conditions:Object.fromEntries(Object.entries(durations).map(([name,value])=>[name,summarize(value)])),
    raw:durations},null,2));
})().catch(err=>{console.error(err);console.error(JSON.stringify({outcomes,durations}));process.exitCode=1;});
