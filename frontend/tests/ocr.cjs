const assert = require("node:assert/strict");
const { chromium } = require("playwright");
const [, , url, pdf, runMode] = process.argv;

async function run() {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const page = await browser.newPage({ viewport: { width: 1200, height: 750 }, deviceScaleFactor: 1.25 });
    page.on("response", async r => {
      if(r.url().endsWith("/qa/stream") && r.status() !== 200) console.error(r.status(),await r.text());
    });
    page.setDefaultTimeout(10000);
    const errors = [];
    const posts = [];
    page.on("pageerror", e => errors.push(e.message));
    await page.route("**/*", r => {
      const req = r.request();
      if (!req.url().startsWith(url)) return r.abort();
      if (req.method() === "POST") posts.push(req.url());
      return r.continue();
    });
    await page.goto(url);
    const button = name => page.getByRole("button",{ name,exact:true });
    await button("用路径打开（不复制）").click();
    await page.getByPlaceholder(/粘贴本地 PDF/).fill('"' + pdf + '"');
    await button("导入并开书").click();
    const choose = page.getByLabel("OCR 引擎");
    await choose.waitFor();
    assert.equal(await button("全书检索").count(),1);
    await page.getByTitle("折叠/展开右栏").click();
    await button("识别与笔记").click();
    await choose.waitFor();
    const panel = page.getByRole("region", {name:"本页识别与笔记"});
    await page.locator('[data-page-num="1"] canvas[data-tone="paper"]').waitFor();
    assert.equal(posts.filter(x=>x.includes("/ocr/")).length,0);
    if (runMode==="mock") {
      const advice=page.getByRole("dialog",{name:"识别引擎怎么选"});
      const language=page.getByLabel("OCR 语言",{exact:true});
      await button("识别引擎怎么选").click();
      await button("德文长 ſ").click();
      await advice.getByText(/未检测到适配组合/).waitFor();
      assert((await advice.innerText()).includes("PaddleOCR-VL 1.8 · 仅评测"));
      assert(!await button("选用此组合").count());
      assert.equal(await language.inputValue(),"eng");
      if(process.env.IMPORT_SHOTS) await page.screenshot({path:process.env.IMPORT_SHOTS+"/ocr-help.png"});
      await button("古希腊文").click();
      await button("选用此组合").click();
      assert.equal(await language.inputValue(),"grc");
      await button("识别引擎怎么选").click();
      await button("中英德混排").click();
      await button("选用此组合").click();
      assert.equal(await language.inputValue(),"chi_sim+eng+deu");
      await button("识别引擎怎么选").click();
      await button("双栏或密集脚注").click();
      await advice.getByText(/先用能给出行框/).waitFor();
      await page.keyboard.press("Escape");
      assert.equal(await language.inputValue(),"chi_sim+eng+deu");
      assert.deepEqual(posts.filter(u=>u.includes("/ocr/")),[]);
      console.log("OCR guidance: missing language, Greek, mixed, columns and no auto-start OK");
    }
    const vision = await choose.locator('option[value="vision"]').count();
    const tess = await choose.locator('option[value="tesseract"]').count();
    const go = async n => {
      const input = page.getByLabel("跳转页码");
      await input.fill(String(n));
      await input.press("Enter");
      await panel.getByText("第 " + n + " 页 · 本地识别").waitFor();
      await page.waitForTimeout(900);
      await panel.getByText("第 " + n + " 页 · 本地识别").waitFor();
    };
    for (const n of [1,2]) {
      if (n === 2) await go(2);
      const english = async () => page.getByLabel("OCR 语言").selectOption("eng");
      if (vision) await choose.selectOption("vision");
      if (tess && (!vision || n === 2)) {
        await choose.selectOption("tesseract");
        if (await page.getByLabel("OCR 语言").locator('option[value="eng"]').count()) await english();
        else if (vision) await choose.selectOption("vision");
      }
      await button("识别当前页").click();
      await panel.getByText(n === 1 ? /Reading the original page/i : /Next chapter/i).first().waitFor({timeout:80000});
      await button("对照原图第 1 行").click();
      await page.locator('[data-page-num="' + n + '"] .scholium-jump-pulse').waitFor();
    }
    await panel.getByPlaceholder(/记录本页疑问/).fill("页批注留在第二页");
    await button("保存页批注").click();
    await panel.getByText("页批注留在第二页", {exact:true}).waitFor();
    await page.route("**/system/ocr", r=>r.fulfill({json:{}}));
    await page.goto(url);
    await page.getByRole("button",{name:/扫描样本 original/}).first().click();
    await panel.getByText(/未检测到可用的本地 OCR/).waitFor();
    await button("识别引擎怎么选").click();
    await button("古希腊文").click();
    assert.equal(await button("选用此组合").count(),0);
    await button("关闭识别引擎怎么选").click();
    await go(2);
    await panel.getByText("页批注留在第二页", {exact:true}).waitFor();
    await panel.getByText(/Next chapter/i).first().waitFor();
    await go(1);
    await panel.getByText(/Reading the original page/i).first().waitFor();
    assert.equal(await panel.getByText("页批注留在第二页").count(),0);
    assert.equal(posts.filter(x=>x.includes("/ocr/")).length,2);
    assert.equal(posts.filter(x=>/qa\/stream|prelude\/generate/.test(x)).length,0);
    const line = page.locator('[data-page-num="1"] [data-ocr-line="0"]');
    const select = async () => {
      await line.waitFor();
      const box = await line.boundingBox();
      assert(box && box.width > 80);
      const y = box.y + box.height / 2;
      await page.mouse.move(box.x + 1,y);
      await page.mouse.down();
      await page.mouse.move(box.x + box.width - 1,y,{steps:14});
      await page.mouse.up();
      assert.match(await page.evaluate(()=>String(window.getSelection())), /Reading the original page/i);
    };
    await select();
    await button("查术语").click();
    assert.match(await page.getByLabel("检索术语",{exact:true}).inputValue(), /Reading the original page/i);
    assert.equal(await page.evaluate(()=>String(window.getSelection())), "");
    await button("本页 OCR").click();
    await select();
    await button("高亮保存").click();
    await page.locator('[data-page-num="1"] [data-highlight-id]').first().waitFor();
    assert.equal(await page.locator('[data-page-num="1"] [data-highlight-id]').count(),1);
    await select();
    await button("追问此段").click();
    await page.locator("[data-ocr-notice]").waitFor();
    assert.equal(posts.filter(x=>x.includes("/qa/stream")).length,0);
    const question = page.getByPlaceholder(/针对第/);
    await question.fill("精读这个选段");
    const req = page.waitForRequest(r => r.url().endsWith("/qa/stream"));
    await button("发送提问").click();
    const sent = (await req).postDataJSON();
    assert.equal(sent.mode, "fast");
    assert.equal(sent.ocr_revision, await line.locator("..").getAttribute("data-ocr-revision"));
    assert.equal(sent.selection.ocr_revision,sent.ocr_revision);
    const ref = page.locator("[data-qa-phrase]").first();
    await ref.waitFor();
    assert.match(await ref.textContent(), /OCR 待核对/);
    assert.equal(await page.locator('[data-evidence="book_text"]').count(),0);
    await ref.click();
    const hit = page.locator('[data-page-num="1"] [data-citation-fragment]').first();
    await hit.waitFor();
    const geom = await line.boundingBox(), fragment = await hit.boundingBox();
    assert(Math.abs(geom.x-fragment.x)<4 && Math.abs(geom.y-fragment.y)<6);
    const end = await page.locator('[data-page-num="1"] [data-citation-fragment]').last().boundingBox();
    assert(Math.abs(geom.x + geom.width - end.x - end.width)<6);
    if (runMode === "mock") {
      await button("下一处引文").click();
      await page.getByText("2 / 2", {exact:true}).waitFor();
      assert((await hit.boundingBox()).y > fragment.y + 20);
      await button("上一处引文").click();
    }
    if (process.env.SCAN_SCREENSHOT) await page.screenshot({path:process.env.SCAN_SCREENSHOT});
    await button("关闭引文定位").click();
    await button("取消引用选段").click();
    await button("本页 OCR").click();
    await go(2);
    await button("就本页提问").click();
    await question.fill("「chapter」如何理解？");
    await button("发送提问").click();
    await page.locator('[data-qa-phrase="chapter"]').click();
    const secondHit = page.locator('[data-page-num="2"] [data-citation-fragment]').first();
    await secondHit.waitFor();
    const secondLine = page.locator('[data-page-num="2"] [data-ocr-line="0"]');
    const row = await secondLine.boundingBox();
    assert((await secondHit.boundingBox()).width < row.width * .8);
    assert((await secondHit.boundingBox()).x > row.x + row.width * .2);
    if (tess && await secondLine.locator("[data-ocr-token]").count() === 2) {
      const token = await secondLine.locator("[data-ocr-token]").last().boundingBox();
      assert(Math.abs(token.x - (await secondHit.boundingBox()).x) < 3);
    }
    await page.goto(url);
    await page.getByRole("button",{name:/扫描样本 original/}).first().click();
    await button("语境问答").click();
    await ref.click();
    await hit.waitFor();
    await page.locator('[data-page-num="1"] [data-highlight-id]').first().waitFor();
    assert.equal(posts.filter(x=>x.includes("/ocr/")).length,2);
    assert.equal(posts.filter(x=>x.includes("/qa/stream")).length,2);
    if (runMode === "mock") {
      await button("关闭引文定位").click();
      await page.setViewportSize({width:1040,height:720});
      const mixed = page.locator('[data-page-num="1"] [data-ocr-line="2"]');
      await mixed.click({trial:true});
      await page.waitForFunction(() => document.querySelector('[data-page-num="1"] [data-ocr-line="2"]')
        ?.getBoundingClientRect().top > 80);
      const firstRow = await mixed.boundingBox();
      const lastRow = await page.locator('[data-page-num="1"] [data-ocr-line="3"]').boundingBox();
      await page.mouse.move(firstRow.x+1,firstRow.y+firstRow.height/2);
      await page.mouse.down();
      await page.mouse.move(lastRow.x+lastRow.width-1,lastRow.y+lastRow.height/2,{steps:14});
      await page.mouse.up();
      assert.equal((await page.evaluate(()=>String(window.getSelection()))).replace(/\s/g,""),"知性与Reason");
      await button("追问此段").click();
      await question.fill("解释「知性与Reason」");
      const pending = page.waitForRequest(r => r.url().endsWith("/qa/stream"));
      await button("发送提问").click();
      const mixedRequest = (await pending).postDataJSON();
      assert.equal(mixedRequest.selection.rects.length,2);
      await page.locator('[data-qa-phrase="知性与Reason"]').last().click();
      await hit.waitFor();
      assert.equal(await page.locator('[data-page-num="1"] [data-citation-fragment]').count(),4);
      await page.unroute("**/system/ocr");
      await button("本页 OCR").click();
      // Do not issue another page jump: that would dismiss the active citation.
      await panel.getByText("第 1 页 · 本地识别").waitFor();
      await button("重新识别本页").click();
      await panel.getByText("Updated transcript").first().waitFor();
      await page.getByText(/未匹配当前 OCR 转写/).waitFor();
      await button("语境问答").click();
      await ref.click();
      await page.getByText(/未匹配当前 OCR 转写/).waitFor();
      assert.equal(await hit.count(),0);
      assert.equal(await page.locator("[data-highlight-id]").count(),1);
      assert.equal(posts.filter(x=>x.includes("/qa/stream")).length,3);
    }
    assert.deepEqual(errors,[]);
    console.log("OCR drag, persistent highlight, scoped mock QA, citations and history OK");
    console.log("Scanned pages, OCR, line jumps, page notes, offline reopen OK");
  } finally { await browser.close(); }
}
run().catch(e=>{ console.error(e); process.exitCode=1; });
