const assert = require("node:assert/strict");
const origin = "http://localhost:3181";
const pause = ms => new Promise(resolve => setTimeout(resolve, ms));
(async () => {
  const started = performance.now();
  const status = {};
  let retryAfter;
  for (let i=0;i<121;i++) {
    const response = await fetch(origin + "/api/demo/replay/");
    await response.arrayBuffer();
    status[response.status] = (status[response.status] || 0) + 1;
    if (response.status === 429) {
      retryAfter = response.headers.get("retry-after");
      break;
    }
    assert.equal(response.status, 200);
    await pause(125);
  }
  console.log(JSON.stringify({status,retryAfter,wall_ms:performance.now()-started,
    configured:"120/min",path:"GET /api/demo/replay/",limited:true},null,2));
  assert.ok(status[429] && Number(retryAfter) > 0);
})().catch(err=>{console.error(err);process.exitCode=1;});
