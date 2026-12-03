const assert = require("node:assert/strict");
const { spawnSync } = require("node:child_process");
const { test } = require("node:test");
const { chromium } = require("playwright");

const origin = "http://localhost:3181";
const shift = 63357;

test("full historical shift advances two windows and restores the same session", { timeout: 60000 }, async () => {
  const browser = await chromium.launch({ channel: process.env.PLAYWRIGHT_CHANNEL || "msedge" });
  try {
    const page = await browser.newPage();
    const prepared = page.waitForResponse(r => new URL(r.url()).pathname === "/api/demo/replay/" && r.request().method() === "POST");
    const url = `${origin}/replay/?shift=${shift}&full=1`;
    await page.goto(url);
    const run = await (await prepared).json();
    assert.match(run.session, /^[a-f\d-]{36}$/u);
    assert.equal(run.state.replay.started_at, null);
    const asUtc = value => Date.parse(value.replace(" ", "T") + "Z");
    assert.ok(asUtc(run.state.replay.end) - asUtc(run.state.replay.start) > 1200000);
    const snapshotUrl = `${origin}/api/demo/replay/${run.session}/`;
    await page.getByRole("button", { name: "Запустить смену" }).click();
    let previous = -1;
    for (const seconds of [601, 1201]) {
      // Move only this newly prepared QA session's server-clock origin.
      const code = [
        "import django, time",
        "django.setup()",
        "from voice.models import DemoRide",
        `ride = DemoRide.objects.get(pk='${run.session}')`,
        `ride.state['replay']['started_at'] = time.time() - ${seconds}`,
        "ride.save(update_fields=['state'])",
      ].join("\n");
      const moved = spawnSync("docker", ["exec", "driveassist-shift-qa-backend-1", "python", "-c", code], { encoding: "utf8" });
      assert.equal(moved.status, 0, moved.stderr);
      await page.reload();
      await page.waitForFunction(({ start, offset }) => {
        const displayed = document.querySelector(".case-clock strong")?.textContent;
        if (!displayed) return false;
        const toSeconds = value => value.split(":").reduce((seconds, part) => seconds * 60 + Number(part), 0);
        const elapsed = (toSeconds(displayed) - toSeconds(start) + 86400) % 86400;
        return elapsed >= offset && elapsed < offset + 30;
      }, { start: run.state.replay.start.slice(11, 19), offset: seconds });
      const { state, session } = await (await page.request.get(snapshotUrl)).json();
      assert.equal(session, run.session);
      const offset = state.recorded_sources.frame.offset;
      assert.ok(offset > previous && offset <= seconds + 10, `Unexpected frame offset ${offset}`);
      previous = offset;
    }
  } finally {
    await browser.close();
  }
});
