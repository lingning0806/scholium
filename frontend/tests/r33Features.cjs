const path = require("node:path");
const assert = require("node:assert/strict");
const { chromium } = require("playwright");

const [, , url, pdfA, pdfB, shotsDir] = process.argv;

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

async function importViaPath(page, pdfPath) {
  const pathToggle = page.getByRole("button", { name: "用路径打开（不复制）" });
  if (await pathToggle.isVisible()) {
    await mouseClick(page, pathToggle);
  }
  await page.getByLabel("本地 PDF 路径").fill(pdfPath);
  await mouseClick(page, page.getByRole("button", { name: "导入并开书" }));
  await page.getByRole("button", { name: "书架", exact: true }).waitFor();
}

async function run() {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const context = await browser.newContext({
      acceptDownloads: true,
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
    page.on("dialog", (dialog) => dialog.accept());

    await page.goto(url);
    await page.getByText("打开第一本书").waitFor();

    // 1. Import two PDFs and return to shelf
    await importViaPath(page, pdfA);
    await mouseClick(page, page.getByRole("button", { name: "书架", exact: true }));
    await mouseClick(page, page.getByRole("button", { name: "导入 PDF" }));
    await importViaPath(page, pdfB);
    await mouseClick(page, page.getByRole("button", { name: "书架", exact: true }));
    await page.getByText("2 本").waitFor();

    // 2. Open 书库管理 -> multi-select -> batch export ZIP -> batch delete -> restore ZIP -> duplicate conflict
    await mouseClick(page, page.getByRole("button", { name: /书库管理/ }));
    await page.getByText("批量管理与备份恢复").waitFor();
    await page.getByText("书库健康巡检").waitFor();

    // Disabled when 0 selected
    assert(await page.getByRole("button", { name: "批量导出备份" }).isDisabled());
    assert(await page.getByRole("button", { name: "批量移除书包" }).isDisabled());

    await mouseClick(page, page.getByRole("button", { name: /全选/ }));
    await page.getByText(/已选 2 本/).waitFor();
    await assertCleanGeometry(page, "library-manage-paper-1280x800");
    await page.screenshot({ path: path.join(shotsDir, "library-manage-paper.png"), scale: "css" });

    const [download] = await Promise.all([
      page.waitForEvent("download"),
      mouseClick(page, page.getByRole("button", { name: "批量导出备份" })),
    ]);
    const backupZip = path.join(shotsDir, "batch-backup.zip");
    await download.saveAs(backupZip);

    await mouseClick(page, page.getByRole("button", { name: "批量移除书包" }));
    await page.getByText("打开第一本书").waitFor();

    // Restore from batch backup ZIP via file chooser
    const [chooser] = await Promise.all([
      page.waitForEvent("filechooser"),
      mouseClick(page, page.getByRole("button", { name: "恢复书包备份" })),
    ]);
    await chooser.setFiles(backupZip);
    await page.getByText(/已恢复 2 本/).waitFor();
    await page.getByText("2 本", { exact: true }).waitFor();

    // Compact 975x514 DPR 2.625 Dark theme geometry check inside 书库管理
    const compactPage = await context.newPage({
      viewport: { width: 975, height: 514 },
      deviceScaleFactor: 2.625,
    });
    compactPage.setDefaultTimeout(15000);
    compactPage.on("pageerror", (e) => errors.push(e.message));
    compactPage.on("dialog", (dialog) => dialog.accept());
    await compactPage.goto(url);
    await compactPage.getByText("2 本", { exact: true }).waitFor();
    await mouseClick(compactPage, compactPage.getByRole("button", { name: "夜间书房" }));
    await mouseClick(compactPage, compactPage.getByRole("button", { name: /书库管理/ }));
    await compactPage.getByText("批量管理与备份恢复").waitFor();
    const darkStats = await assertCleanGeometry(compactPage, "library-manage-dark-975x514");
    assert.equal(darkStats.theme, "dark");
    await compactPage.screenshot({ path: path.join(shotsDir, "library-manage-compact-dark.png"), scale: "css" });
    await compactPage.close();

    // Re-upload identical backup ZIP -> expect conflict notice, never overwrite
    const [dupChooser] = await Promise.all([
      page.waitForEvent("filechooser"),
      mouseClick(page, page.getByRole("button", { name: "恢复书包备份" })),
    ]);
    await dupChooser.setFiles(backupZip);
    await page.getByText(/已存在同名或同指纹书包/).waitFor();
    await page.getByText("2 本", { exact: true }).waitFor();

    // 3. Open 14-chapter book -> chapter selection -> pause -> resume -> partial prelude badge
    await mouseClick(page, page.getByRole("button", { name: "导读第一本", exact: true }));
    await page.getByText(/导读范围：/).waitFor();
    await mouseClick(page, page.getByText(/导读范围：/));
    await mouseClick(page, page.getByRole("button", { name: "按章节选择" }));
    await mouseClick(page, page.getByRole("button", { name: "清空" }));
    for (let i = 1; i <= 13; i++) {
      await page.getByLabel(new RegExp(`AlphaCritique 章 ${i}\\b`)).check();
    }
    await page.getByText("导读范围：按章节选择 · 13 章").waitFor();
    await mouseClick(page, page.getByRole("button", { name: "生成所选章节导读" }));

    const pauseBtn = page.getByRole("button", { name: "暂停", exact: true });
    await pauseBtn.waitFor();
    await mouseClick(page, pauseBtn);

    await page.getByRole("button", { name: "继续导读", exact: true }).waitFor();
    await page.getByText(/已暂停 · 已完成/).waitFor();
    await assertCleanGeometry(page, "prelude-paused-paper-1280x800");
    await page.screenshot({ path: path.join(shotsDir, "prelude-paused.png"), scale: "css" });

    // Resume to completion
    await mouseClick(page, page.getByRole("button", { name: "继续导读", exact: true }));
    await page.getByText("局部导读 · 已覆盖 13/14 章").waitFor();

    // Compact dark viewport check on partial prelude
    await page.setViewportSize({ width: 975, height: 514 });
    await mouseClick(page, page.getByRole("button", { name: "导读设置" }));
    await page.getByText(/已生成/).first().waitFor();
    await assertCleanGeometry(page, "prelude-partial-compact-975x514");
    await page.screenshot({ path: path.join(shotsDir, "prelude-partial-compact.png"), scale: "css" });

    assert.deepEqual(serverErrors, []);
    assert.deepEqual(errors, []);
    console.log("PASS r33Features browser E2E");
  } finally {
    await browser.close();
  }
}

run().catch((err) => {
  console.error(err);
  process.exit(1);
});
