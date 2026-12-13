const path = require("node:path");
const assert = require("node:assert/strict");
const { chromium } = require("playwright");

const [, , url, pdfPath, shotsDir] = process.argv;

async function mouseClick(page, locator) {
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
    "control obstructed"
  );
  await page.mouse.click(box.x + box.width / 2, box.y + box.height / 2);
}

async function assertCleanGeometry(page, label) {
  const res = await page.evaluate(() => {
    const docOverflow = document.documentElement.scrollWidth - document.documentElement.clientWidth;
    const header = document.querySelector("header");
    const hBox = header ? header.getBoundingClientRect() : null;
    return {
      docOverflow,
      headerHeight: hBox ? Math.round(hBox.height) : 0,
      headerOverflow: header ? header.scrollWidth - header.clientWidth : 0,
      theme: document.documentElement.getAttribute("data-theme"),
    };
  });
  assert(res.docOverflow <= 0, `${label}: horizontal overflow ${res.docOverflow}`);
  assert.equal(res.headerOverflow, 0, `${label}: header overflow`);
  assert(res.headerHeight < 60, `${label}: header height ${res.headerHeight}`);
  return res;
}

async function run() {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const context = await browser.newContext({
      viewport: { width: 1280, height: 800 },
      deviceScaleFactor: 1.5,
    });
    const page = await context.newPage();
    page.setDefaultTimeout(15000);
    const errors = [];
    const serverErrors = [];
    page.on("pageerror", (e) => errors.push(e.message));
    page.on("response", (res) => {
      if (res.status() >= 500) serverErrors.push(`${res.status()} ${res.url()}`);
    });

    await page.goto(url);
    await page.getByText("打开第一本书").waitFor();

    const pathToggle = page.getByRole("button", { name: "用路径打开（不复制）" });
    if (await pathToggle.isVisible()) await mouseClick(page, pathToggle);
    await page.getByLabel("本地 PDF 路径").fill(pdfPath);
    await mouseClick(page, page.getByRole("button", { name: "导入并开书" }));
    await page.getByRole("button", { name: "从第 1 页开始" }).first().waitFor();
    await mouseClick(page, page.getByRole("button", { name: "从第 1 页开始" }).first());
    await page.locator('[data-page-num="1"] canvas[data-tone]').waitFor();

    // 1. Switch to 重排 mode
    await mouseClick(page, page.getByRole("button", { name: "重排", exact: true }));
    await page.locator('[data-reflow-page="1"]').waitFor();
    const reflowCheck = await page.evaluate(() => {
      const sec1 = document.querySelector('[data-reflow-page="1"]');
      const h = sec1?.querySelector("h2, h3")?.textContent || "";
      const p = sec1?.querySelector("p")?.textContent || "";
      const bq = sec1?.querySelector("blockquote")?.textContent || "";
      const textAll = sec1?.textContent || "";
      return { h, p, bq, hasFooterNum: /\n279\b/.test(textAll) };
    });
    console.log("REFLOW_SEMANTICS:", JSON.stringify(reflowCheck));
    assert(reflowCheck.h.includes("Transcendental Idealism"), reflowCheck.h);
    assert(reflowCheck.p.includes("first line flows naturally into the second line"), reflowCheck.p);
    assert(reflowCheck.bq.includes("Appearance is always successive"), reflowCheck.bq);
    assert.equal(reflowCheck.hasFooterNum, false);

    // 2. Open Aa -> verify default tab is 重排正文 -> change font, size & width -> verify real reflow
    await mouseClick(page, page.getByRole("button", { name: "阅读设置" }));
    const reflowTab = page.getByRole("button", { name: "重排正文", exact: true });
    assert.equal(await reflowTab.getAttribute("aria-pressed"), "true");

    const beforeStyle = await page.evaluate(() => {
      const p = document.querySelector(".reflow-prose p");
      const sheet = document.querySelector(".reflow-sheet");
      return {
        fontSize: getComputedStyle(p).fontSize,
        fontFamily: getComputedStyle(p).fontFamily,
        sheetW: Math.round(sheet.getBoundingClientRect().width),
        pHeight: Math.round(p.getBoundingClientRect().height),
      };
    });

    await mouseClick(page, page.getByRole("button", { name: "楷体", exact: true }));
    await mouseClick(page, page.getByRole("button", { name: "增大字号" }));
    await mouseClick(page, page.getByRole("button", { name: "增大字号" }));
    await mouseClick(page, page.getByRole("button", { name: "窄", exact: true }));
    await page.waitForTimeout(100);

    const afterNarrow = await page.evaluate(() => {
      const p = document.querySelector(".reflow-prose p");
      const sheet = document.querySelector(".reflow-sheet");
      return {
        fontSize: getComputedStyle(p).fontSize,
        fontFamily: getComputedStyle(p).fontFamily,
        sheetW: Math.round(sheet.getBoundingClientRect().width),
        pHeight: Math.round(p.getBoundingClientRect().height),
      };
    });
    console.log("REFLOW_TYPOGRAPHY:", JSON.stringify({ beforeStyle, afterNarrow }));
    assert.notEqual(afterNarrow.fontSize, beforeStyle.fontSize);
    assert(afterNarrow.sheetW < beforeStyle.sheetW, "Narrow width should reduce sheet width");
    assert(afterNarrow.pHeight > beforeStyle.pHeight, "Larger font + narrow width must increase line wraps");

    // Reset back to standard width for visual screenshot
    await mouseClick(page, page.getByRole("button", { name: "标准", exact: true }));
    await page.keyboard.press("Escape");
    await assertCleanGeometry(page, "reflow-paper-1280x800");
    await page.screenshot({ path: path.join(shotsDir, "reflow-paper.png"), scale: "css" });

    // 3. Test text selection -> popover -> 笔记 save + 追问此段
    await page.evaluate(() => {
      const p = document.querySelector('[data-reflow-page="1"] p');
      const r = document.createRange();
      const walker = document.createTreeWalker(p, NodeFilter.SHOW_TEXT);
      const node = walker.nextNode();
      r.setStart(node, 0);
      r.setEnd(node, Math.min(28, node.textContent.length));
      const sel = window.getSelection();
      sel.removeAllRanges();
      sel.addRange(r);
      p.dispatchEvent(new MouseEvent("mouseup", { bubbles: true }));
    });
    await page.locator("[data-selection-tools]").waitFor();
    await mouseClick(page, page.getByRole("button", { name: "笔记", exact: true }));
    await page.getByLabel("我的判断").fill("重排模式下划词记录笔记正常。");
    await mouseClick(page, page.getByRole("button", { name: "保存到本书" }));
    await page.getByText("已保存。点击页码可回到原文。").waitFor();
    await mouseClick(page, page.getByRole("button", { name: "回到正文" }));

    // 4. Jump via TOC to page 15 (far jump outside initial 1..9 window) & check scan fallback + 核对原页
    await mouseClick(page, page.locator("#nav-panel-toc button", { hasText: "Section 15" }));
    await page.locator('[data-reflow-page="15"]').waitFor();
    await page.getByText(/第 15 页暂无可重排文字/).waitFor();
    await mouseClick(page, page.getByRole("button", { name: "切换到原版 PDF 查看此页" }));
    await page.locator('[data-page-num="15"] canvas[data-tone]').waitFor();

    // Jump back to page 1 in reflow and verify compact dark 975x514 DPR 2.625
    await mouseClick(page, page.locator("#nav-panel-toc button", { hasText: "Transcendental" }));
    await page.locator('[data-page-num="1"] canvas[data-tone]').waitFor();
    await mouseClick(page, page.getByRole("button", { name: "重排", exact: true }));
    await page.locator('[data-reflow-page="1"]').waitFor();

    await page.setViewportSize({ width: 975, height: 514 });
    await mouseClick(page, page.getByRole("button", { name: "切换日夜主题" }));
    const darkGeo = await assertCleanGeometry(page, "reflow-dark-975x514");
    assert.equal(darkGeo.theme, "dark");
    await page.screenshot({ path: path.join(shotsDir, "reflow-compact-dark.png"), scale: "css" });

    assert.deepEqual(serverErrors, []);
    assert.deepEqual(errors, []);
    console.log("PASS reflowReader browser E2E");
  } finally {
    await browser.close();
  }
}

run().catch((err) => {
  console.error(err);
  process.exit(1);
});
