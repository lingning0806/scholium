const assert = require("node:assert/strict");
const { chromium } = require("playwright");
const [, , url, pdf] = process.argv;

async function mouseClick(page, locator) {
  await locator.scrollIntoViewIfNeeded();
  const box = await locator.boundingBox();
  assert(box && box.width > 0 && box.height > 0, "button box missing");
  await page.mouse.click(box.x + box.width / 2, box.y + box.height / 2);
}

async function assertCleanGeometry(page, label) {
  const res = await page.evaluate(() => {
    const docOverflow = document.documentElement.scrollWidth - document.documentElement.clientWidth;
    const header = document.querySelector("header");
    const hBox = header ? header.getBoundingClientRect() : null;
    return {
      docOverflow,
      innerWidth: window.innerWidth,
      innerHeight: window.innerHeight,
      headerTop: hBox ? hBox.top : 0,
      theme: document.documentElement.getAttribute("data-theme"),
    };
  });
  assert(res.docOverflow <= 1, `${label}: horizontal overflow ${res.docOverflow}`);
  assert(res.headerTop >= -1, `${label}: header clipped at top ${res.headerTop}`);
  return res;
}

async function run() {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const page = await browser.newPage({
      viewport: { width: 1280, height: 800 },
      deviceScaleFactor: 1.5,
    });
    page.setDefaultTimeout(12000);
    const errors = [];
    page.on("pageerror", (e) => errors.push(e.message));
    await page.route("**/*", (r) => {
      if (!r.request().url().startsWith(url)) return r.abort();
      return r.continue();
    });

    await page.goto(url);
    const button = (name) => page.getByRole("button", { name, exact: true });

    await mouseClick(page, button("用路径打开（不复制）"));
    await page.getByPlaceholder(/粘贴本地 PDF/).fill('"' + pdf + '"');
    await mouseClick(page, button("导入并开书"));

    await page.getByLabel("OCR 引擎").waitFor();
    await page.locator('[data-page-num="1"] canvas[data-tone="paper"]').waitFor();
    await assertCleanGeometry(page, "desktop-paper-initial");

    // Stage-1 recognition
    await mouseClick(page, button("识别当前页"));
    const panel = page.getByRole("region", { name: "本页识别与笔记" });
    await panel.getByText("Die Erkenntiliss iſt hier.").waitFor();

    // Expand Stage-2 crop refine panel via real click
    await mouseClick(page, button("裁片精读"));
    await panel.getByText("第二阶段裁片精读（不自动覆盖当前正文）").waitFor();
    await assertCleanGeometry(page, "desktop-paper-refine-open");

    // Select both lines (line 0 and line 1)
    await page.getByLabel("选择第 1 行精读").check();
    await page.getByLabel("选择第 2 行精读").check();

    // Trigger Stage-2 crop refinement
    await mouseClick(page, button("生成精读候选"));
    await panel.locator('[data-refine-result="ready"]').waitFor();

    // Verify real PNG decoding of crop thumbnails and zero auto-overwrite of Stage-1 view
    const imgInfo = await panel.evaluate(() => {
      const imgs = Array.from(document.querySelectorAll('[data-refine-result="ready"] img'));
      return imgs.map((img) => ({
        complete: img.complete,
        naturalWidth: img.naturalWidth,
        naturalHeight: img.naturalHeight,
      }));
    });
    assert(imgInfo.length >= 1, `expected >= 1 crop thumbnail, got ${imgInfo.length}`);
    for (const im of imgInfo) {
      assert(im.complete && im.naturalWidth > 0 && im.naturalHeight > 0, `image decode failed: ${JSON.stringify(im)}`);
    }
    assert.equal(await panel.getByText("Die Erkenntiliss iſt hier.", { exact: true }).count(), 2);
    assert.equal(await panel.getByText("原转写：Die Erkenntiliss iſt hier.").count(), 1);
    const line0TextBefore = await page.locator('[data-page-num="1"] [data-ocr-line="0"]').textContent();
    assert.match(line0TextBefore || "", /Erkenntiliss/);

    // Compact high-zoom viewport + Dark theme check BEFORE clicking adopt
    await page.setViewportSize({ width: 975, height: 514 });
    await mouseClick(page, page.getByLabel("切换日夜主题"));
    const compactStats = await assertCleanGeometry(page, "compact-975x514-dark");
    assert.equal(compactStats.theme, "dark");

    // Explicit adoption via mouse click in compact dark viewport
    assert(await button("合并勾选行并标为人工校订").isDisabled());
    await page.getByLabel(/已逐行核对整页/).check();
    await mouseClick(page, button("合并勾选行并标为人工校订"));
    await panel.getByText("Die Erkenntniss ist hier.").first().waitFor();
    await panel.getByText(/人工校订/).first().waitFor();

    // Switch back to paper & verify OcrLayer updated and search jump-back hits updated text
    await mouseClick(page, page.getByLabel("切换日夜主题"));
    await page.setViewportSize({ width: 1280, height: 800 });
    await page.waitForFunction(()=>document.querySelector('[data-page-num="1"] [data-ocr-line="0"]')?.textContent.includes("Erkenntniss"));
    const line0TextAfter = await page.locator('[data-page-num="1"] [data-ocr-line="0"]').textContent();
    assert.equal((line0TextAfter || "").trim(), "Die Erkenntniss ist hier.");

    await mouseClick(page, button("全书检索"));
    const searchInput = page.getByPlaceholder("输入原文或中文关键词检索全书…");
    await searchInput.fill("Erkenntniss");
    await searchInput.press("Enter");
    const hitBtn = page.getByRole("button", { name: /Die Erkenntniss/i }).first();
    await hitBtn.waitFor();
    await mouseClick(page, hitBtn);
    await page.locator('[data-page-num="1"] [data-citation-fragment]').first().waitFor();
    await mouseClick(page, button("关闭引文定位"));
    await mouseClick(page, button("对照原图第 1 行"));
    await page.locator('[data-page-num="1"] .scholium-jump-pulse').waitFor();

    await assertCleanGeometry(page, "desktop-post-adopt");
    assert.deepEqual(errors, []);
    console.log("PASS ocrRefine browser E2E (desktop + 975x514 + paper/dark + image decode + explicit adopt + search)");
  } finally {
    await browser.close();
  }
}

run().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
