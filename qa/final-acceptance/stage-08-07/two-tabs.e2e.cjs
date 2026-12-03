const fs = require("node:fs");
const path = require("node:path");
const assert = require("node:assert/strict");
const { chromium } = require("playwright");
const { test } = require("node:test");
const { setTimeout: delay } = require("node:timers/promises");
const [clip] = require("../../../frontend/public/voice/greetings.json");
const root = path.join(__dirname, "../../../"), origin = "http://localhost:3181";
test("normal polling in two tabs sharing one final replay UUID", {timeout: 95000}, async () => {
  const browser = await chromium.launch({channel:"msedge"});
  const rows=[];
  try {
    const context=await browser.newContext({viewport:{width:1280,height:900}});
    const first=await context.newPage(), second=await context.newPage();
    await first.bringToFront();
    let zero;
    for (const [tab,page] of [first,second].entries()) {
      await page.route("**/api/voice/synthesize/**", route=>route.fulfill({
        path:path.join(root,"frontend/public",clip.url.slice(1)),contentType:"audio/mpeg",
      }));
      page.on("response",response=>{
        const url=new URL(response.url());
        if (!zero || url.origin!==origin || !url.pathname.startsWith("/api/")) return;
        const request=response.request();
        const body=url.pathname==="/api/demo/recommendation/" ? request.postDataJSON() : undefined;
        rows.push({tab,ms:Date.now()-zero,status:response.status(),method:request.method(),
          path:url.pathname.replace(/[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}/g,"{session}"),
          acknowledgement:Boolean(body?.audio_started),retry_after:response.headers()["retry-after"]??null});
      });
    }
    await first.goto(origin+"/replay/");
    await first.locator("#final-upload input[multiple]").setInputFiles(
      ["orders","feed_snapshots","smart_notifications","zone_distances"].map(name=>
        path.join(__dirname,"fixture",name+".csv")));
    const published=first.waitForResponse(item=>item.request().method()==="POST" && new URL(item.url()).pathname === "/api/demo/replay/final/");
    await first.getByRole("button",{name:"Подготовить смену",exact:true}).click();
    const response=await published;
    assert.equal(response.status(),201);
    const {session}=await response.json();
    const started=first.waitForResponse(item=>item.request().method()==="PATCH" && item.url().includes(session));
    await first.bringToFront();
    await first.getByRole("button",{name:"Запустить смену",exact:true}).click();
    const {state:initial}=await (await started).json();
    zero=Date.now();
    await second.goto(origin+"/replay/?final="+session);
    await second.bringToFront();
    await delay(31000);
    await first.bringToFront();
    await delay(31000);
    const snapshots=await Promise.all([first,second].map(async page=>
      (await (await page.request.get(origin+"/api/demo/replay/"+session+"/")).json()).state));
    assert.ok(snapshots.every(state=>state.replay.started_at===initial.replay.started_at));
    const throttled=rows.filter(row=>row.status===429);
    fs.writeFileSync(path.join(__dirname,"two-tabs.json"),JSON.stringify({session,rows,throttled,
      tabs:rows.reduce((counts,row)=>{counts[row.tab]=(counts[row.tab]??0)+1;return counts;},{}),
      rolling_peak:Math.max(...rows.map((event,index)=>rows.slice(0,index+1).filter(row=>row.ms>event.ms-60000).length)),
      same_start:true},null,2)+"\n");
    assert.equal(throttled.length,0);
  } finally { await browser.close(); }
});
