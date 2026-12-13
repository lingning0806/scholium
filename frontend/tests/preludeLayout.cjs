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
      innerWidth: window.innerWidth,
      innerHeight: window.innerHeight,
      headerTop: hBox ? hBox.top : 0,
      theme: document.documentElement.getAttribute("data-theme"),
    };
  });
  assert(res.docOverflow <= 0, `${label}: horizontal overflow ${res.docOverflow}`);
  assert(res.headerTop >= -1, `${label}: header clipped at top ${res.headerTop}`);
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
    if (await pathToggle.isVisible()) {
      await mouseClick(page, pathToggle);
    }
    await page.getByLabel("本地 PDF 路径").fill(pdfPath);
    await mouseClick(page, page.getByRole("button", { name: "导入并开书" }));
    await page.getByRole("button", { name: "书架", exact: true }).waitFor();

    // Switch profile to 专著完整版 and generate 12-chapter monograph prelude
    await mouseClick(page, page.getByRole("button", { name: "分档：自动" }));
    await mouseClick(page, page.getByRole("option", { name: "分档：专著完整版" }));
    await mouseClick(page, page.getByRole("button", { name: "生成导读" }));
    await page.getByRole("button", { name: "章节导读 (12)" }).waitFor({ timeout: 25000 });

    // 1. Verify reading_map_md dense paragraph split + single newline preservation + right aside constrained height
    const metrics = await page.evaluate(() => {
      const article = document.querySelector("article");
      const aside = document.querySelector("aside");
      const paras = article ? Array.from(article.querySelectorAll("p")) : [];
      const aBox = article ? article.getBoundingClientRect() : null;
      const sBox = aside ? aside.getBoundingClientRect() : null;
      const expandBtns = aside ? Array.from(aside.querySelectorAll("button")).filter((b) => b.textContent?.trim() === "展开详情").length : 0;
      const asidePanel = aside?.firstElementChild;
      const scroller = asidePanel?.querySelector(".overflow-y-auto");
      return {
        paraCount: paras.length,
        maxParaChars: Math.max(0, ...paras.map((p) => (p.textContent || "").length)),
        articleHeight: aBox ? Math.round(aBox.height) : 0,
        asideHeight: sBox ? Math.round(sBox.height) : 0,
        viewportHeight: window.innerHeight,
        expandBtns,
        scrollerScrollHeight: scroller ? scroller.scrollHeight : 0,
        scrollerClientHeight: scroller ? scroller.clientHeight : 0,
      };
    });
    console.log("PRELUDE_LAYOUT_METRICS:", JSON.stringify(metrics));
    assert(metrics.paraCount >= 4, `Expected dense prose split + single newlines (>=4 paras), got ${metrics.paraCount}`);
    assert(metrics.asideHeight <= metrics.viewportHeight, `Aside height ${metrics.asideHeight} exceeded viewport ${metrics.viewportHeight}`);
    assert(metrics.expandBtns === 12, `Expected 12 compact chapter previews, got ${metrics.expandBtns}`);
    assert(metrics.scrollerScrollHeight > metrics.scrollerClientHeight, "Expected independent scroll inside compact chapter sidebar");

    await assertCleanGeometry(page, "prelude-layout-paper-1280x800");
    await page.screenshot({ path: path.join(shotsDir, "prelude-layout-paper.png"), scale: "css" });

    // 2. Click expand on first chapter card and verify full markdown + argument steps appear
    await mouseClick(page, page.locator("aside button", { hasText: "展开详情" }).first());
    await page.locator("aside summary", { hasText: "展开论证与回读问题" }).first().waitFor();
    await mouseClick(page, page.locator("aside button", { hasText: "收起" }).first());

    // 3. Switch to full-width 章节导读 (12) via "全宽浏览", test left TOC nav jump
    await mouseClick(page, page.getByRole("button", { name: "全宽浏览" }));
    await page.getByText("章节目录 (12)").waitFor();
    await mouseClick(page, page.locator("aside nav button").nth(6));
    await page.waitForTimeout(350);
    await assertCleanGeometry(page, "prelude-chapters-paper-1280x800");
    await page.screenshot({ path: path.join(shotsDir, "prelude-chapters-paper.png"), scale: "css" });

    // 4. Switch back to 通读脉络 and verify inline page citation jump works
    await mouseClick(page, page.getByRole("button", { name: "通读脉络", exact: true }));
    await mouseClick(page, page.locator('article [data-inline-page="2"]').first());
    await page.locator('[data-page-num="2"] canvas[data-tone]').waitFor();

    // Return to prelude for compact dark viewport check
    await mouseClick(page, page.getByRole("button", { name: "导读台", exact: true }));
    await page.getByRole("button", { name: "章节导读 (12)" }).waitFor();

    const compact = await browser.newContext({
      viewport: { width: 975, height: 514 },
      deviceScaleFactor: 2.625,
    });
    const cPage = await compact.newPage();
    cPage.setDefaultTimeout(15000);
    cPage.on("pageerror", (e) => errors.push(e.message));
    await cPage.goto(url);
    await mouseClick(cPage, cPage.getByRole("button", { name: /排版测试专著/ }).first());
    await cPage.getByRole("button", { name: "章节导读 (12)" }).waitFor();
    await mouseClick(cPage, cPage.getByTitle("切换主题"));
    const darkStats = await assertCleanGeometry(cPage, "prelude-layout-dark-975x514");
    assert.equal(darkStats.theme, "dark");
    await cPage.screenshot({ path: path.join(shotsDir, "prelude-layout-compact-dark.png"), scale: "css" });
    await mouseClick(cPage, cPage.getByRole("button", { name: "章节导读 (12)" }));
    await cPage.getByText("章节目录 (12)").waitFor();
    await assertCleanGeometry(cPage, "prelude-chapters-dark-975x514");
    await cPage.screenshot({ path: path.join(shotsDir, "prelude-chapters-compact-dark.png"), scale: "css" });
    await compact.close();

    assert.deepEqual(serverErrors, []);
    assert.deepEqual(errors, []);
    console.log("PASS preludeLayout browser E2E");
  } finally {
    await browser.close();
  }
}

run().catch((err) => {
  console.error(err);
  process.exit(1);
});
