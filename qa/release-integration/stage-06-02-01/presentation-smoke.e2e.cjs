const assert = require("node:assert/strict");
const { test } = require("node:test");
const { chromium } = require("playwright");

const origin = "http://localhost:3181";

test("the local presentation exposes the QR, one replay entrance and Swagger", async () => {
  const browser = await chromium.launch({ channel: process.env.PLAYWRIGHT_CHANNEL || "msedge" });
  try {
    const page = await browser.newPage({ viewport: { width: 1280, height: 900 } });
    await page.route("**/*", route => new URL(route.request().url()).origin === origin
      ? route.continue()
      : route.abort());
    await page.goto(origin);
    await page.getByRole("heading", { name: "Что умеет Драйви" }).waitFor();
    const qr = page.getByRole("link", { name: /Попробуйте на телефоне/ });
    assert.equal(await qr.getAttribute("href"), "https://drive-assist.ru/");
    assert.equal(await qr.locator("img").getAttribute("src"), "/drive-assist-qr.png");
    const png = await page.request.get(origin + "/drive-assist-qr.png");
    assert.equal(png.status(), 200);
    assert.match(png.headers()["content-type"], /^image\/png/);
    const replay = page.locator("#live-check").getByRole("link", { name: "Загрузить CSV жюри" });
    assert.equal(await page.locator("#live-check a").count(), 1);
    assert.match(await replay.getAttribute("href"), /^\/replay\/?$/);
    await replay.click();
    await page.waitForURL(/\/replay\/?$/);
    const swagger = await page.request.get(origin + "/api/docs/");
    assert.equal(swagger.status(), 200);
    assert.match(await swagger.text(), /swagger-ui/i);
  } finally {
    await browser.close();
  }
});
