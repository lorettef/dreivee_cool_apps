const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { randomUUID } = require("node:crypto");
const { test } = require("node:test");
const { chromium } = require("playwright");

test("two tabs share one claim and a reload recovers an unheard advice", {timeout: 105000}, async () => {
  const browser = await chromium.launch({channel: "msedge"});
  try {
    const context = await browser.newContext();
    const oldTab = await context.newPage();
    const backupTab = await context.newPage();
    const origin = "http://localhost:3181";
    const files = Object.fromEntries(["orders", "feed_snapshots", "smart_notifications", "zone_distances"].map(name => {
      const file = name + ".csv";
      const directory = name === "zone_distances" ? "../../dataset-acceptance/stage-08-02/fixture/final_shift" : "../../scoring-acceptance/stage-08-04/fixture";
      return [name, {name:file,mimeType:"text/csv",buffer:fs.readFileSync(path.join(__dirname,directory,file))}];
    }));
    let response = await oldTab.request.post(origin + "/api/demo/replay/final/", {multipart: files});
    if (response.status() === 429) {
      const seconds = Number(response.headers()["retry-after"] || 60);
      await new Promise(resolve => setTimeout(resolve, (seconds + 1) * 1000));
      response = await oldTab.request.post(origin + "/api/demo/replay/final/", {multipart: files});
    }
    assert.equal(response.status(),201);
    const {session} = await response.json();
    const url = origin + "/api/demo/replay/" + session + "/";
    const started = (await (await oldTab.request.patch(url)).json()).state;
    const endpoint = origin + "/api/demo/recommendation/";
    const request = (tab, fields = {}) => tab.request.post(endpoint, {data: {
      session, revision: started.revision, request_id: randomUUID(), ...fields,
    }});
    const first = await request(oldTab);
    assert.equal(first.status(),200);
    const proposal = await first.json();
    const reserve = {candidate:proposal.order,order_version:proposal.order_version,bid:proposal.bid,await_delivery:true};
    const [claimed,blocked] = await Promise.all([request(oldTab,reserve),request(backupTab,reserve)]);
    assert.deepEqual([claimed.status(),blocked.status()].sort(),[200,204]);
    await context.setOffline(true);
    await oldTab.close();
    await new Promise(resolve=>setTimeout(resolve,8500));
    await context.setOffline(false);
    await backupTab.goto(origin + "/replay/");
    await backupTab.reload();
    const retried = await request(backupTab);
    assert.equal(retried.status(),200);
    const current = await retried.json();
    assert.equal(current.order,proposal.order);
    const confirmed = await request(backupTab,{...reserve,order_version:current.order_version});
    assert.equal(confirmed.status(),200);
    const claim = (await confirmed.json()).claim;
    assert.equal((await request(backupTab,{audio_started:claim})).status(),204);
    assert.equal((await request(backupTab,{release:claim})).status(),204);
    assert.equal((await request(backupTab)).status(),204);
  } finally { await browser.close(); }
});
