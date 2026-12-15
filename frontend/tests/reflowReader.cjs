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

async function assertMarkers(page) {
  const result = await page.locator('[data-reflow-page="1"]').evaluate(section => {
    const labels = [...section.querySelectorAll(".reflow-margin")];
    const range = document.createRange();
    range.selectNodeContents(section);
    const selection = window.getSelection();
    selection.removeAllRanges();
    selection.addRange(range);
    const selected = selection.toString();
    selection.removeAllRanges();
    const sheet = section.closest(".reflow-sheet");
    const containers = [section, sheet, sheet.parentElement, ...labels];
    const headerRight = section.querySelector("[data-reflow-page-header]").getBoundingClientRect().right;
    return {
      labels: labels.map(el => el.dataset.marginMarkers).join(" "),
      visible: labels.every(el => getComputedStyle(el, "::before").content.includes(el.dataset.marginMarkers)
        && getComputedStyle(el).userSelect === "none" && Number(getComputedStyle(el).opacity) > .5
        && el.getAttribute("aria-label") === "原书边码 " + el.dataset.marginMarkers
        && el.childNodes.length === 0 && el.getBoundingClientRect().height > 0),
      sheetWidth: sheet.clientWidth,
      sheetRight: sheet.getBoundingClientRect().right,
      headerRight,
      markers: labels.map(el => {
        const block = el.closest("[data-block-id]");
        const rect = el.getBoundingClientRect();
        const style = getComputedStyle(el);
        const text = document.createRange();
        text.selectNodeContents(block);
        text.setStartAfter(el);
        return {
          label: el.dataset.marginMarkers,
          display: style.display, position: style.position, border: style.borderTopWidth,
          left: rect.left, right: rect.right, bottom: rect.bottom,
          blockRight: block.getBoundingClientRect().right,
          textTop: text.getClientRects()[0]?.top,
        };
      }),
      overflow: containers.map(el => el.scrollWidth - el.clientWidth),
      selected,
      domText: section.textContent,
    };
  });
  assert.match(result.labels, /原 244.*Axix.*原 114\/115/);
  assert(result.visible);
  assert(result.overflow.every(delta => delta <= 0), JSON.stringify(result.overflow));
  for (const marker of result.markers) {
    const detail = JSON.stringify(marker);
    assert.equal(marker.border, "0px", detail);
    assert.equal(marker.blockRight, result.headerRight, detail);
    assert(marker.right <= result.sheetRight, detail);
    if (result.sheetWidth >= 580) {
      assert.equal(marker.position, "absolute", detail);
      assert(marker.left >= marker.blockRight, detail);
    } else {
      assert.equal(marker.display, "block", detail);
      assert.equal(marker.position, "static", detail);
      assert(marker.bottom <= marker.textTop, detail);
    }
  }
  assert.match(result.selected, /Appearance is always successive/);
  assert.doesNotMatch(result.selected + result.domText, /原 244|Axix|114\/115/);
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

    await page.goto(url);
    const firstBookBtn = page.getByText("重排测试书").first();
    await firstBookBtn.waitFor();
    await mouseClick(page, firstBookBtn);
    await page.getByRole("button", { name: "从第 1 页开始" }).first().waitFor();
    await mouseClick(page, page.getByRole("button", { name: "从第 1 页开始" }).first());
    await page.locator('[data-page-num="1"] canvas[data-tone]').waitFor();

    // 1. Switch to 重排 mode at 1440x900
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

    await assertMarkers(page);

    // 1b. Verify 本章导读 dock spacing, citation connector, and contrast on blockquote
    await mouseClick(page, page.getByRole("tab", { name: "本章导读" }));
    const p1Btn = page.locator('#nav-panel-chapter button[data-inline-page="1"]').first();
    await p1Btn.waitFor();
    const gapPx = await page.evaluate(() => {
      const aside = document.querySelector('aside[aria-label="章节导航"]');
      const sheet = document.querySelector(".reflow-sheet");
      return Math.round(sheet.getBoundingClientRect().left - aside.getBoundingClientRect().right);
    });
    console.log("REFLOW_DOCK_GAP_PX:", gapPx);
    assert(gapPx >= 4 && gapPx <= 32, `Expected tight gutter <= 32px, got ${gapPx}`);

    await mouseClick(page, p1Btn);
    await page.locator('[data-citation-connector="true"] > path').waitFor();
    await page.waitForTimeout(340);

    const linkMetrics = await page.evaluate(() => {
      const svg = document.querySelector('[data-citation-connector="true"]');
      const path = svg?.querySelector(":scope > path");
      const src = document.querySelector('#nav-panel-chapter button[data-inline-page="1"]');
      const mark = document.querySelector('[data-reflow-page="1"] blockquote mark[data-reflow-citation="true"]');
      const bq = document.querySelector('[data-reflow-page="1"] blockquote');
      const asideRect = document.querySelector('aside[aria-label="章节导航"]')?.getBoundingClientRect();
      const markRect = mark?.getBoundingClientRect();
      const pathRect = path?.getBoundingClientRect();
      return {
        direction: svg?.getAttribute("data-direction"),
        linked: src?.getAttribute("data-citation-linked"),
        d: path?.getAttribute("d") || "",
        asideRight: asideRect ? Math.round(asideRect.right) : 0,
        pathLeft: pathRect ? Math.round(pathRect.left) : 0,
        pathRight: pathRect ? Math.round(pathRect.right) : 0,
        markLeft: markRect ? Math.round(markRect.left) : 0,
        markBg: mark ? getComputedStyle(mark).backgroundColor : "",
        bqBg: bq ? getComputedStyle(bq).backgroundColor : "",
        markInk: mark ? getComputedStyle(mark).color : "",
        bqInk: bq ? getComputedStyle(bq).color : "",
      };
    });
    console.log("REFLOW_CONNECTOR:", JSON.stringify(linkMetrics));
    assert.equal(linkMetrics.direction, "left-to-right");
    assert.equal(linkMetrics.linked, "true");
    assert(linkMetrics.d.length > 10, "connector path empty");
    assert(linkMetrics.pathLeft < linkMetrics.asideRight && linkMetrics.pathRight >= linkMetrics.markLeft);
    assert(linkMetrics.markLeft > 0, "citation mark missing in blockquote");
    assert(linkMetrics.markBg.length > 0 && linkMetrics.markInk.length > 0, "citation mark styles missing");
    assert.notEqual(linkMetrics.markBg, linkMetrics.bqBg, "citation highlight must contrast against blockquote");
    assert.notEqual(linkMetrics.markInk, linkMetrics.bqInk, "citation text must sharpen over blockquote ink");

    await assertCleanGeometry(page, "reflow-1440-linked");
    await page.screenshot({ path: path.join(shotsDir, "reflow-1440-linked.png"), scale: "css" });

    // Dismiss citation strip and verify connector disappears cleanly
    await mouseClick(page, page.getByRole("button", { name: "关闭引文定位" }));
    await page.waitForTimeout(80);
    assert.equal(await page.locator('[data-citation-connector="true"]').count(), 0);
    assert.equal(await p1Btn.getAttribute("data-citation-linked"), null);

    // 1c. Verify right sidebar (术语速查) -> right-to-left connector + altPhrases highlight
    await mouseClick(page, page.getByRole("button", { name: "术语速查" }));
    const rightP1Btn = page.locator('[aria-label="离线词典"] button[data-inline-page="1"]').first();
    await rightP1Btn.waitFor();
    await mouseClick(page, rightP1Btn);
    await page.locator('[data-citation-connector="true"][data-direction="right-to-left"] > path').waitFor();
    await page.waitForTimeout(340);

    const rightLinkMetrics = await page.evaluate(() => {
      const svg = document.querySelector('[data-citation-connector="true"]');
      const path = svg?.querySelector(":scope > path");
      const src = document.querySelector('[aria-label="离线词典"] button[data-inline-page="1"]');
      const mark = document.querySelector('[data-reflow-page="1"] mark[data-reflow-citation="true"]');
      const dictAside = document.querySelector('[aria-label="离线词典"]')?.getBoundingClientRect();
      const markRect = mark?.getBoundingClientRect();
      const pathRect = path?.getBoundingClientRect();
      return {
        direction: svg?.getAttribute("data-direction"),
        linked: src?.getAttribute("data-citation-linked"),
        markText: mark?.textContent || "",
        dictLeft: dictAside ? Math.round(dictAside.left) : 0,
        pathRight: pathRect ? Math.round(pathRect.right) : 0,
        pathLeft: pathRect ? Math.round(pathRect.left) : 0,
        markRight: markRect ? Math.round(markRect.right) : 0,
      };
    });
    console.log("REFLOW_RIGHT_CONNECTOR:", JSON.stringify(rightLinkMetrics));
    assert.equal(rightLinkMetrics.direction, "right-to-left");
    assert.equal(rightLinkMetrics.linked, "true");
    assert(
      /Transcendental Idealism/i.test(rightLinkMetrics.markText),
      `Expected bilingual altPhrase match on page 1, got "${rightLinkMetrics.markText}"`
    );
    assert(
      rightLinkMetrics.pathRight > rightLinkMetrics.dictLeft &&
        rightLinkMetrics.pathLeft <= rightLinkMetrics.markRight,
      "Right-to-left path should span from dictionary sidebar to main highlight"
    );
    await assertCleanGeometry(page, "reflow-1440-right-linked");
    await page.screenshot({ path: path.join(shotsDir, "reflow-1440-right-linked.png"), scale: "css" });

    await mouseClick(page, page.getByRole("button", { name: "关闭引文定位" }));
    await page.waitForTimeout(80);
    assert.equal(await page.locator('[data-citation-connector="true"]').count(), 0);
    assert.equal(await rightP1Btn.getAttribute("data-citation-linked"), null);

    // 1d. Verify Chinese 4-char term ("认识条件" -> "认识的条件") match + missing-literal no-connector guard
    const epistemicCard = page.locator('[aria-label="离线词典"] article', { hasText: "认识条件" }).first();
    const epistemicP2 = epistemicCard.locator('button[data-inline-page="2"]').first();
    const epistemicP3 = epistemicCard.locator('button[data-inline-page="3"]').first();
    await mouseClick(page, epistemicP2);
    await page.locator('[data-citation-connector="true"][data-direction="right-to-left"] > path').waitFor();
    await page.waitForTimeout(260);
    const epistemicHit = await page.evaluate(() => ({
      text: document.querySelector('[data-reflow-page="2"] mark[data-reflow-citation="true"]')?.textContent || "",
      strip: document.querySelector('[aria-label="页内引文定位"]')?.textContent || "",
    }));
    console.log("REFLOW_VARIANT_HIT:", JSON.stringify(epistemicHit));
    assert.equal(epistemicHit.text, "认识的条件");
    assert(!epistemicHit.strip.includes("未见精确字面"), epistemicHit.strip);

    await mouseClick(page, epistemicP3);
    await page.getByText(/p\.3\s*·\s*未见精确字面，已定位到该页/).waitFor();
    await page.waitForTimeout(260);
    assert.equal(await page.locator('[data-reflow-page="3"] mark[data-reflow-citation="true"]').count(), 0);
    assert.equal(await page.locator('[data-citation-connector="true"]').count(), 0, "must not connect to 核对原页 when literal is absent");
    await mouseClick(page, page.getByRole("button", { name: "关闭引文定位" }));

    // Switch back to 1280x800 and 目录 tab for typography & selection tests
    await page.setViewportSize({ width: 1280, height: 800 });
    await mouseClick(page, page.getByRole("tab", { name: "目录" }));
    await mouseClick(page, page.locator("#nav-panel-toc button", { hasText: "Transcendental" }));
    await page.locator('[data-reflow-page="1"]').waitFor();

    // 2. Open Aa -> verify default tab is 重排正文 -> change font, size & width -> verify real reflow
    await mouseClick(page, page.getByRole("button", { name: "阅读设置" }));
    const reflowTab = page.getByRole("button", { name: "重排正文", exact: true });
    assert.equal(await reflowTab.getAttribute("aria-pressed"), "true");

    const margins = page.getByRole("group", { name: "原书边码显示" });
    const show = margins.getByRole("button", { name: "常显" });
    const firstMarker = page.locator(".reflow-margin").first();
    const marginMode = () => page.evaluate(() => document.documentElement.dataset.reflowMargins);
    assert.equal(await show.getAttribute("aria-pressed"), "true");
    assert.equal(await marginMode(), "show");
    assert(await page.locator(".reflow-sheet").evaluate(sheet => sheet.clientWidth >= 580));
    await assertMarkers(page);

    await mouseClick(page, margins.getByRole("button", { name: "悬停" }));
    assert.equal(await marginMode(), "hover");
    await page.waitForFunction(() => getComputedStyle(document.querySelector(".reflow-margin")).opacity === "0");
    // The settings panel covers the right side of the paragraph.
    await page.locator("[data-block-id]:has(> .reflow-margin)").first().hover({ position: { x: 10, y: 10 } });
    await page.waitForFunction(() => Number(getComputedStyle(document.querySelector(".reflow-margin")).opacity) > .5);

    await mouseClick(page, margins.getByRole("button", { name: "隐藏" }));
    assert.equal(await marginMode(), "hide");
    assert.equal(await firstMarker.evaluate(el => getComputedStyle(el).display), "none");
    assert(await page.locator(".reflow-sheet").evaluate(sheet => {
      const prose = getComputedStyle(sheet.querySelector(".reflow-prose"));
      const section = getComputedStyle(sheet.querySelector("[data-reflow-page]"));
      return prose.paddingLeft === prose.paddingRight && section.paddingRight === "0px";
    }), "hidden markers must release the entire margin");

    await mouseClick(page, page.getByRole("button", { name: "恢复重排默认" }));
    assert.equal(await marginMode(), "show");
    assert.equal(await show.getAttribute("aria-pressed"), "true");
    await assertMarkers(page);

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
    assert(afterNarrow.sheetW < 580);
    await assertMarkers(page);
    assert(afterNarrow.pHeight > beforeStyle.pHeight, "Larger font + narrow width must increase line wraps");

    // Reset back to standard width for visual screenshot
    await mouseClick(page, page.getByRole("button", { name: "标准", exact: true }));
    await page.keyboard.press("Escape");
    await assertCleanGeometry(page, "reflow-paper-1280x800");
    await page.screenshot({ path: path.join(shotsDir, "reflow-paper.png"), scale: "css" });

    // 2b. Verify inline footnote popover (click open, viewport bounds, Escape dismiss)
    const noteRef = page.locator('[data-reflow-page="1"] .reflow-noteref[data-note-label="1"]').first();
    await noteRef.waitFor();
    await mouseClick(page, noteRef);
    const notePop = page.locator('[data-note-popover="true"]');
    await notePop.waitFor();
    const notePopCheck = await notePop.evaluate((el) => {
      const r = el.getBoundingClientRect();
      return {
        text: el.textContent || "",
        insideViewport: r.left >= 0 && r.top >= 0 && r.right <= window.innerWidth && r.bottom <= window.innerHeight,
      };
    });
    assert.match(notePopCheck.text, /注\s*1.*本页脚注.*第 1 页底部的测试脚注/);
    assert(notePopCheck.insideViewport, `Note popover clipped: ${JSON.stringify(notePopCheck)}`);
    await page.keyboard.press("Escape");
    assert.equal(await notePop.count(), 0);

    // 2c. Verify optional inline term hints toggle in Aa -> click term popover -> jump to 术语速查 -> toggle back off
    await mouseClick(page, page.getByRole("button", { name: "阅读设置" }));
    const termGroup = page.getByRole("group", { name: "正文术语提示" });
    assert.equal(await termGroup.getByRole("button", { name: "关闭" }).getAttribute("aria-pressed"), "true");
    assert.equal(await page.locator('[data-reflow-page="1"] .reflow-term').count(), 0);
    await mouseClick(page, termGroup.getByRole("button", { name: "轻提示" }));
    await page.keyboard.press("Escape");
    const termBtn = page.locator('[data-reflow-page="1"] .reflow-term[data-term-id="term-ti"]').first();
    await termBtn.waitFor();
    await mouseClick(page, termBtn);
    const termPop = page.locator('[data-term-popover="true"]');
    await termPop.waitFor();
    const termPopText = await termPop.textContent();
    assert.match(termPopText, /先验观念论.*Transcendental Idealism/);
    await mouseClick(page, termPop.getByRole("button", { name: /在术语速查中展开/ }));
    await page.locator('[aria-label="离线词典"]').waitFor();
    await mouseClick(page, page.getByRole("button", { name: "阅读设置" }));
    await mouseClick(page, page.getByRole("group", { name: "正文术语提示" }).getByRole("button", { name: "关闭" }));
    await page.keyboard.press("Escape");
    assert.equal(await page.locator('[data-reflow-page="1"] .reflow-term').count(), 0);

    // 3. Test Plan C inline note popover, interactive highlights, highlight toast, and sidebar note edit
    await mouseClick(page, page.getByRole("button", { name: "语境问答", exact: true }));
    await page.getByText("全书语境伴读").waitFor();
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
    assert.equal(await page.locator("dialog[open]").count(), 0, "Inline note must not open blocking dialog[open]");
    const inlinePop = page.locator('[data-inline-note-popover="true"]');
    await inlinePop.waitFor();
    const popBoxCheck = await inlinePop.evaluate((el) => {
      const r = el.getBoundingClientRect();
      const hdr = document.querySelector("header")?.getBoundingClientRect();
      return {
        top: Math.round(r.top),
        bottom: Math.round(r.bottom),
        headerBottom: hdr ? Math.round(hdr.bottom) : 0,
        insideViewport: r.left >= 0 && r.right <= window.innerWidth && r.bottom <= window.innerHeight && r.top >= (hdr ? hdr.bottom : 0),
      };
    });
    assert(popBoxCheck.insideViewport, `Inline note popover clipped/obstructed: ${JSON.stringify(popBoxCheck)}`);
    assert(await page.getByText("全书语境伴读").isVisible(), "Right sidebar QA tab must stay intact");

    await inlinePop.getByLabel("我的判断").fill("重排模式下原地批注正常。");
    await mouseClick(page, inlinePop.getByRole("button", { name: "疑问", exact: true }));
    await inlinePop.getByLabel("我的判断").press("Control+Enter");
    await inlinePop.waitFor({ state: "detached" });

    // Click rendered highlight mark -> inspect -> edit -> switch color -> verify sidebar edit
    const hlMark = page.locator('[data-reflow-page="1"] mark[data-reflow-highlight="true"][data-has-note="true"]').first();
    await hlMark.waitFor();
    await mouseClick(page, hlMark);
    await inlinePop.waitFor();
    assert.match(await inlinePop.textContent(), /疑问.*重排模式下原地批注正常/);
    await page.screenshot({ path: path.join(shotsDir, "inline-note-inspect.png"), scale: "css" });

    await mouseClick(page, inlinePop.getByRole("button", { name: "编辑", exact: true }));
    await inlinePop.getByLabel("修订笔记").fill("已修订的原地批注。");
    await mouseClick(page, inlinePop.getByRole("button", { name: "朱砂高亮" }));
    await mouseClick(page, inlinePop.getByRole("button", { name: "保存修改" }));
    await inlinePop.getByRole("button", { name: "编辑", exact: true }).waitFor();
    await inlinePop.getByText("已修订的原地批注。").waitFor();
    assert.equal(await hlMark.getAttribute("data-highlight-color"), "vermilion");
    await page.keyboard.press("Escape");
    await inlinePop.waitFor({ state: "detached" });

    // Save highlight on blockquote -> toast -> quick append -> delete inside inspect popover
    await page.evaluate(() => {
      const bq = document.querySelector('[data-reflow-page="1"] blockquote');
      const r = document.createRange();
      const walker = document.createTreeWalker(bq, NodeFilter.SHOW_TEXT);
      const node = walker.nextNode();
      r.setStart(node, 0);
      r.setEnd(node, Math.min(20, node.textContent.length));
      const sel = window.getSelection();
      sel.removeAllRanges();
      sel.addRange(r);
      bq.dispatchEvent(new MouseEvent("mouseup", { bubbles: true }));
    });
    await page.locator("[data-selection-tools]").waitFor();
    await mouseClick(page, page.getByRole("button", { name: "高亮保存" }));
    const toast = page.locator('[data-highlight-toast="true"]');
    await toast.waitFor();
    await mouseClick(page, toast.getByRole("button", { name: "补写笔记" }));
    await inlinePop.waitFor();
    await inlinePop.getByLabel("补写高亮笔记").fill("快捷补写的笔记");
    await mouseClick(page, inlinePop.getByRole("button", { name: "保存笔记" }));
    await inlinePop.getByLabel("补写高亮笔记").waitFor({ state: "detached" });
    await inlinePop.getByText("快捷补写的笔记").waitFor();
    await mouseClick(page, inlinePop.getByRole("button", { name: "删除高亮与笔记" }));
    await mouseClick(page, inlinePop.getByRole("button", { name: "确认删除" }));
    await inlinePop.waitFor({ state: "detached" });

    // Right sidebar "笔记与 OCR" supports inline editing of saved passage note
    await mouseClick(page, page.getByRole("button", { name: "笔记与 OCR", exact: true }));
    const sidePanel = page.getByRole("region", { name: "本页识别与笔记" });
    await sidePanel.getByText("已修订的原地批注。").waitFor();
    await mouseClick(page, sidePanel.getByRole("button", { name: "编辑", exact: true }).first());
    await sidePanel.getByLabel("修订本页笔记").fill("侧栏就地修订的批注。");
    await mouseClick(page, sidePanel.getByRole("button", { name: "保存修改" }));
    await sidePanel.getByLabel("修订本页笔记").waitFor({ state: "detached" });
    await sidePanel.getByText("侧栏就地修订的批注。").waitFor();
    await mouseClick(page, page.getByRole("button", { name: "语境问答", exact: true }));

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
    await assertMarkers(page);
    await page.screenshot({ path: path.join(shotsDir, "reflow-compact-dark.png"), scale: "css" });

    // 5. Return to shelf and verify JPXDecode (JPEG 2000) PDF renders non-blank raster via openjpeg.wasm
    await page.setViewportSize({ width: 1280, height: 800 });
    await mouseClick(page, page.getByRole("button", { name: "书架" }));
    const jpxBookBtn = page.getByText("JPX扫描测试书").first();
    await jpxBookBtn.waitFor();
    await mouseClick(page, jpxBookBtn);
    await page.locator('[data-page-num="1"] canvas[data-tone]').waitFor();
    await page.waitForTimeout(200);
    const jpxStats = await page.locator('[data-page-num="1"] canvas[data-tone]').evaluate((canvas) => {
      const ctx = canvas.getContext("2d");
      const { width, height } = canvas;
      const data = ctx.getImageData(0, 0, width, height).data;
      let nonPaper = 0;
      const bgR = data[0], bgG = data[1], bgB = data[2];
      for (let i = 0; i < data.length; i += 16) {
        if (Math.abs(data[i] - bgR) > 30 || Math.abs(data[i + 1] - bgG) > 30 || Math.abs(data[i + 2] - bgB) > 30) {
          nonPaper++;
        }
      }
      return { width, height, nonPaper };
    });
    console.log("JPX_RENDER_STATS:", JSON.stringify(jpxStats));
    assert(jpxStats.width > 100 && jpxStats.height > 100 && jpxStats.nonPaper > 500, `JPXDecode scan rendered blank: ${JSON.stringify(jpxStats)}`);

    // 6. Return to shelf and verify EPUB import + auto-reflow + EPUB endnote popover & jump
    await mouseClick(page, page.getByRole("button", { name: "书架" }));
    const epubRow = page.locator('[id^="library-book-"]', { hasText: "先验观念论短论" }).first();
    await epubRow.waitFor();
    assert.match(await epubRow.textContent(), /EPUB\s*·\s*2\s*页/);
    await mouseClick(page, epubRow.getByRole("button", { name: "开始阅读" }));
    await page.locator('[data-reflow-page="1"]').waitFor();
    assert.equal(await page.getByRole("button", { name: "原版", exact: true }).count(), 0);
    assert.equal(await page.getByRole("button", { name: "核对原页" }).count(), 0);
    const epubHeader = await page.locator('[data-reflow-page="1"] [data-reflow-page-header="true"]').textContent();
    assert.match(epubHeader, /EPUB\s*·\s*p\.1/);

    const epubNoteRef2 = page.locator('[data-reflow-page="1"] .reflow-noteref[data-note-label="2"]').first();
    await epubNoteRef2.waitFor();
    await mouseClick(page, epubNoteRef2);
    const epubNotePop = page.locator('[data-note-popover="true"]');
    await epubNotePop.waitFor();
    assert.match(await epubNotePop.textContent(), /EPUB 注释.*独立尾注页中的第二条注释/);
    await mouseClick(page, epubNotePop.getByRole("button", { name: /跳至注释页 p\.2/ }));
    await page.locator('[data-reflow-page="2"]').waitFor();

    // Verify return-origin bar and endnote back-link in EPUB endnotes page
    const returnBar = page.locator('[data-return-origin-bar="true"]');
    await returnBar.waitFor();
    assert.match(await returnBar.textContent(), /返回正文 p\.1.*注 2/);
    const backBtn = page.locator('[data-reflow-page="2"] .reflow-noteback[data-note-backref="2"]').first();
    await backBtn.waitFor();
    await assertCleanGeometry(page, "epub-reflow-1280x800");
    await page.screenshot({ path: path.join(shotsDir, "epub-reflow.png"), scale: "css" });

    // Return via return-origin bar
    await mouseClick(page, returnBar.getByRole("button", { name: /返回正文 p\.1/ }));
    await returnBar.waitFor({ state: "detached" });
    await page.locator('[data-reflow-page="1"] mark[data-reflow-citation="true"]').waitFor();

    // Jump to p.2 via TOC and click back-link prefix directly back to body p.1
    await mouseClick(page, page.locator("#nav-panel-toc button", { hasText: "第一章注释" }));
    await backBtn.waitFor();
    await mouseClick(page, backBtn);
    await page.locator('[data-reflow-page="1"] mark[data-reflow-citation="true"]').waitFor();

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
