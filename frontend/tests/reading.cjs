const assert = require("node:assert/strict");
const { chromium } = require("playwright");
const [, , url, pdf] = process.argv;

async function run() {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const page = await browser.newPage({ viewport: { width: 1024, height: 640 } });
    page.setDefaultTimeout(7000);
    const errors = [];
    page.on("pageerror", e => errors.push(e.message));
    await page.route("**/*", r => r.request().url().startsWith(url) ? r.continue() : r.abort());
    const button = name => page.getByRole("button", { name, exact: true });
    await page.goto(url);
    await button("导入 PDF").click();
    await button("用路径打开（不复制）").click();
    await page.getByPlaceholder(/粘贴本地 PDF/).fill(pdf);
    await button("导入并开书").click();
    await button("从第 1 页开始").click();
    const panel = page.locator("main .overflow-auto");
    const tone = button("PDF 自适应底色");
    const theme = button("切换日夜主题");
    async function pixels(mode) {
      const pages = page.locator('main canvas[data-tone="' + mode + '"]');
      await pages.nth(1).waitFor({state:"attached"});
      return pages.evaluateAll(items => items.map(c => {
        const pixel = (x,y) => [...c.getContext("2d").getImageData(x*c.width/595, y*c.height/842, 1, 1).data].slice(0,3);
        return [pixel(30,30), pixel(75,160), pixel(110,160)];
      }));
    }
    const paper = await pixels("paper");
    assert.deepEqual(paper[0][0], [248,244,235]);
    assert.ok(paper[1][0][0] > paper[1][0][2]);
    await tone.click();
    const original = await pixels("original");
    assert.deepEqual(original[0][0], [255,255,255]);
    await theme.click();
    assert.deepEqual(await pixels("original"), original);
    await tone.click();
    const night = await pixels("dark");
    for (const i of [0,1]) {
      assert.ok(night[i][0][0] < 32 && night[i][1][0] > 220);
      assert.deepEqual(paper[i][2], original[i][2]);
      assert.deepEqual(night[i][2], original[i][2]);
    }
    await theme.click();
    assert.deepEqual(await pixels("paper"), paper);
    assert.ok(await panel.evaluate(el => el.scrollWidth <= el.clientWidth + 1));
    const line = page.locator('[data-page-num="1"] .textLayer span').filter({hasText:"argument starts"}).first();
    await line.waitFor();
    await panel.evaluate(el => {
      const s = [...el.querySelectorAll(".textLayer span")].find(n => n.textContent.includes("argument starts"));
      el.scrollTop += s.getBoundingClientRect().y - el.getBoundingClientRect().y - 18;
    });
    const b = await line.boundingBox();
    await page.mouse.move(b.x + 2,b.y + 5);
    await page.mouse.down();
    await page.mouse.move(b.x + 145,b.y + 5,{steps:10});
    await page.mouse.up();
    const ask = button("追问此段");
    const popup = await ask.boundingBox();
    assert.ok(popup.y >= b.y + b.height);
    await ask.click();
    const input = page.locator("textarea");
    await input.fill("测试连续阅读");
    await button("伴读设置").click();
    await button("连接设置").click();
    const dialog = page.getByRole("dialog", {name:"连接设置"});
    await dialog.waitFor();
    assert.ok((await input.boundingBox()).y + (await input.boundingBox()).height <= 640);
    await page.keyboard.press("Escape");
    await dialog.waitFor({state:"hidden"});
    assert.equal(await input.inputValue(),"测试连续阅读");
    await input.press("Enter");
    const log = page.getByRole("region",{name:"伴读消息"});
    await page.waitForFunction(() => {
      const el = document.querySelector('[aria-label="伴读消息"]');
      return el.scrollTop > 130;
    });
    await log.evaluate(el => el.scrollTop = 0);
    await button("↓ 继续跟随回答").waitFor();
    await button("↓ 回到最新回答").waitFor();
    assert.equal(await log.evaluate(el=>el.scrollTop),0);
    await page.route("**/qa/stream", r => r.fulfill({status:422,json:{detail:"离线测试失败"}}));
    await input.fill("保留提问");
    await input.press("Enter");
    const alert = page.getByRole("alert").filter({hasText:"离线测试失败"});
    await alert.waitFor();
    assert.ok((await alert.boundingBox()).y < (await input.boundingBox()).y);
    assert.equal(await input.inputValue(),"保留提问");
    await button("关闭错误提示").click();
    await button("↓ 回到最新回答").click();
    const refs = page.locator("[data-qa-phrase]");
    assert.equal(await refs.count(),0);
    await page.getByRole("button",{name:/引文定位 · 5 处/}).click();
    assert.equal(await refs.count(),5);
    await refs.first().click();
    const group = page.getByRole("group",{name:"页内引文定位"});
    await group.waitFor();
    await button("全书检索").click();
    const g = await group.boundingBox();
    const search = await page.getByPlaceholder(/输入原文或中文关键词/).boundingBox();
    assert.ok(g.y >= search.y + search.height && g.y + g.height <= (await panel.boundingBox()).y);
    await button("全书检索").click();
    await theme.click();
    await pixels("dark");
    await page.locator("[data-citation-fragment]").first().waitFor();
    assert.deepEqual(errors,[]);
    console.log("Reading UX OK: native + scanned, color, original, fit, selection, settings, scroll pause, errors, citations");
  } finally { await browser.close(); }
}
run().catch(e => { console.error(e); process.exitCode = 1; });
