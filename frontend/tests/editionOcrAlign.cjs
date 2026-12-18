const path = require("node:path");
const assert = require("node:assert/strict");
const { chromium } = require("playwright");

const [, , url, enScanPdfPath, shotsDir] = process.argv;

async function mouseClick(page, locator) {
  await locator.waitFor({ state: "visible" });
  await page.waitForFunction(
    (el) => el && !el.disabled,
    await locator.elementHandle(),
    { timeout: 15000 }
  );
  await locator.scrollIntoViewIfNeeded();
  const box = await locator.boundingBox();
  assert(box && box.width > 0 && box.height > 0, "button box missing");
  assert(
    await locator.evaluate((el) => {
      const r = el.getBoundingClientRect();
      return (
        r.top >= 0 &&
        r.bottom <= innerHeight &&
        r.left >= 0 &&
        r.right <= innerWidth &&
        el.contains(document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2))
      );
    }),
    "control obstructed or outside viewport"
  );
  await page.mouse.click(box.x + box.width / 2, box.y + box.height / 2);
}

async function assertCleanGeometry(page, label) {
  const res = await page.evaluate(() => {
    const docOverflow = document.documentElement.scrollWidth - document.documentElement.clientWidth;
    const header = document.querySelector("header.reader-bar");
    const clippedControls = [];
    if (header) {
      for (const el of header.querySelectorAll("button, input, select")) {
        if (!el.getClientRects().length || !el.offsetWidth) continue;
        const r = el.getBoundingClientRect();
        if (r.left < -0.5 || r.right > innerWidth + 0.5 || r.bottom > innerHeight + 0.5) {
          clippedControls.push(el.getAttribute("aria-label") || el.textContent?.trim() || "ctrl");
        }
      }
    }
    return {
      docOverflow,
      headerOverflow: header ? header.scrollWidth - header.clientWidth : 0,
      clippedControls,
    };
  });
  assert(res.docOverflow <= 0, `${label}: doc horizontal overflow ${res.docOverflow}`);
  assert(res.headerOverflow <= 0, `${label}: header horizontal overflow ${res.headerOverflow}`);
  assert.deepEqual(res.clippedControls, [], `${label}: clipped header controls ${res.clippedControls.join(", ")}`);
  return res;
}

