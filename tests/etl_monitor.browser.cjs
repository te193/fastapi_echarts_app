// Run against a local preview and a log directory with multiple recorded runs.
const {chromium} = require("playwright");
const assert = require("node:assert/strict");
const origin = process.env.PREVIEW_URL || "http://127.0.0.1:8000";
(async () => {
  const browser = await chromium.launch({channel: "msedge", headless: true});
  try {
    const page = await browser.newPage({viewport:{width:1440, height:990}});
    const errors = [];
    page.on("pageerror", err => errors.push(err.message));
    await page.goto(origin + "/etl-monitor", {waitUntil:"domcontentloaded"});
    const steps = page.locator("#runSteps [data-status].etl-step");
    await steps.first().waitFor({timeout: 10000});
    assert.equal(await steps.count(), 7);
    const bars = page.locator("#historyBars button");
    assert.ok(await bars.count() > 1);
    for (const [name, width, height] of [["wide",1440,990],["laptop",1280,860],["mobile",390,844]]) {
      await page.setViewportSize({width,height});
      await page.waitForTimeout(250);
      const layout = await page.evaluate(() => ({
        overflow: document.documentElement.scrollWidth - innerWidth,
        clipped: Array.from(document.querySelectorAll(".etl-step,.etl-source,.etl-card,#runMetrics"))
          .filter(e => e.scrollWidth > e.clientWidth + 2).map(e => e.className)
      }));
      if (process.env.ETL_PREVIEW) await page.screenshot({path:process.env.ETL_PREVIEW + "-" + name + ".png", fullPage:true});
      assert.deepEqual(layout,{overflow:0,clipped:[]}, name + " " + JSON.stringify(layout));
    }
    await page.setViewportSize({width:1440,height:990});
    const prior = bars.nth((await bars.count()) - 2);
    const run = await prior.getAttribute("data-run");
    await prior.click();
    await page.waitForFunction(id=>document.querySelector("#runSelect").value===id,run);
    assert.equal(new URL(page.url()).searchParams.get("run_stamp"),run);
    await page.locator("#runSelect").selectOption("");
    await page.waitForFunction(()=>!location.search && !document.querySelector("#refreshRun").disabled);
    await page.locator("#refreshRun").click();
    await page.waitForFunction(()=>!document.querySelector("#refreshRun").disabled);
    await page.evaluate(()=>localStorage.setItem("dashboard.theme","dark"));
    await page.reload();
    await steps.first().waitFor();
    if (process.env.ETL_PREVIEW) await page.screenshot({path:process.env.ETL_PREVIEW + "-dark.png",fullPage:true});
    assert.deepEqual(errors,[]);
    console.log("PASS monitor desktop, laptop, mobile, history, refresh, dark mode");
  } finally { await browser.close(); }
})().catch(error=>{console.error(error);process.exitCode=1;});
