// Run against the isolated preview server. Requires Playwright and headless Edge.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const {chromium} = require('playwright');
const origin = process.env.PREVIEW_URL || 'http://127.0.0.1:8001';

(async () => {
  fs.mkdirSync('.codex_tmp', {recursive:true});
  const browser = await chromium.launch({channel:process.env.PLAYWRIGHT_CHANNEL || 'msedge', headless:true});
  try {
    const page = await browser.newPage({viewport:{width:1600,height:1000}});
    const errors = [], writes = [];
    page.on('pageerror', error => errors.push(error.message));
    page.on('request', request => {if (request.method() !== 'GET') writes.push(request.method() + ' ' + request.url());});
    async function settled() {
      await page.waitForFunction(() => document.querySelector('#tableWrap').getAttribute('aria-busy') === 'false');
    }
    async function action(fn) {
      await Promise.all([page.waitForResponse(r => r.url().includes('/api/replenishment-level-preview') && r.request().method() === 'GET'), fn()]);
      await settled();
    }
    await page.goto(origin + '/replenishment-level-preview');
    await settled();
    assert.equal(await page.locator('.summary-card').count(), 8);
    assert.equal(await page.locator('#previewRows tr').count(), 50);
    const first = await page.locator('#previewRows tr').first().innerText();
    await action(() => page.locator('#nextPage').click());
    assert.match(await page.locator('#pageInfo').innerText(), /第 2 /);
    assert.notEqual(await page.locator('#previewRows tr').first().innerText(), first);
    await action(() => page.getByRole('button', {name:/紧急但原补货为0/}).click());
    assert.equal(await page.locator('#urgentZeroOnly').isChecked(), true);
    for (const tr of await page.locator('#previewRows tr').all()) {
      assert.equal(await tr.locator('td').nth(3).innerText(), '紧急补货');
      assert.equal(await tr.locator('td').nth(4).innerText(), '0');
    }
    await action(() => page.getByRole('button', {name:/无法计算/}).click());
    assert.equal(await page.locator('#newLevel').inputValue(), '无法计算');
    assert.match(await page.locator('#previewRows tr').first().innerText(), /待核验/);
    await action(() => page.locator('#changedOnly').check());
    assert.match(await page.locator('#previewRows').innerText(), /没有记录/);
    await page.goto(origin + '/replenishment-level-preview?snapshot_date=2026-10-28&keyword=JKM-012a');
    await settled();
    assert.equal(await page.locator('#previewRows tr').count(), 1);
    const historic = await page.locator('#previewRows').innerText();
    assert.match(historic, /紧急补货/); assert.match(historic, /2\.93/);
    assert.equal(await page.locator('#previewRows tr td').nth(4).innerText(), '0');
    await page.screenshot({path:'.codex_tmp/preview-jkm.png',fullPage:true});

    // Slow obsolete request must never replace the result of a newer query.
    await page.route('**/api/replenishment-level-preview?**', async route => {
      if (new URL(route.request().url()).searchParams.get('keyword') === 'SLOW') {
        await new Promise(resolve => setTimeout(resolve, 700));
      }
      try {await route.continue();} catch (_) { /* aborted obsolete request */ }
    });
    await page.locator('#keyword').fill('SLOW'); await page.getByRole('button', {name:'查询对照'}).click();
    await page.locator('#keyword').fill('JKM-012a');
    await action(() => page.getByRole('button', {name:'查询对照'}).click());
    await page.waitForTimeout(800);
    assert.match(await page.locator('#previewRows').innerText(), /JKM-012a/);
    await page.unroute('**/api/replenishment-level-preview?**');

    await page.setViewportSize({width:390,height:844});
    await page.screenshot({path:'.codex_tmp/preview-mobile.png',fullPage:true});
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1), true);
    // A store absent from a new date must stay explicit, not silently disappear.
    await page.goto(origin + '/replenishment-level-preview?store=__missing_store__');
    await settled();
    assert.equal(await page.locator('#store').inputValue(), '__missing_store__');
    assert.equal(new URL(page.url()).searchParams.get('store'), '__missing_store__');
    assert.match(await page.locator('#previewRows').innerText(), /没有记录/);
    await page.reload(); await settled();
    assert.equal(await page.locator('#store').inputValue(), '__missing_store__');
    await page.route('**/api/replenishment-level-preview?**', route => route.fulfill({status:503,contentType:'application/json',body:JSON.stringify({detail:'测试读取失败'})}));
    await action(() => page.getByRole('button', {name:'查询对照'}).click());
    assert.equal(await page.locator('#errorMessage').isVisible(), true);
    assert.equal(await page.locator('#previewRows tr').count(), 0);
    assert.equal(await page.locator('.summary-card').count(), 0);
    assert.deepEqual(errors, []); assert.deepEqual(writes, []);
    console.log('PASS: cards, zero-quantity risks, pagination, unknown groups, history case, stale requests, mobile, errors, GET-only browser requests');
  } finally {await browser.close();}
})().catch(error => {console.error(error); process.exitCode=1;});
