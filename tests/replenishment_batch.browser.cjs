// A preview with a regular decision. The first list carries an expired token.
// All subsequent requests, including rejection and file generation, reach FastAPI.
const { chromium } = require("playwright");
const assert = require("node:assert/strict");
const origin = process.env.PREVIEW_URL || "http://127.0.0.1:8001";
const keyword = process.env.TEST_MSKU || "QP115a";

(async () => {
  const browser = await chromium.launch({channel: "msedge", headless: true});
  try {
    const page = await browser.newPage({viewport: {width: 1600, height: 930}, acceptDownloads:true});
    const errors = [], paths = [], expired = "expired-preview";
    let attempts = 0, fresh, lists = 0;
    page.on("pageerror", e => errors.push(e.message));
    page.on("request", r => {
      const url = new URL(r.url());
      if (url.pathname.startsWith("/api/replenishment/") && !url.pathname.endsWith("/progress")) {
        paths.push([url.pathname.split("/").pop(), url.searchParams.get("batch_id")]);
      }
    });
    await page.route("**/*", route => {
      return new URL(route.request().url()).origin === new URL(origin).origin ? route.continue() : route.abort();
    });
    await page.route("**/api/replenishment?*", async route => {
      attempts++;
      const response = await route.fetch({timeout:90000});
      assert.equal(response.status(), 200);
      const json = await response.json();
      fresh = json.batch_id;
      if (attempts === 1) json.batch_id = expired;
      lists++;
      await route.fulfill({response, json});
    });
    await page.goto(origin + "/replenishment?keyword=" + encodeURIComponent(keyword), {waitUntil:"domcontentloaded"});
    const button = page.locator("#exportReplenishmentBtn");
    const link = page.locator("#tableWrap .rd-link").first();
    await link.waitFor({timeout:60000});
    assert.ok(fresh && fresh !== expired);
    await link.click();
    await page.locator("#regularDetail").waitFor();
    assert.ok((await page.locator("#regularDetail").innerText()).length > 30);
    await page.locator("#countriesView").click();
    await page.locator("#countryMetricsWrap").getByText("补货数据已更新", {exact:false}).waitFor();
    await page.locator("#countryDrawerCloseBtn").click();
    await button.click();
    await page.locator("#exportNotice").getByText("重新发布", {exact:false}).waitFor();
    await page.waitForFunction(() => !document.getElementById("exportReplenishmentBtn").disabled);
    assert.equal(lists, 2);
    assert.deepEqual(paths, [["country-metrics",expired], ["export",expired]]);
    await link.click();
    await page.locator("#countriesView").click();
    await page.locator("#countrySummaryGrid .country-summary-card").first().waitFor();
    await page.locator("#countryDrawerCloseBtn").click();
    await page.locator("[data-flow-type]").first().click();
    await page.locator("#flowSummaryGrid .country-summary-card").first().waitFor();
    await page.locator("#flowDrawerCloseBtn").click();
    const file = page.waitForEvent("download", {timeout:60000});
    await button.click();
    assert.equal(await (await file).failure(), null);
    assert.deepEqual(paths.slice(2), [["country-metrics",fresh], ["level-flow",fresh], ["export",fresh]]);
    assert.deepEqual(errors, []);
    console.log("PASS: stale drawer and export refused, list reloaded, new token used for country/flow/XLSX");
  } finally {
    await browser.close();
  }
})().catch(err => { console.error(err); process.exitCode = 1; });
