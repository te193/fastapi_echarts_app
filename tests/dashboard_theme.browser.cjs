const assert = require("node:assert/strict");
const { chromium } = require("playwright");

// Run against a local dashboard instance, as with the other browser checks.
const origin = process.env.PREVIEW_URL || "http://127.0.0.1:8001";

async function panelBrightness(page, panel = page.locator(".panel").first()) {
  const { x, y } = await panel.boundingBox();
  const image = await page.screenshot({
    clip: { x: Math.ceil(x) + 22, y: Math.ceil(y) + 9, width: 1, height: 1 },
  });
  return page.evaluate(async (data) => {
    const pixel = new Image();
    pixel.src = "data:image/png;base64," + data;
    await pixel.decode();
    const ctx = document.createElement("canvas").getContext("2d");
    ctx.drawImage(pixel, 0, 0);
    const [r, g, b] = ctx.getImageData(0, 0, 1, 1).data;
    return (r + g + b) / 3;
  }, image.toString("base64"));
}

(async () => {
  const browser = await chromium.launch({ channel: "msedge", headless: true });
  try {
    const page = await browser.newPage({ reducedMotion: "reduce" });
    // The theme and sidebar must work independently of analytics and data services.
    await page.route("**/api/**", route => route.abort());
    await page.route("https://cdn.jsdelivr.net/**", route => route.abort());
    await page.goto(origin + "/page-usage");
    const toggle = page.getByRole("switch", { name: "深色模式" });
    assert.equal(await toggle.count(), 1, "Page has one theme switch");
    assert.equal(await toggle.evaluate(el => el.closest("header")?.contains(document.querySelector("h1"))), true,
      "The switch is visible beside the page title");
    const artwork = toggle.locator("canvas");
    assert.ok((await artwork.boundingBox()).width >= 32, "Pixel art remains legible at toolbar size");
    const stage = page.locator(".theme-stage");
    assert.ok((await stage.boundingBox()).height <= 44, "Switch fits a compact title bar");
    assert.equal(await page.locator(".theme-scene").evaluate(el => getComputedStyle(el).backgroundImage), "none",
      "The header itself is the backdrop for the artwork");
    const neon = toggle.locator("svg path").last();
    assert.equal(await neon.getAttribute("stroke-dasharray"), "40 60", "Continuous neon band wraps the glass");
    const pixels = () => artwork.evaluate(canvas => canvas.toDataURL());
    const sun = await pixels();
    const initialRim = await neon.getAttribute("stroke-dashoffset");
    await page.waitForTimeout(5600);
    assert.notEqual(await neon.getAttribute("stroke-dashoffset"), initialRim, "Rim wanders at rest");
    assert.equal(await pixels(), sun, "Dashboard holds the selected theme past the demo's auto-cycle");
    assert.equal(await toggle.getAttribute("aria-checked"), "false");
    assert.ok(await panelBrightness(page) > 180);
    await page.locator("#usageSearch").fill("标签");
    await toggle.click();
    await page.waitForTimeout(96);
    const switchIsLive = await toggle.evaluate(el => {
      const r = el.getBoundingClientRect();
      return el.contains(document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2));
    });
    assert.ok(switchIsLive, "The live dashboard button remains the pointer target throughout the slide");
    assert.ok(await panelBrightness(page) > 180, "Click starts from the visible light palette");
    await page.waitForTimeout(854);
    const dust = await pixels();
    const synchronized = await page.evaluate(() => {
      const opacity = Number(getComputedStyle(document.querySelector('.dashboard-theme-palette')).opacity);
      const knob = document.querySelector('.theme-knob');
      const track = document.querySelector('#dashboardThemeSwitch');
      const padding = parseFloat(knob.style.top);
      const travel = track.clientWidth - knob.offsetWidth - 2 * padding;
      const position = new DOMMatrix(getComputedStyle(knob).transform).m41;
      return Math.abs((position - padding) / travel + opacity - 1);
    });
    assert.ok(synchronized < .01, "Palette and knob share the same visible progress");
    const halfway = await panelBrightness(page);
    assert.ok(halfway > 90 && halfway < 175, "Panel is midway through the same slide, brightness " + halfway);
    await page.waitForTimeout(1050);
    const moon = await pixels();
    assert.equal(new Set([sun, dust, moon]).size, 3, "Source transition passes through a distinct particle frame");
    assert.equal(await page.locator("#usageSearch").inputValue(), "标签");
    assert.equal(await toggle.getAttribute("aria-checked"), "true");
    assert.ok(await panelBrightness(page) < 85, "Panel is visibly dark");
    await page.reload();
    assert.equal(await toggle.getAttribute("aria-checked"), "true");
    await page.goto(origin + "/");
    assert.ok(await panelBrightness(page) < 85, "Second page inherits dark mode");
    await toggle.focus();
    await page.keyboard.press("Space");
    assert.equal(await toggle.getAttribute("aria-checked"), "false");
    await page.waitForTimeout(2100);
    assert.ok(await panelBrightness(page) > 180, "Keyboard restores light mode");
    await toggle.click();
    await page.screenshot();
    await page.waitForTimeout(800);
    const beforeReverse = await panelBrightness(page);
    const box = await toggle.boundingBox();
    await page.mouse.click(box.x + box.width / 2, box.y + box.height / 2);
    assert.equal(await toggle.getAttribute("aria-checked"), "false", "Second pointer click reverses the slide");
    assert.ok(Math.abs(await panelBrightness(page) - beforeReverse) < 15, "Reversal starts at the visible color");
    await page.waitForTimeout(2100);
    assert.ok(await panelBrightness(page) > 180);
    await toggle.focus();
    await page.keyboard.press("Enter");
    await page.goto(origin + "/label-analysis");
    const dialog = page.locator("#laCatalog");
    await dialog.evaluate(element => element.showModal());
    assert.ok(await panelBrightness(page, dialog) < 85, "Native modal is visibly dark");
    console.log("Theme switch, rendered colors, keyboard and persistence passed");
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