async function run() {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const context = await browser.newContext({
      viewport: { width: 1440, height: 900 },
      deviceScaleFactor: 1.5,
    });
    const page = await context.newPage();
    page.setDefaultTimeout(20000);
    const errors = [];
    const serverErrors = [];
    const ocrRequests = [];
    page.on("pageerror", (e) => errors.push(e.message));
    page.on("request", (req) => {
      if (req.url().includes("/ocr/")) ocrRequests.push(req.url());
    });
    page.on("response", (res) => {
      if (res.status() >= 500) serverErrors.push(`${res.status()} ${res.url()}`);
    });

    await page.goto(url, { waitUntil: "domcontentloaded" });
    await page.getByText("康德先验观念论扫描对照测试").first().waitFor();
    await mouseClick(page, page.getByRole("button", { name: /^(开始|继续)阅读$/ }).first());
    await page.getByLabel("跳转页码").waitFor();

    // Switch into Reflow mode
    await mouseClick(page, page.getByRole("button", { name: "重排", exact: true }));
    await page.locator('[data-reflow-page="1"]').waitFor();
    await page.getByText("康德在 B132 明确主张").first().waitFor();

    // 1. Attach scan-only EN PDF -> notice scan_only_pending_ocr -> see OCR panel
    await mouseClick(page, page.getByLabel("多语言版本管理"));
    const dialog = page.getByRole("dialog", { name: "多语言版本管理" });
    await dialog.waitFor();
    await dialog.getByLabel("本地版本路径").fill(enScanPdfPath);
    await dialog.getByLabel("版本名称").fill("Allison 英文扫描原版");
    await dialog.getByLabel("版本短标签").fill("EN");
    await dialog.getByLabel("版本语言").selectOption("en");
    await mouseClick(page, dialog.getByRole("button", { name: "挂载对照版本" }));

    await dialog.getByText(/纯扫描 PDF/).first().waitFor({ timeout: 25000 });
    const ocrPanel = dialog.locator("[data-edition-ocr-panel]").first();
    await ocrPanel.waitFor();
    await page.screenshot({ path: path.join(shotsDir, "01_modal_scan_ocr_panel.png"), scale: "css" });

    // 2. Click "开始 OCR 并对齐" -> wait for enabled & real batch Vision OCR + auto alignment
    const ocrBtn = ocrPanel.getByRole("button", { name: "开始 OCR 并对齐" });
    await ocrBtn.waitFor();
    await page.waitForFunction((el) => el && !el.disabled, await ocrBtn.elementHandle(), { timeout: 15000 });
    await mouseClick(page, ocrBtn);
    await dialog.getByText(/已完成版本 .* 本地 OCR 识别与自动对齐/).waitFor({ timeout: 60000 });
    const edRow = dialog.locator("[data-edition-row]").filter({ hasText: "Allison 英文扫描原版" });
    await edRow.getByText("已对齐").waitFor();
    assert.match(await edRow.innerText(), /OCR：4\/4 页/);
    await page.screenshot({ path: path.join(shotsDir, "02_modal_ocr_aligned.png"), scale: "css" });

    await mouseClick(page, dialog.getByLabel("关闭版本管理"));

    // 3. Hover B132 segment & expand EN OCR parallel card -> verify honest OCR badge
    const targetSegId = await page
      .locator("[data-segment-id]")
      .filter({ hasText: "康德在 B132 明确主张" })
      .first()
      .getAttribute("data-segment-id");
    assert(targetSegId, "missing segment_id on B132 paragraph");

    const wrap = page.locator(`[data-segment-id="${targetSegId}"]`).first();
    await wrap.hover();
    await mouseClick(page, wrap.locator(`[data-parallel-pill="${targetSegId}"]`));

    const card = page.locator(`[data-parallel-card][data-segment-id="${targetSegId}"]`).first();
    await card.waitFor();
    const cardText = await card.innerText();
    assert.match(cardText, /EN/);
    assert.match(cardText, /OCR/);
    assert.match(cardText, /Kant argues in B132/i);
    await card.locator("[data-parallel-ocr-badge]").waitFor();
    await assertCleanGeometry(page, "ocr_card_expanded");
    await page.screenshot({ path: path.join(shotsDir, "03_parallel_ocr_card.png"), scale: "css" });

    // 4. Click page pill inside ParallelBlockCard -> jumps straight to EN scanned source PDF + OcrLayer
    const openBtn = card.locator(`[data-parallel-open-source="${targetSegId}"]`);
    await openBtn.waitFor();
    await mouseClick(page, openBtn);
    await page.locator('[data-page-num="2"] [data-ocr-line]').first().waitFor({ timeout: 20000 });
    await page.waitForFunction(
      () => {
        const pg2 = document.querySelector('[data-page-num="2"]');
        const c = pg2?.querySelector("canvas");
        if (!c || c.width === 0 || c.height === 0) return false;
        const lines = Array.from(pg2.querySelectorAll("[data-ocr-line]"));
        const text = lines.map((n) => n.textContent || "").join(" ");
        return lines.length >= 2 && /Kant argues in B132/i.test(text);
      },
      undefined,
      { timeout: 15000 }
    );
    assert(
      ocrRequests.some((u) => /\/ocr\/2\?edition=/.test(u)),
      `expected edition-scoped OCR request, got: ${ocrRequests.join(", ")}`
    );
    await page.screenshot({ path: path.join(shotsDir, "04_scan_pdf_with_ocr_layer.png"), scale: "css" });

    // 5. Switch back to Reflow on the OCR'd EN edition -> check reverse EN -> ZH comparison & dark mode
    await mouseClick(page, page.getByRole("button", { name: "重排", exact: true }));
    await page.getByText(/Kant argues in B132/i).first().waitFor({ timeout: 20000 });
    const enWrap = page.locator("[data-segment-id]").filter({ hasText: /Kant argues in B132/i }).first();
    const enSegId = await enWrap.getAttribute("data-segment-id");
    assert(enSegId);
    await enWrap.hover();
    await mouseClick(page, enWrap.locator(`[data-parallel-pill="${enSegId}"]`));
    const zhCard = page.locator(`[data-parallel-card][data-segment-id="${enSegId}"]`).first();
    await zhCard.waitFor();
    assert.match(await zhCard.innerText(), /康德在 B132/);

    // Multi-viewport + dark theme geometry check
    await mouseClick(page, page.getByLabel("切换日夜主题"));
    await page.waitForFunction(() => document.documentElement.getAttribute("data-theme") === "dark");
    await assertCleanGeometry(page, "dark_1440x900");
    await page.screenshot({ path: path.join(shotsDir, "05_reverse_dark_1440.png"), scale: "css" });

    await page.setViewportSize({ width: 1100, height: 680 });
    await page.waitForTimeout(150);
    await assertCleanGeometry(page, "compact_1100x680");

    await page.setViewportSize({ width: 390, height: 844 });
    await page.waitForTimeout(150);
    await assertCleanGeometry(page, "mobile_390x844");
    await page.screenshot({ path: path.join(shotsDir, "06_mobile_390.png"), scale: "css" });

    assert.deepEqual(errors, [], `Uncaught pageerrors: ${errors.join(" | ")}`);
    assert.deepEqual(serverErrors, [], `HTTP 5xx responses: ${serverErrors.join(" | ")}`);
    console.log("editionOcrAlign.cjs: ALL ASSERTIONS PASSED");
  } finally {
    await browser.close();
  }
}

run().catch((err) => {
  console.error(err);
  process.exit(1);
});
