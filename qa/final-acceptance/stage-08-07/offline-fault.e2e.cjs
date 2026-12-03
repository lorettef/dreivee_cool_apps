const fs = require("node:fs");
const path = require("node:path");
const assert = require("node:assert/strict");
const { chromium } = require("playwright");
const { test } = require("node:test");
const { setTimeout: delay } = require("node:timers/promises");
const [clip] = require("../../../frontend/public/voice/greetings.json");
const root = path.join(__dirname, "../../../");
const origin = "http://localhost:3181";
test("separate browser session exports a partial journal after a late network failure", {timeout: 165000}, async () => {
  const browser = await chromium.launch({channel:"msedge"});
  try {
    const context = await browser.newContext({viewport:{width:1280,height:900}});
    const page = await context.newPage();
    await page.route("**/api/voice/synthesize/**", route => route.fulfill({
      path:path.join(root, "frontend/public", clip.url.slice(1)), contentType:"audio/mpeg",
    }));
    const directory=path.join(__dirname,"fixture");
    await page.goto(origin+"/replay/");
    await page.locator("#final-upload input[multiple]").setInputFiles(
      ["orders","feed_snapshots","smart_notifications","zone_distances"].map(name=>path.join(directory,name+".csv")));
    const published = page.waitForResponse(item=>item.request().method()==="POST" && new URL(item.url()).pathname === "/api/demo/replay/final/");
    await page.getByRole("button",{name:"Подготовить смену",exact:true}).click();
    const response=await published;
    assert.equal(response.status(),201);
    const {session}=await response.json();
    const started=page.waitForResponse(item=>item.request().method()==="PATCH" && item.url().includes(session));
    await page.getByRole("button",{name:"Запустить смену",exact:true}).click();
    const {state:initial}=await (await started).json();
    const epoch=initial.replay.started_at*1000;
    await delay(Math.max(0,epoch+123000-Date.now()));
    const journal=await context.newPage();
    await journal.goto(origin+"/logs/?session="+session);
    await journal.reload();
    const button=journal.getByRole("button",{name:"Скачать LEDOROOB_log.csv",exact:true});
    await button.waitFor({timeout:8000});
    await context.setOffline(true);
    const pending=journal.waitForEvent("download",{timeout:8000});
    await button.click();
    const file=await pending;
    assert.equal(file.suggestedFilename(),"LEDOROOB_log.csv");
    const dir=path.join(__dirname,"offline-fault");
    fs.mkdirSync(dir,{recursive:true});
    const offline=path.join(dir,"LEDOROOB_log.csv");
    await file.saveAs(offline);
    const offset=Date.now()-epoch;
    assert.ok(offset>=120000);
    assert.ok(fs.readFileSync(offline,"utf8").includes(",assistant,"));
    await context.setOffline(false);
    const recovered=await page.request.get(origin+"/api/demo/replay/"+session+"/");
    const {state}=await recovered.json();
    assert.equal(state.replay.started_at,initial.replay.started_at);
    fs.writeFileSync(path.join(dir,"evidence.json"),JSON.stringify({session,offset_ms:offset,started_epoch:epoch,
      resumed_original_uuid:recovered.ok(),filename:file.suggestedFilename()},null,2)+"\n");
  } finally { await browser.close(); }
});
