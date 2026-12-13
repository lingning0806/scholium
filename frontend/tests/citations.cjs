const { chromium } = require("playwright");
const assert = require("node:assert/strict");
const [, , url, fixtures] = process.argv;

async function run() {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const page = await browser.newPage({ viewport: { width: 1440, height: 800 } });
    page.setDefaultTimeout(7000);
    await page.route("**/*", r => r.request().url().startsWith(url) ? r.continue() : r.abort());
    const errors = [];
    page.on("pageerror", e => errors.push(e.message));
    // Three readings of the same selected sentence, followed by an explicit override.
    await page.goto(url);
    await page.getByRole("button", { name: /sample/i }).first().click();
    await page.getByRole("button",{name:"导读设置"}).click();
    await page.getByRole("button", { name: /mock.*gemini|离线 Mock/i }).first().click();
    await page.getByRole("option", { name: /Gemini 官方 API · Gemini 4 Neon/ }).last().click();
    await page.getByText(/尚未配置密钥/).waitFor();
    assert.ok(await page.getByRole("button", { name: "重新生成导读" }).isDisabled());
    await page.getByText("原典引文盘点").first().click();
    await page.locator('[data-citation-ref="KrV B139"]').getByText("p.3", { exact: true }).click();
    const focusPage = page.locator('[data-page-num="3"]');
    const selector = page.getByRole("combobox", { name: "阅读方式", exact: true });
    const quoteText = "It does not justify the rule.";
    const span = focusPage.locator(".textLayer span").filter({ hasText: quoteText }).first();
    await span.waitFor();
    await page.getByRole("button", { name: "关闭引文定位" }).click();
    const connections = page.getByRole("button", { name: "连接设置" });
    await page.getByRole("button", { name:"伴读设置" }).click();
    await connections.click();
    await page.getByRole("button", { name: "CLI", exact: true }).click();
    assert.equal(await page.getByRole("button", { name: /Agy/i }).count(), 0);
    await page.getByRole("button", { name: "云端 API" }).click();
    await page.getByRole("button", { name: "Gemini 官方 API", exact: true }).click();
    await page.getByRole("button",{name:/硅基流动/}).click();
    assert(!await page.getByPlaceholder("Base URL").isVisible());
    await page.locator('input[type="password"]').fill("offline-test-only");
    await page.getByRole("button",{name:/OpenRouter/}).click();
    assert.equal(await page.locator('input[type="password"]').inputValue(),"");
    await page.getByRole("button",{name:"Gemini 官方 API",exact:true}).click();
    assert.equal(await page.getByLabel("Gemini API 模型").inputValue(), "gemini-4-hydrogen");
    assert.equal(await page.locator('input[type="password"]').count(), 0);
    assert.equal(await page.getByPlaceholder(/Base URL/).count(), 0);
    await page.getByRole("button", { name: "测试连通" }).click();
    await page.getByText(/未连接 Gemini API/).waitFor();
    await page.getByRole("button", { name: "关闭连接设置" }).click();
    console.log("Gemini isolated settings + no mock false positive OK");
    await span.hover();
    await span.evaluate((el, quote) => {
      const text = el.firstChild;
      const start = text.data.indexOf(quote);
      const range = document.createRange();
      range.setStart(text, start);
      range.setEnd(text, start + quote.length);
      const selection = window.getSelection();
      selection.removeAllRanges();
      selection.addRange(range);
      el.dispatchEvent(new MouseEvent("mouseup", { bubbles: true }));
    }, quoteText);
    await page.getByRole("button", { name: "追问此段" }).click();
    await page.getByText(/引用划选句 · p.3/).waitFor();
    assert.equal(await selector.inputValue(), "auto");
    const models = page.getByRole("button", { name: "模型分配" });
    const once = page.getByRole("combobox", { name: "本次模型", exact: true });
    const research = page.getByRole("combobox", { name: "研究讨论伴读模型" });
    const selectedMock = JSON.stringify(["mock", "mock-scholar"]);
    const dialog = page.getByRole("dialog", { name: "模型分配" });
    const composer = page.getByPlaceholder(/针对第 3 页提问/);
    await composer.fill("保留我的草稿");
    await models.click();
    await research.selectOption(JSON.stringify(["ollama", "qwen2.5:14b"]));
    await dialog.getByRole("button", { name: "自定义研究讨论伴读模型" }).click();
    await dialog.getByLabel("研究讨论伴读模型 ID").fill("qwen3:8b");
    assert.equal(await research.inputValue(), JSON.stringify(["ollama", "qwen3:8b"]));
    await page.keyboard.press("Escape");
    await models.click();
    assert.equal(await research.inputValue(), "");
    await research.selectOption(selectedMock);
    await dialog.getByRole("combobox", { name: "前置导读模型", exact: true }).selectOption(selectedMock);
    const saving = page.waitForRequest(r => r.url().endsWith("/ai/config") && r.method() === "POST");
    await dialog.getByRole("button", { name: "保存分配" }).click();
    const configPatch = (await saving).postDataJSON();
    assert.deepEqual(configPatch.reading_models, { research: { provider: "mock", model: "mock-scholar" } });
    assert.equal(configPatch.prelude_provider, "mock");
    assert.ok(!Object.keys(configPatch).some(key => key.includes("key")));
    await dialog.waitFor({state:"hidden"});
    assert.equal(await composer.inputValue(), "保留我的草稿");
    await page.getByText(/引用划选句 · p.3/).waitFor();
    await models.click();
    assert.equal(await research.inputValue(), selectedMock);
    await page.keyboard.press("Escape");
    await once.selectOption(selectedMock);
    let readingThread;
    async function readAs(question, choice, expected, label, anchored = true) {
      await selector.selectOption(choice);
      const input = page.getByPlaceholder(/针对第 3 页提问/);
      await input.fill(question);
      const wait = page.waitForResponse(r => r.url().endsWith("/qa/stream"));
      await input.press("Enter");
      let response = await wait;
      if (expected === "research") {
        assert.equal(response.status(), 409);
        await page.getByText(/尚未调用模型/).waitFor();
        assert.equal(await input.inputValue(), question);
        const confirmed = page.waitForResponse(r => r.url().endsWith("/qa/stream"));
        await page.getByRole("button", { name: "确认发送" }).click();
        response = await confirmed;
      }
      assert.equal(response.status(), 200);
      const request = response.request().postDataJSON();
      assert.equal(request.reading_mode, choice);
      assert.equal(request.page_num, 3);
      if (anchored) assert.equal(request.selection.selected_text, quoteText);
      else assert.equal(request.selection, null);
      const answer = JSON.parse((await response.text()).split("event: done\ndata: ")[1].split("\n")[0]);
      const m = answer.message;
      const expectedModel = !readingThread || expected === "research" ? "mock-scholar" : "offline-default";
      assert.equal(request.model, readingThread ? undefined : "mock-scholar");
      assert.equal(m.model, expectedModel);
      await page.locator('[data-answer-model="' + expectedModel + '"]').last().waitFor();
      assert.equal(await once.inputValue(), "");
      assert.equal(m.context_manifest.reading_mode, expected);
      assert.ok(m.content.startsWith(label), m.content);
      if (readingThread) {
        assert.equal(answer.thread_id, readingThread);
        assert.ok(m.context_manifest.history_turns >= 1);
      }
      readingThread = answer.thread_id;
      if (anchored) assert.equal(m.citations[0].phrase, quoteText);
      else assert.ok(m.content.includes("待核实") && !m.citations.length);
      await page.waitForFunction(() => document.querySelector('select[aria-label="阅读方式"]')?.disabled === false);
      await page.locator(".qa-prose").last().getByText(label, { exact: true }).waitFor();
    }
    await readAs("这一章为何突然谈图示？这段怎样推进全章论证？", "auto", "guide", "【模式：导读】");
    await readAs("这里的 It 指什么？not 限定了哪一步推论？", "auto", "close", "【模式切换：导读 → 精读】");
    await readAs("我认为作者排除了图示的一切作用。这个解释成立吗？最强反例是什么？",
      "auto", "research", "【模式切换：精读 → 研究讨论】");
    await readAs("这里的 It 指什么？", "guide", "guide", "【模式切换：研究讨论 → 导读】");
    const footer = page.locator('[data-qa-phrase="' + quoteText + '"]');
    assert.equal(await footer.count(), 4);
    console.log("Model preferences, cancel, one-turn choice, confirmation and actual model OK");
    await footer.first().click();
    await focusPage.locator("[data-citation-fragment]").first().waitFor();
    await page.getByRole("button", { name: "关闭引文定位" }).click();
    await page.locator(".qa-prose").last().getByText("p.3", { exact: true }).click();
    await focusPage.locator("[data-citation-fragment]").first().waitFor();
    await page.getByRole("button", { name: "取消引用选段" }).click();
    await readAs("核对「无法在原文中找到的引文」", "auto", "close", "【模式切换：导读 → 精读】", false);
    console.log("Reading modes selection, context, override, insufficient evidence and jumps OK");
    const cases = JSON.parse(fixtures);
    const samePage = cases.filter(([, num]) => num === 6);
    for (const [name, num, refs, width, height, quote = name, quotes = refs] of cases) {
      await page.goto(url);
      await page.getByRole("button", { name: /sample/i }).first().click();
      await page.getByText("原典引文盘点").first().click();
      const row = page.locator("[data-citation-ref]").filter({ has: page.getByText(name, { exact: true }) });
      await row.getByText("p." + num, { exact: true }).click();
      const group = page.getByRole("group", { name: "页内引文定位" });
      const marks = page.locator('[data-page-num="' + num + '"] [data-citation-fragment]');
      async function check(i, hits = refs) {
        await group.getByText((i + 1) + " / " + hits.length).waitFor();
        await marks.first().waitFor();
        const actual = await marks.evaluateAll((nodes, [w, h]) => nodes.map(node => {
          const p = node.parentElement.getBoundingClientRect();
          const r = node.getBoundingClientRect();
          return [(r.left - p.left) * w / p.width, (r.top - p.top) * h / p.height,
                  (r.right - p.left) * w / p.width, (r.bottom - p.top) * h / p.height];
        }), [width, height]);
        assert.equal(actual.length, hits[i].length);
        actual.forEach((box, j) => box.forEach((x, k) =>
          assert.ok(Math.abs(x - hits[i][j][k]) < 4, JSON.stringify({ name, i, actual, expected: hits[i] }))));
        await page.waitForFunction(n => {
          const mark = document.querySelector('[data-page-num="' + n + '"] [data-citation-fragment]');
          if (!mark) return false;
          const r = mark.getBoundingClientRect();
          return document.elementsFromPoint(r.x + r.width / 2, r.y + r.height / 2)
            .includes(mark.closest("[data-page-num]"));
        }, num);
      }
      await check(0);
      for (let i = 1; i <= refs.length; i++) {
        await group.getByRole("button", { name: "下一处引文" }).click();
        await check(i % refs.length);
      }
      await group.getByRole("button", { name: "上一处引文" }).click();
      await check(refs.length - 1);
      const oldWidth = (await marks.first().boundingBox()).width;
      await page.getByRole("button", { name: "放大页面" }).click();
      await page.waitForFunction(w =>
        document.querySelector("[data-citation-fragment]")?.getBoundingClientRect().width > w * 1.05,
        oldWidth);
      await check(refs.length - 1);
      await group.getByRole("button", { name: "关闭引文定位" }).click();
      await marks.first().waitFor({ state: "detached" });
      if (num >= 8) {
        const input = page.getByPlaceholder(new RegExp("针对第 " + num + " 页提问"));
        await input.fill("解释「" + quote + "」的语境");
        await input.press("Enter");
        const footer = page.locator('[data-qa-phrase="' + quote + '"]').last();
        await footer.waitFor();
        const inline = page.locator(".qa-prose").getByText("p." + num, { exact: true }).last();
        for (const button of [inline, footer]) {
          await button.click();
          await group.getByText(quote, { exact: true }).waitFor();
          await check(0, quotes);
          await group.getByRole("button", { name: "下一处引文" }).click();
          await check(1, quotes);
          await group.getByRole("button", { name: "关闭引文定位" }).click();
          await marks.first().waitFor({ state: "detached" });
        }
        console.log("QA inline + footer", quote, "hits OK");
      }
      if (num === 6 && name === samePage.at(-1)[0]) {
        const input = page.getByPlaceholder(/针对第 6 页提问/);
        await input.fill("比较" + samePage.map(([term]) => "「" + term + "」").join("、"));
        await input.press("Enter");
        const buttons = page.locator(".qa-prose").last().getByText("p.6", { exact: true });
        await buttons.nth(2).waitFor();
        for (const i of [2, 0, 1]) {
          const [term, , boxes] = samePage[i];
          const footer = page.locator('[data-qa-phrase="' + term + '"]').last();
          for (const button of [buttons.nth(i), footer]) {
            await button.click();
            await group.getByText(term, { exact: true }).waitFor();
            await check(0, boxes);
            await group.getByRole("button", { name: "下一处引文" }).click();
            await check(1, boxes);
          }
          console.log("QA distinct p.6", term, "hits OK");
        }
      }
      // Leaving the page now flushes zoom too. Avoid accumulating +15% across fixtures.
      await page.getByRole("button", { name: "适合页宽" }).click();
      console.log(name, "page", num, refs.length, "hits OK");
    }
    const [bridge, missing, expected] = JSON.parse(process.argv[4]);
    async function openReference(name) {
      await page.goto(url);
      await page.getByRole("button", { name: /sample/i }).first().click();
      await page.getByText("原典引文盘点").first().click();
      const label = name === bridge ? "p.13–14" : "p.13";
      await page.locator('[data-citation-ref="' + name + '"]').getByRole("button", { name: label, exact: true }).click();
    }
    const group = page.getByRole("group", { name: "页内引文定位" });
    async function checkBridge() {
      await group.getByText(bridge, { exact: true }).waitFor();
      for (const i of [0, 1]) {
        const mark = page.locator('[data-page-num="' + (13 + i) + '"] [data-citation-fragment]');
        await mark.waitFor();
        const box = await mark.evaluate(el => {
          const r = el.getBoundingClientRect(), p = el.parentElement.getBoundingClientRect();
          return [(r.left - p.left) * 595 / p.width, (r.top - p.top) * 842 / p.height,
                  (r.right - p.left) * 595 / p.width, (r.bottom - p.top) * 842 / p.height];
        });
        assert.ok(box.every((x, k) => Math.abs(x - expected[i][k]) < 4), JSON.stringify({box, expected}));
        await page.waitForFunction(n => {
          const el = document.querySelector('[data-page-num="' + n + '"] [data-citation-fragment]');
          if (!el) return false;
          const r = el.getBoundingClientRect();
          return document.elementsFromPoint(r.x + r.width / 2, r.y + r.height / 2)
            .includes(el.closest("[data-page-num]"));
        }, 13 + i);
        await group.getByRole("button", { name: i ? "返回第 13 页" : "续见第 14 页" }).click();
      }
    }
    async function ask(text) {
      const input = page.getByPlaceholder(/针对第 13 页提问/);
      await input.fill(text);
      await input.press("Enter");
    }
    async function checkFailure(reason) {
      const notice = page.getByRole("status").filter({ hasText: reason });
      await notice.waitFor();
      assert.equal(await page.locator("[data-citation-fragment]").count(), 0);
      await notice.getByRole("button", { name: "关闭定位提示" }).click();
      await notice.waitFor({ state: "detached" });
    }
    await openReference(missing);
    await checkFailure("未找到精确引文");
    // A stale pack can have a valid first fragment but no matching continuation.
    const endpoint = url + "api/v1/books/*/prelude";
    await page.route(endpoint, async route => {
      const response = await route.fetch();
      const json = await response.json();
      json.citations.find(c => c.raw_ref === bridge).page_segments["13"][1] = "失效续文";
      await route.fulfill({ response, json });
    });
    await openReference(bridge);
    await checkFailure("未能完整定位跨页引文");
    await page.unroute(endpoint);
    await openReference(bridge);
    await page.setViewportSize({ width: 900, height: 600 });
    await checkBridge();
    const closeBar = await group.getByRole("button", { name: "关闭引文定位" }).boundingBox();
    const scrollPort = await page.locator("main .overflow-auto").boundingBox();
    assert.ok(closeBar.x + closeBar.width <= scrollPort.x + scrollPort.width);
    assert.ok(closeBar.y + closeBar.height <= scrollPort.y);
    await page.setViewportSize({ width: 1440, height: 800 });
    await ask("解释「" + bridge + "」");
    for (const term of [bridge, missing]) {
      if (term === missing) await ask("测试未核实引文");
      const footer = page.locator('[data-qa-phrase="' + term + '"]').last();
      await footer.waitFor();
      const inline = page.locator(".qa-prose").last().getByText("p.13", { exact: true }).first();
      for (const button of [inline, footer]) {
        await button.click();
        if (term === bridge) await checkBridge();
        else await checkFailure("引文未通过原文核验");
      }
    }
    console.log("Prelude + QA cross-page and failure notices hits OK");
    // Old source contains only one page ref for three different quotes.
    const forbidden = [];
    await page.route(/\/(prelude\/generate|qa\/stream|reparse-toc)$/, route => {
      forbidden.push(route.request().url());
      return route.abort();
    });
    for (const mode of ["automatic", "manual", "reopened"]) {
      await page.goto(url);
      await page.getByRole("button", { name: "Legacy archive", exact: true }).click();
      await page.getByText("历史导读正文").waitFor();
      if (mode === "automatic") {
        await page.locator(".editorial-prose").getByText("p.13", { exact: true }).click();
        await checkBridge();
      } else if (mode === "reopened") {
        await page.getByRole("button", { name: "语境与研究备忘", exact: true }).click();
        await page.locator(".editorial-prose").getByText("p.6", { exact: true }).click();
        await group.getByText("critical judgment").waitFor();
        await group.getByText("1 / 2").waitFor();
      } else {
        await page.getByText("原典引文盘点").first().click();
        await page.getByRole("button", { name: "重新核验导读与历史问答" }).click();
        await page.getByText("本地核验完成 · 导读 3 条 · 问答 3 条 · 未核实 1 条").waitFor();
        await page.getByRole("button", { name: "p.13–14", exact: true }).click();
        await checkBridge();
      }
      const inline = page.locator(".qa-prose").getByText("p.13", { exact: true });
      await inline.nth(1).click();
      await group.getByText("1 / 2").waitFor();
      await group.getByRole("button", { name: "下一处引文" }).click();
      await group.getByText("2 / 2").waitFor();
      await inline.nth(2).click();
      await checkFailure("引文未通过原文核验");
      await inline.first().click();
      await checkBridge();
      await page.locator('[data-qa-phrase="' + bridge + '"]').click();
      await checkBridge();
      console.log("Legacy", mode, "prelude + history hits OK");
    }
    for (const [fault, message] of [
      ["legacy", "旧版逐页文本未记录提取版本"], ["missing", "逐页文本缺失"], ["corrupt", "逐页文本损坏"], ["stale", "文本提取版本不匹配"],
    ]) {
      await page.goto(url);
      await page.getByRole("button", { name: "Repair " + fault, exact: true }).click();
      await page.getByText("历史导读正文").waitFor();
      if (fault === "corrupt") await page.getByText("从第 1 页开始").click();
      const banner = page.getByRole("region", { name: "逐页文本检查" });
      await banner.getByText(message).waitFor();
      await banner.getByRole("button", { name: "从原始 PDF 修复并核验" }).click();
      await banner.getByText("已修复 14 页 · 核验导读 3 条、问答 3 条 · 未核实 1 条").waitFor();
      if (fault !== "corrupt") {
        await page.locator(".editorial-prose").getByText("p.13", { exact: true }).click();
        await checkBridge();
      }
      await page.locator('[data-qa-phrase="' + bridge + '"]').click();
      await checkBridge();
      await page.locator(".qa-prose").getByText("p.13", { exact: true }).nth(2).click();
      await checkFailure("引文未通过原文核验");
      const health = page.waitForResponse(r => r.url().endsWith("/text-health"));
      await page.goto(url);
      await page.getByRole("button", { name: "Repair " + fault, exact: true }).click();
      assert.equal((await (await health).json()).status, "ok");
      await page.locator(".editorial-prose").getByText("p.13", { exact: true }).click();
      await checkBridge();
      console.log("Repair", fault, "prelude + QA + reopen hits OK");
    }
    await page.goto(url);
    await page.getByRole("button", { name: "Repair mismatch", exact: true }).click();
    const warning = page.getByRole("region", { name: "逐页文本检查" });
    await warning.getByText(/原始 PDF 指纹不匹配/).waitFor();
    assert.equal(await warning.getByRole("button", { name: "从原始 PDF 修复并核验" }).count(), 0);
    await page.getByText("历史导读正文").waitFor();
    console.log("Repair mismatch blocked, existing prelude readable");
    await page.goto(url);
    const manage = page.getByRole("button", {name:"书库管理"});
    await manage.click();
    const panel = page.getByRole("region", { name: "书库健康检查" });
    const filter = panel.getByRole("combobox", { name: "故障类型" });
    const checkbox = name => panel.getByRole("checkbox", { name, exact: true });
    const progress = panel.getByRole("progressbar");
    const select = value => filter.selectOption(value);
    const done = text => panel.getByRole("status").filter({ hasText: text }).waitFor();
    await panel.getByRole("button", { name: "检查全库", exact: true }).click();
    await done("全库检查完成");
    assert.equal(await progress.getAttribute("value"), await progress.getAttribute("max"));
    const notice = panel.getByRole("region", { name: "异常提醒" });
    const items = notice.getByRole("region", { name: "提醒书目" });
    const pick = title => items.getByRole("checkbox", { name: "选择《" + title + "》" });
    const find = title => items.getByRole("button", { name: "定位《" + title + "》" });
    await panel.getByRole("button", { name: "异常提醒", exact: true }).click();
    await notice.getByRole("button", { name: /8 本异常/ }).click();
    await notice.getByRole("button", { name: "标为已读" }).click();
    await notice.getByText("暂无未读提醒").waitFor();
    await notice.getByRole("button", { name: "待处理（8 本）" }).click();
    await notice.getByRole("button", { name: /8 本待处理/ }).click();
    assert.ok(await pick("Repair mismatch").isDisabled());
    assert.ok(await pick("Batch Detached").isDisabled());
    await pick("Batch Delta").check();
    await find("Batch Delta").click();
    const located = page.locator('[data-located="true"]');
    assert.ok(await located.evaluate(el => el === document.activeElement &&
      el.innerText.includes("Batch Delta") && el.getBoundingClientRect().top >= 0));
    await manage.click();
    await located.getByRole("button", { name: "返回异常提醒" }).click();
    assert.ok(await items.evaluate(el => el === document.activeElement));
    assert.ok(await pick("Batch Delta").isChecked());
    await pick("Batch Epsilon").check();
    await items.getByRole("button", { name: "修复所选并复查（2）" }).click();
    await done("批量修复完成 · 2 / 2");
    await items.getByText("处理失败", { exact: true }).waitFor();
    await items.getByText("待处理 7 本 · 已解决 1 本").waitFor();
    assert.ok(await pick("Batch Delta").isDisabled());
    assert.ok(await pick("Batch Epsilon").isEnabled());
    await pick("Batch Epsilon").check();
    await items.getByRole("button", { name: "修复所选并复查（1）" }).click();
    await done("批量修复完成 · 1 / 1");
    await items.getByText("待处理 6 本 · 已解决 2 本").waitFor();
    assert.ok(await pick("Batch Epsilon").isDisabled());
    await items.getByRole("button", { name: "仅复查未解决项" }).click();
    await done("提醒复查完成 · 6 / 6");
    assert.ok(await pick("Batch Untouched").isEnabled());
    await page.reload();
    await page.getByRole("button", {name:/异常提醒.*6 本待处理/}).click();
    const outstanding = notice.getByRole("button", { name: "待处理（6 本）" });
    await outstanding.waitFor();
    assert(await outstanding.isDisabled(), "Pending books should open directly from shelf");
    await notice.getByRole("button", { name: /6 本待处理/ }).click();
    await items.getByText("待处理 6 本 · 已解决 2 本").waitFor();
    await panel.getByRole("button", { name: "异常提醒", exact: true }).click();
    await page.getByRole("button", { name: "Batch Epsilon", exact: true }).click();
    await page.locator(".editorial-prose").getByText("p.13", { exact: true }).click();
    await checkBridge();
    await page.locator('[data-qa-phrase="' + bridge + '"]').click();
    await checkBridge();
    console.log("Notice locate, partial repair, retry, recheck, persistence and citation jumps OK");
    await page.goto(url);
    await manage.click();
    await panel.getByRole("button", { name: "重新检查全库" }).click();
    await done("全库检查完成");
    await select("pdf_changed");
    assert.ok(await checkbox("Repair mismatch").isDisabled());
    await select("pdf_missing");
    assert.ok(await checkbox("Batch Detached").isDisabled());
    await select("corrupt");
    await checkbox("Batch Untouched").check();
    await select("missing");
    await panel.getByRole("button", { name: "全选当前可修复项" }).click();
    await panel.getByRole("button", { name: "修复已选（3）" }).click();
    await done("批量修复中 · 1 / 3");
    assert.equal(await progress.getAttribute("value"), "1");
    await page.reload();
    await manage.click();
    await panel.getByRole("button", { name: "查看结果" }).click();
    await done("批量修复完成 · 3 / 3");
    await select("failed");
    assert.equal(await panel.getByRole("listitem").count(), 2);
    await panel.getByRole("button", { name: "重试《Batch Beta》" }).click();
    await done("重试完成 · 1 / 1");
    const firstRetry = await panel.getByRole("status").getAttribute("data-run-id");
    await panel.getByRole("button", { name: "重试全部失败项（1）" }).click();
    await panel.locator('[data-run-id]:not([data-run-id="' + firstRetry + '"])').waitFor();
    await done("重试完成 · 1 / 1");
    await panel.getByText("已修复", { exact: true }).nth(2).waitFor();
    assert.equal(await panel.getByText("已修复", { exact: true }).count(), 3);
    await panel.getByRole("button", { name: "重新检查全库" }).click();
    await done("全库检查完成");
    await select("eligible");
    assert.equal(await panel.getByRole("listitem").count(), 1);
    assert.ok(await checkbox("Batch Untouched").isEnabled());
    await page.getByRole("button", { name: "Batch Beta", exact: true }).click();
    await page.locator(".editorial-prose").getByText("p.13", { exact: true }).click();
    await checkBridge();
    await page.locator('[data-qa-phrase="' + bridge + '"]').click();
    await checkBridge();
    console.log("Batch filters, progress, reload, retries and citation jumps hits OK");
    assert.deepEqual(forbidden, []);
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
}
run().catch(e => { console.error(e); process.exitCode = 1; });
