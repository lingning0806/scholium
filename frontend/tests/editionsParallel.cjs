const path = require("node:path");
const assert = require("node:assert/strict");
const { chromium } = require("playwright");

const [, , url, enPdfPath, shotsDir] = process.argv;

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
    const hBox = header ? header.getBoundingClientRect() : null;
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
      headerHeight: hBox ? Math.round(hBox.height) : 0,
      headerOverflow: header ? header.scrollWidth - header.clientWidth : 0,
      clippedControls,
      theme: document.documentElement.getAttribute("data-theme"),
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
    page.setDefaultTimeout(15000);
    const errors = [];
    const serverErrors = [];
    page.on("pageerror", (e) => errors.push(e.message));
    page.on("response", (res) => {
      if (res.status() >= 500) serverErrors.push(`${res.status()} ${res.url()}`);
    });

    await page.goto(url, { waitUntil: "domcontentloaded" });
    await page.getByText("康德先验演绎多语测试本").first().waitFor();
    await mouseClick(page, page.getByRole("button", { name: /^(开始|继续)阅读$/ }).first());
    await page.getByLabel("跳转页码").waitFor();

    // Switch into Reflow mode
    await mouseClick(page, page.getByRole("button", { name: "重排", exact: true }));
    await page.locator('[data-reflow-page="1"]').waitFor();
    await page.getByText("康德在 B132 明确主张").first().waitFor();

    // Verify clean monolingual default before attaching any parallel editions
    assert.equal(await page.locator("[data-parallel-card]").count(), 0);
    assert.equal(await page.locator("[data-parallel-pill]").count(), 0);
    await assertCleanGeometry(page, "initial_monolingual");

    // 1. Open multi-edition modal and attach EN PDF + auto-align
    await mouseClick(page, page.getByLabel("多语言版本管理"));
    const dialog = page.getByRole("dialog", { name: "多语言版本管理" });
    await dialog.waitFor();
    await dialog.getByLabel("本地版本路径").fill(enPdfPath);
    await dialog.getByLabel("版本名称").fill("OUP 2015 英文原版");
    await dialog.getByLabel("版本短标签").fill("EN");
    await dialog.getByLabel("版本语言").selectOption("en");
    await mouseClick(page, dialog.getByRole("button", { name: "挂载对照版本" }));

    await dialog.getByText(/已完成对齐/).waitFor({ timeout: 20000 });
    assert(await dialog.locator('[data-edition-row]').count() >= 2);
    await mouseClick(page, dialog.getByLabel("关闭版本管理"));

    // 2. Hover paragraph with B132 & click EN pill -> default expands bilingual card below paragraph
    const pills = page.locator("[data-parallel-pill]");
    await pills.first().waitFor();
    const targetSegId = await page
      .locator('[data-segment-id]')
      .filter({ hasText: "康德在 B132 明确主张" })
      .first()
      .getAttribute("data-segment-id");
    assert(targetSegId, "expected segment_id on B132 paragraph");

    const wrap = page.locator(`[data-segment-id="${targetSegId}"]`).first();
    await wrap.hover();
    await mouseClick(page, wrap.locator(`[data-parallel-pill="${targetSegId}"]`));

    const card = page.locator(`[data-parallel-card][data-segment-id="${targetSegId}"]`).first();
    await card.waitFor();
    assert.equal(await card.getAttribute("data-parallel-mode"), "expanded");
    assert.match(await card.innerText(), /EN\s*·\s*p\.244/);
    assert.match(await card.innerText(), /Kant asserts in B132/);
    await assertCleanGeometry(page, "expanded_paper");
    await page.screenshot({ path: path.join(shotsDir, "01_expanded_paper.png"), scale: "css" });

    // 3. Click "仅看 EN" -> in-place flip with scroll compensation
    const beforeTop = await wrap.evaluate((el) => el.getBoundingClientRect().top);
    await mouseClick(page, card.getByRole("button", { name: /仅看\s*EN/ }));
    const flippedCard = page
      .locator(`[data-parallel-card][data-parallel-mode="flipped"][data-segment-id="${targetSegId}"]`)
      .first();
    await flippedCard.waitFor();
    const afterTop = await flippedCard.evaluate((el) => el.getBoundingClientRect().top);
    assert(Math.abs(afterTop - beforeTop) <= 18, `scroll jumped after flip: ${beforeTop} -> ${afterTop}`);
    assert.match(await flippedCard.innerText(), /Kant asserts in B132/);

    // Check cross-page continuation flip never duplicates full text on fragment #2
    const contSegId = await page
      .locator('[data-segment-id]')
      .filter({ hasText: "先验统觉的综合统一性在认识论上不依赖于经验性心理联想" })
      .first()
      .getAttribute("data-segment-id");
    assert(contSegId, "expected cross-page segment_id");
    const contWraps = page.locator(`[data-segment-id="${contSegId}"]`);
    const contCount = await contWraps.count();
    await contWraps.first().hover();
    await mouseClick(page, contWraps.first().locator(`[data-parallel-pill="${contSegId}"]`));
    const contCard = page.locator(`[data-parallel-card][data-segment-id="${contSegId}"]`).first();
    await contCard.waitFor();
    await mouseClick(page, contCard.getByRole("button", { name: /仅看\s*EN/ }));
    await page.locator(`[data-parallel-card][data-parallel-mode="flipped"][data-segment-id="${contSegId}"]`).waitFor();
    assert(contCount >= 2, `expected cross-page split fragments >= 2, got ${contCount}`);
    assert.equal(
      await page
        .locator(`[data-parallel-card][data-parallel-mode="flipped-continuation"][data-segment-id="${contSegId}"]`)
        .count(),
      contCount - 1,
      "cross-page flipped continuation fragments should render compact notice once per continuation"
    );
    await page.screenshot({ path: path.join(shotsDir, "02_flipped_paper.png"), scale: "css" });

    // Restore flipped B132 back to expanded, and collapse continuation flip so all clean
    await mouseClick(page, flippedCard.getByRole("button", { name: "双语对照" }));
    await card.waitFor();
    const contCollapsed = page.locator(`[data-parallel-card][data-segment-id="${contSegId}"]`).first();
    await mouseClick(page, contCollapsed.getByRole("button", { name: "恢复原文" }));

    // 4. Manual re-anchor flow: click 重锚 -> clear selection -> search "epistemic" -> lock segment -> verify "人工锚定"
    await mouseClick(page, card.getByRole("button", { name: "重锚" }));
    const reanchor = card.locator("[data-reanchor-popover]");
    await reanchor.waitFor();
    const clearBtn = reanchor.getByRole("button", { name: "清空选择" });
    if (await clearBtn.isVisible()) {
      await mouseClick(page, clearBtn);
    }
    await reanchor.getByLabel("搜索目标版本段落").fill("epistemic");
    await mouseClick(page, reanchor.getByRole("button", { name: "检索" }));
    const cand = reanchor.locator("[data-reanchor-candidate]").filter({ hasText: "epistemic conditions" }).first();
    await cand.waitFor();
    await cand.locator('input[type="checkbox"]').check();
    await page.waitForFunction(
      (rEl) => {
        const bar = rEl.querySelector("[data-reanchor-selected-bar]");
        return bar && bar.querySelectorAll("[data-reanchor-remove]").length === 1;
      },
      await reanchor.elementHandle()
    );
    await mouseClick(page, reanchor.getByRole("button", { name: "锁定为对应段" }));
    await reanchor.waitFor({ state: "detached" });
    await page.waitForFunction(
      (sid) => {
        const c = document.querySelector(`[data-parallel-card][data-segment-id="${sid}"]`);
        return (
          c &&
          c.innerText.includes("人工锚定") &&
          c.innerText.includes("epistemic conditions") &&
          !c.innerText.includes("Kant asserts in B132")
        );
      },
      targetSegId
    );
    await page.screenshot({ path: path.join(shotsDir, "03_reanchored_paper.png"), scale: "css" });

    // 5. Toggle dark theme & whole-page interleaved mode
    await mouseClick(page, page.getByLabel("切换日夜主题"));
    await page.waitForFunction(() => document.documentElement.getAttribute("data-theme") === "dark");
    await mouseClick(page, page.getByLabel("整页双语对照"));
    await page.waitForFunction(() => document.querySelectorAll('[data-parallel-card][data-parallel-mode="expanded"]').length >= 2);
    const darkGeom = await assertCleanGeometry(page, "interleaved_dark");
    assert.equal(darkGeom.theme, "dark", "expected data-theme=dark");
    await page.screenshot({ path: path.join(shotsDir, "04_interleaved_dark.png"), scale: "css" });
    await mouseClick(page, page.getByLabel("整页双语对照"));
    await page.waitForFunction(() => document.querySelectorAll('[data-parallel-card]').length === 0);
    await mouseClick(page, page.getByLabel("切换日夜主题"));

    // 6. Switch active primary reading edition to EN (bidirectional EN -> ZH)
    await mouseClick(page, page.getByLabel("多语言版本管理"));
    await dialog.waitFor();
    const enRow = dialog.locator("[data-edition-row]").filter({ hasText: "OUP 2015 英文原版" });
    await mouseClick(page, enRow.getByRole("button", { name: "切为主读" }));
    await dialog.waitFor({ state: "detached" });
    await page.waitForFunction(() => document.body.innerText.includes("Kant asserts in B132") || document.body.innerText.includes("Editorial Preface"));

    // Jump to p.2 on EN primary and hover/expand ZH comparison on the newly re-anchored paragraph
    const pgInput = page.getByLabel("跳转页码");
    await pgInput.fill("2");
    await pgInput.press("Enter");
    await page.getByText("epistemic conditions").first().waitFor();
    const enWrap = page
      .locator('[data-segment-id]')
      .filter({ hasText: "epistemic conditions" })
      .first();
    const enSegId = await enWrap.getAttribute("data-segment-id");
    assert(enSegId);
    await enWrap.hover();
    await mouseClick(page, enWrap.locator(`[data-parallel-pill="${enSegId}"]`));
    const zhBackCard = page.locator(`[data-parallel-card][data-segment-id="${enSegId}"]`).first();
    await zhBackCard.waitFor();
    assert.match(await zhBackCard.innerText(), /中|ZH/);
    assert.match(await zhBackCard.innerText(), /康德在 B132/);
    await assertCleanGeometry(page, "switched_en_primary");
    await page.screenshot({ path: path.join(shotsDir, "05_switched_en_primary.png"), scale: "css" });

    // Test EN edition PageNote isolation -> must not pollute ZH primary page 2
    await mouseClick(page, page.getByRole("button", { name: "笔记与 OCR" }));
    const notesPane = page.getByRole("region", { name: "本页识别与笔记" });
    await notesPane.waitFor();
    await notesPane.getByPlaceholder(/记下|写下|笔记/).fill("EN edition isolated note p2");
    await mouseClick(page, notesPane.getByRole("button", { name: "保存页批注" }));
    await notesPane.getByText("EN edition isolated note p2").waitFor();

    // Switch back to ZH primary for viewport checks, verifying EN note is absent on ZH page 2
    await mouseClick(page, page.getByLabel("多语言版本管理"));
    await dialog.waitFor();
    const zhRow = dialog.locator("[data-edition-row]").first();
    await mouseClick(page, zhRow.getByRole("button", { name: "切为主读" }));
    await dialog.waitFor({ state: "detached" });
    await page.getByText("康德在 B132 明确主张").first().waitFor();
    assert.equal(await notesPane.getByText("EN edition isolated note p2").count(), 0);

    // 7. Compact zoomed viewport (1100x680) + mobile narrow viewport (390x844)
    await page.setViewportSize({ width: 1100, height: 680 });
    await page.waitForTimeout(150);
    await assertCleanGeometry(page, "compact_1100x680");
    await page.screenshot({ path: path.join(shotsDir, "06_compact_1100.png"), scale: "css" });

    await page.setViewportSize({ width: 390, height: 844 });
    await page.waitForTimeout(150);
    await assertCleanGeometry(page, "mobile_390x844");
    await page.screenshot({ path: path.join(shotsDir, "07_mobile_390.png"), scale: "css" });

    // 8. Switch back to desktop, make EN active, then delete active EN edition -> safely restores ZH primary & valid page
    await page.setViewportSize({ width: 1440, height: 900 });
    await mouseClick(page, page.getByLabel("多语言版本管理"));
    await dialog.waitFor();
    await mouseClick(page, dialog.locator("[data-edition-row]").filter({ hasText: "OUP 2015 英文原版" }).getByRole("button", { name: "切为主读" }));
    await dialog.waitFor({ state: "detached" });
    await page.getByText("Kant asserts in B132").first().waitFor();

    await mouseClick(page, page.getByLabel("多语言版本管理"));
    await dialog.waitFor();
    await mouseClick(page, dialog.getByLabel("移除版本 EN"));
    await mouseClick(page, dialog.getByRole("button", { name: "确认移除" }));
    await dialog.getByText("已移除该挂载版本").waitFor();
    await mouseClick(page, dialog.getByLabel("关闭版本管理"));
    await page.getByText("康德在 B132 明确主张").first().waitFor();

    assert.deepEqual(errors, [], `Uncaught pageerrors: ${errors.join(" | ")}`);
    assert.deepEqual(serverErrors, [], `HTTP 5xx responses: ${serverErrors.join(" | ")}`);
    console.log("editionsParallel.cjs: ALL ASSERTIONS PASSED");
  } finally {
    await browser.close();
  }
}

run().catch((err) => {
  console.error(err);
  process.exit(1);
});
