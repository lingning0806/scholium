const assert = require("node:assert/strict");
const {chromium} = require("playwright");
const [, , url, phase] = process.argv;

async function run() {
  const browser = await chromium.launch({executablePath:process.env.CHROMIUM_PATH});
  const page = await browser.newPage({viewport:{width:1200,height:780},deviceScaleFactor:1.25});
  const errors = [], calls = [];
  try {
    page.setDefaultTimeout(12000);
    page.on("pageerror",e=>errors.push(e.message));
    await page.route("**/*", r => {
      const req = r.request();
      if (!req.url().startsWith(url)) return r.abort();
      if (/qa\/stream|prelude\/generate/.test(req.url())) calls.push(req.postDataJSON());
      return r.continue();
    });
    const button = name => page.getByRole("button",{name,exact:true});
    const status = page.getByRole("region",{name:"整本识别"});
    await page.goto(url);
    await page.getByRole("button",{name:/^(开始|继续)阅读$/}).click();
    await button("识别与笔记").click();
    await status.waitFor();
    if (phase === "pause") {
      await page.getByLabel("OCR 引擎").selectOption("tesseract");
      await button("后台识别全书").click();
      await button("暂停识别").click();
      await status.getByText(/已暂停/).waitFor();
      assert.equal(calls.length,0);
    } else if (phase === "resume") {
      await status.getByText(/已暂停/).waitFor();
      await button("继续识别").click();
      await status.getByText(/后台处理中/).waitFor();
    } else {
      await status.getByText(/已结束 · 4 \/ 4/).waitFor();
      await status.getByText(/跳过原生 1 页/).waitFor();
      await page.getByLabel("OCR 引擎").selectOption("vision");
      await button("仅重试失败页").click();
      await status.getByText(/已结束 · 1 \/ 1/).waitFor();
      await button("增量识别").click();
      await status.getByText(/复用 4 页/).waitFor();
      assert.equal(calls.length,0);
      if (process.env.SCAN_SCREENSHOT) await page.screenshot({path:process.env.SCAN_SCREENSHOT.replace(".png","-job.png")});
      await button("全书检索").click();
      const query = page.getByPlaceholder(/关键词检索全书/);
      await query.fill("Doubtful");
      await query.press("Enter");
      await page.getByRole("button",{name:/低置信度 OCR.*Doubtful/}).click();
      await page.locator('[data-page-num="3"] [data-citation-fragment]').first().waitFor();
      await page.getByText("第 3 页 · 本地识别").waitFor();
      await button("语境问答").click();
      assert(await button("发送提问").isDisabled());
      await button("低置信度 · 对照原图校订").click();
      await button("逐行校订").click();
      await page.getByLabel("校订第 1 行").fill("Confirmed glyph");
      await button("确认已核对整页并保存").click();
      await page.getByText("Confirmed glyph",{exact:true}).first().waitFor();
      await button("重新识别本页").click();
      await page.getByText(/新识别结果已另存/).waitFor();
      await button("识别版本").click();
      await page.locator("summary").filter({hasText:/人工校订.*当前/}).waitFor();
      assert.equal(await page.locator("summary").filter({hasText:/tesseract|vision|人工校订/}).count(),3);
      await button("就本页提问").click();
      await button("伴读设置").click();
      await page.getByLabel("允许检索全书已识别文字").check();
      const question = page.getByPlaceholder(/针对第/);
      await question.fill("解释「Confirmed glyph」");
      await button("发送提问").click();
      const qa = page.locator('[data-qa-phrase="Confirmed glyph"]');
      await qa.waitFor();
      assert.match(await qa.textContent(),/人工校订/);
      await qa.click();
      await page.getByRole("group",{name:"页内引文定位"}).getByText("人工校订").waitFor();
      await button("导读台").click();
      await button("导读设置").click();
      await page.getByLabel(/导读包含已识别页面/).check();
      await button("重新生成导读").click();
      await page.locator("[data-guide-sources]").getByText(/人工校订 1/).click();
      assert.match(await page.locator('article [data-inline-page="3"]').first().textContent(),/校订/);
      assert.match(await page.locator('article [data-inline-page="2"]').first().textContent(),/OCR/);
      if (process.env.SCAN_SCREENSHOT) await page.screenshot({path:process.env.SCAN_SCREENSHOT.replace(".png","-sources.png")});
      assert.equal(await page.locator('article [data-evidence="book_text"]').count(),0);
      await page.locator('article [data-inline-page="2"]').first().click();
      await page.locator('[data-page-num="2"] [data-citation-fragment]').first().waitFor();
      await page.waitForFunction(() => {
        const rect = document.querySelector('[data-page-num="2"] [data-citation-fragment]')?.getBoundingClientRect();
        return rect && rect.top > 60 && rect.bottom < innerHeight &&
          document.querySelector('[aria-label="跳转页码"]').placeholder === "2";
      });
      await page.waitForTimeout(500);
      const mark = await page.locator('[data-page-num="2"] [data-citation-fragment]').first().boundingBox();
      assert(mark.y > 60 && mark.y < 730);
      assert.equal(calls.length,2);
      assert(calls.every(c=>c.include_ocr));
      if (process.env.SCAN_SCREENSHOT) await page.screenshot({path:process.env.SCAN_SCREENSHOT});
    }
    assert.deepEqual(errors,[]);
    console.log("Book OCR Chromium OK",phase);
  } catch (e) {
    console.log((await page.locator("body").innerText()).slice(-900));
    console.log(errors);
    throw e;
  } finally { await browser.close(); }
}
run().catch(e=>{console.error(e);process.exitCode=1;});
