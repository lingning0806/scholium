const path = require("node:path");
const assert = require("node:assert/strict");
const { chromium } = require("playwright");
const [, , url, pdf] = process.argv;

async function mouseClick(page, locator) {
  await locator.scrollIntoViewIfNeeded();
  const box = await locator.boundingBox();
  assert(box && box.width > 0 && box.height > 0, "button box missing");
  assert(await locator.evaluate(el=>{
    const r=el.getBoundingClientRect();
    return r.top>=0 && r.bottom<=innerHeight && r.left>=0 && r.right<=innerWidth &&
      el.contains(document.elementFromPoint(r.left+r.width/2,r.top+r.height/2));
  }),"control obstructed: "+await locator.innerText());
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

    // Distinguish detection failure, missing executable and no plugin. Never post a crop.
    const route="**/system/ocr/refiners";
    const submits=[];
    page.on("request",r=>{if (r.url().endsWith("/refine")) submits.push(r.url());});
    const shot=async name=>{
      if(process.env.REFINE_SHOTS) await page.screenshot({path:path.join(process.env.REFINE_SHOTS,name+".png"),scale:"css"});
    };
    assert(await button("裁片精读").evaluate(el=>el.getBoundingClientRect().bottom<innerHeight));
    await page.route(route,r=>r.fulfill({status:503,json:{detail:"offline"}}),{times:1});
    await mouseClick(page,button("裁片精读"));
    await panel.getByRole("alert").filter({hasText:/无法检测精读插件/}).waitFor();
    await page.route(route,r=>r.fulfill({json:{refiners:[{id:"broken",label:"测试插件",available:false,detail:"找不到程序"}]}}),{times:1});
    await mouseClick(page,button("重新检测精读插件"));
    await panel.getByText(/找不到程序/).waitFor();
    await page.route(route,r=>r.fulfill({json:{refiners:{}}}),{times:1});
    await mouseClick(page,button("重新检测精读插件"));
    await panel.getByRole("alert").filter({hasText:/无法检测精读插件/}).waitFor();
    await page.route(route,r=>r.fulfill({json:{refiners:[]}}),{times:1});
    await mouseClick(page,button("重新检测精读插件"));
    await panel.getByText("未配置可选本地裁片精读插件").waitFor();
    await page.setViewportSize({width:390,height:780});
    await assertCleanGeometry(page,"narrow-missing");
    assert(await panel.evaluate(el=>el.scrollWidth<=el.clientWidth),"sidebar overflow");
    await page.waitForFunction(()=>document.querySelector('[data-page-num="1"] canvas[data-tone]')?.getBoundingClientRect().width>=300);
    await button("重新检测精读插件").scrollIntoViewIfNeeded();
    const visibility=await panel.evaluate(el=>{
      const pane=document.querySelector('main').getBoundingClientRect();
      const r=el.getBoundingClientRect();
      return pane.height>150 && r.top>=pane.bottom && r.right<=innerWidth;
    });
    assert(visibility,"PDF or notes panel occluded at narrow width");
    await shot("narrow-missing");
    assert.deepEqual(submits,[]);
    await page.setViewportSize({width:1280,height:800});
    await mouseClick(page,button("收起精读"));
    // Expand Stage-2 crop refine panel via real click
    await mouseClick(page, button("裁片精读"));
    await panel.getByText("第二阶段裁片精读（不自动覆盖当前正文）").waitFor();
    await assertCleanGeometry(page, "desktop-paper-refine-open");

    // Select both lines (line 0 and line 1)
    await page.getByLabel("选择第 1 行精读").check();
    await page.getByLabel("选择第 2 行精读").check();

    await panel.locator("summary").filter({hasText:"手动区域框"}).click();
    await panel.getByLabel("区域框 x0").fill("");
    await mouseClick(page,button("框选区域精读"));
    await panel.getByText(/请输入 0 到 1/).waitFor();
    assert.equal(submits.length,0);
    await panel.locator("summary").filter({hasText:"手动区域框"}).click();
    await panel.getByLabel("裁片模式").selectOption("block");
    await mouseClick(page,button("生成精读候选"));
    const block=panel.getByAltText("整块裁片原图");
    await block.evaluate(img=>img.decode());
    assert.equal(await panel.locator("[data-refine-result] img").count(),1);
    await page.route("**/ocr/1/refine",r=>r.fulfill({status:409,json:{detail:"本页版本已变化"}}),{times:1});
    await mouseClick(page,button("生成精读候选"));
    await panel.getByRole("alert").filter({hasText:"本页版本已变化"}).waitFor();
    assert.equal(await panel.locator("[data-refine-result]").count(),0);
    await page.route("**/ocr/1/refine",r=>r.fulfill({json:{diffs:null}}),{times:1});
    await mouseClick(page,button("生成精读候选"));
    await panel.getByRole("alert").filter({hasText:"裁片结果格式异常"}).waitFor();
    assert.equal(await panel.locator("[data-refine-result]").count(),0);
    await panel.getByLabel("裁片模式").selectOption("line");
    // Trigger Stage-2 crop refinement
    await mouseClick(page, button("生成精读候选"));
    await panel.locator('[data-refine-result="ready"]').waitFor();

    // Verify real PNG decoding of crop thumbnails and zero auto-overwrite of Stage-1 view
    await panel.locator("[data-refine-result] img").evaluateAll(imgs=>Promise.all(imgs.map(i=>i.decode())));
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

    await button("合并勾选行并标为人工校订").scrollIntoViewIfNeeded();
    await page.waitForTimeout(250);
    await shot("compact-dark");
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
    await shot("adopted");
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
