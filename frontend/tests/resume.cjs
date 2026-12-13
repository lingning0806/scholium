const assert = require("node:assert/strict");
const path = require("node:path");
const fs = require("node:fs");
const {chromium} = require("playwright");
const [url, mode, stage, out] = process.argv.slice(2);
const bar = mode === "scrollbar" || stage === "welcome";
const studyNote = "待核查 · 两只钟的适用条件";
const note = "续读核对 · 第二页的来客";
const draft = "未发送的判断问题";
const sizes = [{width:817,height:719},{width:1463,height:737}];

async function run() {
  const browser = await chromium.launch({executablePath:process.env.CHROMIUM_PATH,
    ...(bar ? {ignoreDefaultArgs:["--hide-scrollbars"]} : {})});
  if (stage === "welcome") {
    try { await require("./welcome.cjs")(browser,url,out); }
    finally { await browser.close(); }
    return;
  }
  const page = await browser.newPage({viewport:sizes[1],deviceScaleFactor:1.75});
  page.setDefaultTimeout(9000);
  const errors = [], writes = [];
  page.on("pageerror", e=>errors.push(e.message));
  page.on("request", req=>{
    if (req.method()==="PATCH" && req.url().endsWith("/reading-state")) writes.push(req.postDataJSON().last_page);
    if (/qa\/stream|prelude\/generate/.test(req.url())) errors.push("unexpected model");
  });
  await page.route("**/*", r=>r.request().url().startsWith(url) ? r.continue() : r.abort());
  const btn = name=>page.getByRole("button",{name,exact:true});
  const field = page.getByLabel("跳转页码");
  const row = page.locator('[id^="library-book-"]').filter({hasText:"两只钟 · 星注试读"});
  const body = page.locator('[data-page-num="2"]');
  const shot = label=>page.screenshot({path:path.join(out,stage+"-"+label+".png"),scale:"css"});
  const shelf = async n=>{
    await btn("书架").click();
    await row.getByText(new RegExp("上次阅读 p\\."+n)).waitFor();
  };
  async function check(n, label, notes=true) {
    const target = page.locator('[data-page-num="'+n+'"]');
    await target.locator("canvas[data-tone]").waitFor();
    await target.locator(".textLayer span").filter({hasText:n===2?"明天的来客":"正午的钟表铺"}).first().waitFor();
    if (!label.startsWith("immersive-")) await page.waitForFunction(n=>document.querySelector('[aria-label="跳转页码"]')?.placeholder===String(n), n);
    await page.waitForTimeout(550);
    const stats = await target.evaluate(el=>{
      const pane=el.parentElement, bounds=pane.getBoundingClientRect();
      const r=el.querySelector("canvas[data-tone]").getBoundingClientRect();
      return {offset:pane.scrollTop, bar:pane.offsetWidth-pane.clientWidth, width:r.width,
        coverage:Math.round(100*(Math.min(bounds.bottom,r.bottom)-Math.max(bounds.top,r.top))/Math.min(r.height,bounds.height)),
        page:document.querySelector('[aria-label="跳转页码"]')?.placeholder ?? document.querySelector("header .ml-auto").textContent.split("/")[0].trim()};
    });
    console.log(label, stats, "writes",writes);
    assert.equal(stats.page,String(n));
    assert(stats.coverage>=80 && stats.width>250);
    if (bar) assert(stats.bar>0);
    if (notes) {
      assert(await page.getByText("第 "+n+" 页笔记",{exact:true}).isVisible());
      assert.equal(await page.getByText(note,{exact:true}).isVisible(),n===2);
    }
    await shot(label);
  }
  try {
    await page.goto(url);
    console.log(browser.version(), mode, stage);
    if (bar) await page.addStyleTag({content:"main > div.overflow-auto::-webkit-scrollbar { width: 16px; height: 16px }"});
    const manifest = path.join(out,"shelf.json");
    const books = async()=> (await (await page.request.get(url+"api/v1/books")).json()).map(b=>[b.book_id,b.last_page]);
    const trial=await page.locator('meta[name="scholium-trial"]').count();
    if (stage==="missing-plugin") {
      assert(trial);
      await page.setViewportSize({width:975,height:514});
      const calls=[];
      page.on("request",r=>{if(r.url().endsWith("/refine"))calls.push(r.url());});
      await btn("继续阅读").click();
      await body.locator("canvas[data-tone]").waitFor();
      await btn("笔记与 OCR").click();
      await btn("查看已有识别与校订").click();
      const response=page.waitForResponse(r=>r.url().endsWith("/system/ocr/refiners"));
      await btn("裁片精读").click();
      assert.deepEqual(await (await response).json(),{refiners:[]});
      await page.getByText("未配置可选本地裁片精读插件").waitFor();
      const retry=btn("重新检测精读插件");
      await retry.scrollIntoViewIfNeeded();
      const pos=await retry.boundingBox();
      assert(await retry.evaluate(el=>{
        const r=el.getBoundingClientRect(), doc=document.documentElement;
        return doc.scrollWidth<=doc.clientWidth && r.top>=0 && r.bottom<=innerHeight &&
          el.contains(document.elementFromPoint(r.left+r.width/2,r.top+r.height/2));
      }));
      await shot("notice");
      await page.mouse.click(pos.x+pos.width/2,pos.y+pos.height/2);
      await page.getByText("未配置可选本地裁片精读插件").waitFor();
      assert.equal(await btn("生成精读候选").count(),0);
      await btn("收起精读").click();
      await btn("逐行校订").click();
      await page.getByLabel("校订第 1 行").fill("合成校订");
      await btn("确认已核对整页并保存").click();
      await page.getByText("合成校订",{exact:true}).first().waitFor();
      await btn("识别版本").click();
      await page.locator("summary").filter({hasText:"tesseract"}).click();
      await btn("采用此版本").click();
      await page.getByText("两只钟合成转写",{exact:true}).first().waitFor();
      assert.deepEqual(calls,[]);
      assert.deepEqual(errors,[]);
      return;
    }
    if (stage==="initial") {
      await page.getByText("第一次用星注？").waitFor();
      if (trial) await page.getByText(/临时书架仅供样本/).waitFor();
      assert(!await page.getByLabel("本地 PDF 路径").isVisible());
      await shot("welcome");
      await btn("试读《两只钟》").click();
      // Simulate slow decoding on the citation page, independently of network delays.
      await page.evaluate(()=>{
        const send=Worker.prototype.postMessage;
        Worker.prototype.postMessage=function(msg,...rest) {
          if (msg.action==="GetTextContent" && msg.data?.pageIndex===1) {
            window.slowLayer=true;
            setTimeout(()=>send.call(this,msg,...rest),2300);
          } else send.call(this,msg,...rest);
        };
        window.releaseLayer=()=>{ Worker.prototype.postMessage=send; };
      });
      await page.locator('article [data-inline-page="2"]').first().click();
      const mark=body.locator("[data-citation-fragment]").first();
      await page.waitForFunction(()=>window.slowLayer);
      await page.waitForTimeout(1800);
      console.log("before text layer",await field.getAttribute("placeholder"),writes);
      await shot("before-text");
      assert(!writes.includes(1),"wrong progress while waiting for the text layer");
      assert.equal(await field.getAttribute("placeholder"),"2");
      assert(await body.locator("canvas[data-tone]").evaluate(el=>{
        const pane=el.closest("[data-page-num]").parentElement.getBoundingClientRect();
        const r=el.getBoundingClientRect();
        return Math.min(pane.bottom,r.bottom)-Math.max(pane.top,r.top)>.8*Math.min(pane.height,r.height);
      }));
      await page.evaluate(()=>window.releaseLayer());
      await mark.waitFor();
      await check(2,"citation",false);
      const qa=page.locator(".qa-input");
      await qa.fill(draft);
      await page.keyboard.press("F8");
      await btn("退出沉浸 · Esc").waitFor();
      assert(!await qa.isVisible());
      await page.keyboard.press("Escape");
      await mark.waitFor();
      assert.equal(await qa.inputValue(),draft);
      await check(2,"focus-return",false);
      if (trial) {
        await btn("伴读设置").click();
        assert.equal(await btn("连接设置").count(),0);
        assert(await page.getByLabel("本次模型",{exact:true}).isDisabled());
        await btn("伴读设置").click();
        await btn("模型怎么选").click();
        await page.getByText(/只可查看其他模型的用途/).waitFor();
        await btn("关闭模型怎么选").click();
        assert.equal(await qa.inputValue(),draft);
      }
      const sentence=body.locator(".textLayer span").filter({hasText:"不知道来客"}).first();
      await sentence.hover();
      // Use a range only to measure glyphs. Chromium makes the selection by mouse.
      const glyphs=await sentence.evaluate(el=>{
        const text=el.firstChild, start=text.data.indexOf("知道");
        const range=document.createRange();
        range.setStart(text,start);
        range.setEnd(text,start+2);
        const r=range.getBoundingClientRect();
        return {left:r.left+2,right:r.right-2,y:r.top+r.height/2};
      });
      await page.mouse.move(glyphs.left,glyphs.y);
      await page.mouse.down();
      await page.mouse.move(glyphs.right,glyphs.y,{steps:12});
      await page.mouse.up();
      assert.equal(await page.evaluate(()=>getSelection().toString()),"知道");
      await page.locator("[data-quick-definition]").filter({hasText:"知识"}).waitFor();
      await shot("definition");
      await btn("翻译").click();
      const study=page.getByRole("dialog",{name:"研读工具"});
      await study.getByText(/离线模拟只核对选段/).waitFor();
      await btn("模拟翻译请求").click();
      await study.getByText(/模拟请求已完成/).waitFor();
      await btn("带入笔记").click();
      await study.getByLabel("笔记类型").selectOption("待核查");
      await study.getByLabel("我的判断").fill(studyNote);
      await btn("保存到本书").click();
      await study.getByText(studyNote,{exact:true}).waitFor();
      const query=study.getByLabel("检索笔记");
      await query.fill("没有这条合成笔记");
      await study.getByText(/暂无匹配记录/).waitFor();
      assert.equal(await study.getByText(studyNote,{exact:true}).count(),0);
      await query.fill("适用条件");
      await study.getByText(studyNote,{exact:true}).waitFor();
      assert.equal(await study.locator("article").count(),1);
      await shot("notebook");
      await btn("回到正文").click();
      await btn("术语速查").click();
      await btn("个人词库 · 0").click();
      await page.getByLabel("词目或译名").fill("续读测试词");
      await page.getByLabel("原词和别名").fill("clock-test");
      await page.getByLabel("个人释义").fill("独立迁移的词义");
      await btn("新增词条").click();
      const exported=page.waitForEvent("download");
      await btn("导出 JSON").click();
      await (await exported).saveAs("terms.json");
      await btn("笔记与 OCR").click();
      assert(!await page.getByLabel("OCR 引擎").isVisible());
      const editor = page.getByPlaceholder(/记录本页疑问/);
      await editor.fill(note);
      await btn("文字层有误？展开本地识别").click();
      await page.getByText("第 2 页 · 本地识别").waitFor();
      await btn("收起本地识别").click();
      assert.equal(await editor.inputValue(),note);
      await btn("保存页批注").click();
      await page.getByText(note,{exact:true}).waitFor();
      await shelf(2);
      fs.writeFileSync(manifest,JSON.stringify(await books()));
    } else {
      assert.deepEqual(await books(),JSON.parse(fs.readFileSync(manifest)));
      await row.getByText(/上次阅读 p\.2/).waitFor();
    }
    if (stage === "migrated") {
      await row.getByText("原 PDF 路径暂不可见").waitFor();
      await btn("导入 PDF").click();
      const pick = page.waitForEvent("filechooser");
      await btn("选择 PDF").click();
      await (await pick).setFiles(path.resolve("same-edition.pdf"));
      await btn("导入并开书").click();
      await page.locator('article [data-inline-page="2"]').first().waitFor();
      await btn("书架").click();
      await row.getByText(/上次阅读 p\.2/).waitFor();
      assert.equal(await page.locator('[id^="library-book-"]').count(),1);
      await btn("继续阅读").click();
      await check(2,"reconnected");
      await btn("全书笔记").click();
      const notebook=page.getByRole("dialog",{name:"研读工具"});
      await notebook.getByText(studyNote,{exact:true}).waitFor();
      const downloaded=page.waitForEvent("download");
      await btn("导出全书笔记 Markdown").click();
      const md=fs.readFileSync(await (await downloaded).path(),"utf8");
      assert(md.includes(studyNote) && md.includes("PDF p.2") && md.includes("知道"));
      assert(!md.includes("source.pdf") && !md.includes("same-edition.pdf"));
      // This synthetic note has no paths. Check for Windows, UNC, POSIX and file URLs.
      assert.doesNotMatch(md, /file:\/+|[a-z]:[\\/]|\\\\[^\\\s]+\\|(?:^|[\s(\x60"'：])\/(?!\/)[^\s/]+\/\S/imu);
      await btn("回到正文").click();
      console.log("Study notes: selected text, mock translation, restored and exported");
      await btn("术语速查").click();
      await btn("个人词库 · 0").click();
      const upload=page.getByLabel("导入个人词库");
      await upload.setInputFiles(path.resolve("terms.json"));
      await page.getByText(/导入 1 条/).waitFor();
      await upload.setInputFiles(path.resolve("terms.json"));
      await page.getByText(/跳过重复 1 条/).waitFor();
      await btn("返回查词").click();
      await page.getByLabel("检索术语",{exact:true}).fill("clock-test");
      await page.getByText("独立迁移的词义",{exact:true}).waitFor();
      await shot("dictionary");
      await btn("笔记与 OCR").click();
      console.log("personal terms: separate JSON, fresh profile, duplicate skipped");
      await shelf(2);
      assert(!writes.includes(1));
      assert.deepEqual(errors,[]);
      return;
    }
    for (const size of sizes) {
      const w=size.width;
      await page.setViewportSize(size);
      writes.length=0;
      // Gate release on the assertions, even when cold startup or scheduling exceeds 450 ms.
      let held=0, release;
      const gate=new Promise(resolve=>{release=resolve;});
      const requested=page.waitForRequest(r=>r.url().includes("/pdf?"));
      await page.route("**/pdf?*",async route=>{
        const start=Date.now();
        await Promise.all([gate,new Promise(resolve=>setTimeout(resolve,2100))]);
        held=Date.now()-start;
        await route.fallback();
      },{times:1});
      try {
        await btn("继续阅读").click();
        await requested;
        await page.getByText(/正在流式载入/).waitFor();
        await page.waitForTimeout(1650);
        assert.equal(await field.getAttribute("placeholder"),"2");
        assert(await page.getByText(note,{exact:true}).isVisible());
        assert(!held && !writes.includes(1));
      } finally {
        release();
      }
      await check(2,"resume-"+w);
      assert(await page.locator("header").evaluate(el=>el.scrollWidth<=el.clientWidth && el.clientHeight<55));
      assert(await page.getByText(studyNote,{exact:true}).isVisible());
      assert(held>1500);
      console.log("held",held);
      await page.keyboard.press("F8");
      await btn("退出沉浸 · Esc").waitFor();
      // At the end of a short book the pane can show the bottom of p.1.
      // Let the resize, PDF redraw and progress debounce finish *before* Esc.
      await page.waitForTimeout(2400);
      await shot("immersive-"+w);
      const position = await page.locator("header").innerText();
      console.log("immersive-"+w,position.replace(/\s+/g," "),writes);
      assert.match(position,/2\s*\/\s*2/);
      assert(!writes.includes(1),JSON.stringify(writes));
      await check(2,"immersive-"+w,false);
      await page.keyboard.press("Escape");
      await check(2,"exit-"+w);
      await shelf(2);
      assert(!writes.includes(1));
      assert.equal((await books())[0][1],2);
      await btn("导读台").click();
      await btn("精读台").click();
      await check(2,"prelude-"+w);
      const box=await body.boundingBox();
      await page.mouse.move(box.x+150,300);
      await page.mouse.wheel(0,-2400);
      await check(1,"up-"+w);
      await shelf(1);
      await btn("开始阅读").click();
      await check(1,"first-"+w);
      await page.mouse.move(box.x+150,300);
      await page.mouse.wheel(0,2400);
      await check(2,"down-"+w);
      await shelf(2);
      writes.length=0;
      await btn("继续阅读").click();
      await check(2,"after-scroll-"+w);
      await shelf(2);
      assert(!writes.includes(1));
    }
    if (stage === "restart") {
      await row.getByRole("button",{name:/管理《/}).click();
      await row.getByText(/同版 PDF 和个人词库 JSON/).waitFor();
      await page.route("**/export-pack", r=>r.fulfill({status:409,json:{detail:"书包正在写入，请重试"}}),{times:1});
      await btn("导出书包备份").click();
      await row.getByRole("alert").filter({hasText:"书包正在写入"}).waitFor();
      assert.equal(page.url(),url);
      const pending=page.waitForEvent("download");
      await btn("导出书包备份").click();
      const file=await pending;
      assert(file.suggestedFilename().endsWith(".bookpack.zip"));
      await file.saveAs("backup.zip");
      assert.equal(await row.getByRole("alert").count(),0);
    }
    assert.deepEqual(errors,[]);
  } catch(e) {
    await shot("failure");
    console.error((await page.locator("body").innerText()).slice(-380),writes);
    throw e;
  } finally { await browser.close(); }
}
run().catch(e=>{console.error(e);process.exitCode=1});
