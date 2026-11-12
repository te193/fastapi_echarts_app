// Original page layout on the isolated trial port.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const {chromium} = require('playwright');
const origin = process.env.PREVIEW_URL || 'http://127.0.0.1:8001';
(async () => {
  fs.mkdirSync('.codex_tmp', {recursive:true});
  const browser=await chromium.launch({channel:'msedge',headless:true});
  try {
    const page=await browser.newPage({viewport:{width:1600,height:1000}});
    const errors=[]; page.on('pageerror', e=>errors.push(e.message));
    const start=Date.now();
    const [fullResponse]=await Promise.all([
      page.waitForResponse(r=>r.url().includes('/api/replenishment?') && r.status()===200,{timeout:30000}),
      page.goto(origin+'/replenishment?snapshot_date=2026-11-11',{waitUntil:'domcontentloaded'})
    ]);
    const full=await fullResponse.json();
    assert.equal(full.summary.replenish_qty,23938);
    assert.ok(full.items.length>0);
    await page.waitForSelector('#tableWrap .ag-row',{timeout:15000});
    assert.match(await page.locator('#tableWrap').innerText(),/当前可售天数/);
    assert.match(await page.locator('#tableWrap').innerText(),/总库存可支撑天数/);
    console.log('Full snapshot loaded in',((Date.now()-start)/1000).toFixed(2),'seconds');
    const loaded=page.waitForResponse(r=>r.url().includes('/api/replenishment?') && r.status()===200,{timeout:60000});
    await page.goto(origin+'/replenishment-level-preview?snapshot_date=2026-10-28&keyword=JKM-012a',{waitUntil:'domcontentloaded'});
    const data=await (await loaded).json();
    assert.match(page.url(),/\/replenishment\?/);
    assert.equal(data.items.length,1);
    assert.equal(data.items[0].level,'可售紧张，暂不新增补货');
    assert.equal(data.items[0].original_level,'库存充足');
    assert.equal(data.items[0].preview_support_days,2.93);
    assert.equal(data.items[0].replenish_qty,0);
    assert.equal(data.items[0].support_inventory_qty,
      data.items[0].available_total+data.items[0].stock_up_num+data.items[0].local_quantity);
    assert.equal(data.items[0].fulfillment_risk_label,'可售紧张');
    await page.waitForSelector('#tableWrap .ag-row',{timeout:30000});
    assert.equal(Number((await page.locator('#tableWrap .ag-row [col-id="total_support_days"]').first().innerText()).replaceAll(',','')),data.items[0].support_days);
    assert.equal(await page.locator('#dailyViewBtn').count(),1);
    assert.equal(await page.locator('#summaryViewBtn').count(),1);
    assert.equal(await page.locator('.side-nav').count(),1);
    assert.equal(await page.locator('#summaryGrid .action-kpi-card').count(),5);
    assert.equal(await page.locator('[data-level="可售紧张，暂不新增补货"]').count() > 0,true);
    const bounds=await page.locator('#tableWrap .ag-row [col-id="level"]').first().evaluate(cell=>{
      const badge=cell.querySelector('.status-pill'), a=cell.getBoundingClientRect(), b=badge.getBoundingClientRect();
      return {fits:b.left>=a.left && b.right<=a.right && b.top>=a.top && b.bottom<=a.bottom};
    });
    assert.equal(bounds.fits,true,'Layer badge must fit inside its own cell without overlapping MSKU');
    await page.screenshot({path:'.codex_tmp/original-layout-jkm.png',fullPage:true});
    const response=page.waitForResponse(r=>r.url().includes('/api/replenishment?')&&r.status()===200,{timeout:60000});
    await page.selectOption('#levelSelect','紧急补货');
    const filtered=await (await response).json();
    assert.equal(filtered.total,0);
    await page.waitForSelector('#tableWrap .empty-state');
    assert.deepEqual(errors,[]);
    console.log('PASS: original layout, JKM waiting-for-arrival + risk tag, unchanged quantity, excluded from urgent filter');
  } finally {await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
