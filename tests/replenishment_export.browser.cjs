const {chromium} = require("playwright");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const origin = process.env.PREVIEW_URL || "http://127.0.0.1:8000";
(async () => {
  const browser = await chromium.launch({channel:"msedge", headless:true});
  try {
    const page = await browser.newPage({viewport:{width:1536,height:840},acceptDownloads:true});
    const errors = [];
    page.on("pageerror", e => errors.push(e.message));
    let release;
    const slow = new Promise(resolve => {release = resolve;});
    const requests = [];
    await page.route("**/api/replenishment/export?*", async route => {
      requests.push(route.request());
      if (requests.length === 1) {
        await slow;
        return route.fulfill({status:503, json:{detail:"补货数据服务暂时不可用，请稍后重试。"}});
      }
      return route.continue();
    });
    await page.goto(origin+"/replenishment?keyword=QP115a&category_period_days=90",{waitUntil:"domcontentloaded",timeout:45000});
    const button = page.locator("#exportReplenishmentBtn");
    const notice = page.locator("#exportNotice");
    await page.waitForFunction(() => document.getElementById("keywordInput").value === "QP115a");
    await button.scrollIntoViewIfNeeded();
    const before = await button.boundingBox();
    const toolbar = page.locator(".alert-table-actions:has(#exportReplenishmentBtn)");
    const geometry = () => toolbar.locator("button").evaluateAll(buttons => buttons.map(el => {
      const {x, width, height} = el.getBoundingClientRect();
      return [x, width, height];
    }));
    const initial = await geometry();
    assert.equal(before.height, initial[1][2]);
    assert.ok(before.width <= initial[1][1] + 16);
    async function checkLayout() {
      assert.deepEqual(await geometry(), initial);
      // The decorative sweep intentionally crosses the edge. Only the text must fit.
      const box = await button.boundingBox();
      const label = await button.locator("#exportLabel").boundingBox();
      assert.ok(label.x >= box.x + 4 && label.x + label.width <= box.x + box.width - 4);
      assert.ok(label.y >= box.y + 2 && label.y + label.height <= box.y + box.height - 2);
    }
    if (process.env.EXPORT_PREVIEW) await toolbar.screenshot({path:".codex_tmp/export-toolbar.png"});
    assert.equal(await button.textContent(),"导出明细");
    await button.focus();
    await page.keyboard.press("Enter");
    await page.waitForSelector('#exportReplenishmentBtn[data-state="waiting"]');
    assert.ok(await button.isDisabled());
    assert.equal(await button.getAttribute("aria-busy"),"true");
    assert.doesNotMatch(await button.textContent(),/%/);
    await page.keyboard.press("Enter");
    await page.keyboard.press("Enter");
    await page.mouse.dblclick(before.x + 20, before.y + 15);
    await button.dispatchEvent("click");
    await page.waitForTimeout(1050);
    await checkLayout();
    assert.equal(requests.length,1);
    assert.ok(requests[0].url().includes("keyword=QP115a"));
    assert.ok(new URL(requests[0].url()).searchParams.get("batch_id"));
    assert.ok(!requests[0].url().includes("page_size"));
    console.log("PASS: repeated mouse clicks and Enter sent one export");
    release();
    await page.waitForSelector('#exportNotice[data-state="error"]');
    assert.match(await notice.innerText(),/补货数据服务暂时不可用/);
    assert.ok(await button.isEnabled());
    assert.equal(await button.textContent(),"导出失败，点击重试");
    assert.equal(await button.getAttribute("data-state"),"failed");
    await page.waitForTimeout(300);
    await checkLayout();
    const colors = await button.evaluate(el=>[getComputedStyle(el).color,getComputedStyle(el).borderColor]);
    assert.equal(colors[0], colors[1]);
    assert.ok(Number(colors[0].match(/\d+/g)[0]) > Number(colors[0].match(/\d+/g)[1]));
    if(process.env.EXPORT_PREVIEW) await button.screenshot({path:".codex_tmp/export-failed.png"});
    console.log(await button.textContent(),await notice.innerText(),colors);
    const response = page.waitForResponse(r => r.url().includes("/api/replenishment/export?") && r.ok());
    const first = page.waitForEvent("download", {timeout:45000});
    await button.click();
    const result = await first;
    assert.equal(requests[1].url(),requests[0].url());
    assert.notEqual(requests[1].headers()["x-export-id"],requests[0].headers()["x-export-id"]);
    assert.match(result.suggestedFilename(),/^replenishment_.*\.xlsx$/);
    const data = fs.readFileSync(await result.path());
    assert.equal(data.subarray(0,2).toString(),"PK");
    assert.ok(await button.isDisabled());
    const rows = (await response).headers()["x-export-rows"];
    assert.match(rows, /^\d+$/);
    assert.equal(await button.textContent(),"✓ 已导出 " + Number(rows).toLocaleString("zh-CN") + " 行");
    console.log(await button.textContent());
    assert.equal(await button.evaluate(el=>el.style.getPropertyValue("--export-progress")),"100%");
    await checkLayout();
    assert.equal(await button.getAttribute("data-state"),"done");
    if(process.env.EXPORT_PREVIEW) await button.screenshot({path:".codex_tmp/export-done.png"});
    const second = page.waitForEvent("download",{timeout:6000});
    await page.locator("#exportDownload").click();
    assert.deepEqual(fs.readFileSync(await (await second).path()),data);
    assert.equal(requests.length,2);
    await notice.waitFor({state:"hidden", timeout:4000});
    await page.waitForSelector('#exportReplenishmentBtn[data-state="idle"]',{timeout:1000});
    assert.ok(await button.isEnabled());
    assert.equal(await button.textContent(),"导出明细");
    await checkLayout();
    assert.deepEqual(errors,[]);
    console.log("PASS: red failure + server message, retry, real XLSX, 100%, reset, re-download");
  } finally { await browser.close(); }
})().catch(e=>{console.error(e);process.exitCode=1;});
