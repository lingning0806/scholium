const {chromium} = require("playwright");
const assert = require("node:assert/strict");
const path = require("node:path");
const [, , api, outDir, native, scan, bad, wrong, folder] = process.argv;

async function run() {
  const vite = await import("vite");
  const options = {envFile:false, logLevel:"error", build:{outDir}};
  await vite.build(options);
  const proxy = await vite.preview({...options, preview:{
    host:"127.0.0.1",port:0,open:false,proxy:{"/api":{target:api,changeOrigin:true}},
  }});
  const url = "http://127.0.0.1:" + proxy.httpServer.address().port + "/";
  const browser = await chromium.launch({executablePath:process.env.CHROMIUM_PATH,ignoreDefaultArgs:["--hide-scrollbars"]});
  const page = await browser.newPage({viewport:{width:1092,height:614},deviceScaleFactor:1.25});
  page.setDefaultTimeout(8500);
  const errors=[], uploads=[], models=[];
  page.on("pageerror",e=>{console.error("Page error",e.name,e.message,e.stack); errors.push(e.message);});
  page.on("request",request=>{
    if (request.url().includes("/import-file?")) uploads.push(request);
    if (/prelude\/generate|qa\/stream/.test(request.url())) models.push(request.url());
    assert(request.url().startsWith(url) || request.url().startsWith("blob:"));
  });
  const button = name=>page.getByRole("button",{name,exact:true});
  const shot = async name=>{
    if (process.env.IMPORT_SHOTS) await page.screenshot({path:path.join(process.env.IMPORT_SHOTS,name+".png"),scale:"css"});
  };
  async function pick(file, key) {
    const ready = page.waitForEvent("filechooser");
    if (key) await page.keyboard.press(key);
    else await button("选择 PDF").click();
    const chooser = await ready;
    assert(!chooser.isMultiple());
    await chooser.setFiles(file);
  }
  const cdp = await page.context().newCDPSession(page);
  async function drop(files) {
    const data = {items:[],files,dragOperationsMask:1};
    for (const type of ["dragEnter","dragOver","drop"]) {
      await cdp.send("Input.dispatchDragEvent",{type,x:360,y:365,data});
      if (type==="dragOver") await page.getByText("松开鼠标，选中一本 PDF").waitFor();
    }
  }
  async function open(enter=false) {
    const response = page.waitForResponse(r=>r.url().includes("/import-file?"));
    if (enter) {
      await page.waitForFunction(()=>document.activeElement.textContent==="导入并开书");
      await page.keyboard.press("Enter");
    } else await button("导入并开书").click();
    const result = await response;
    assert.equal(result.status(),200);
    const list = await page.request.get(url+"api/v1/books");
    return list.json();
  }
  try {
    await page.goto(url);
    await page.getByText("书架尚空").waitFor();
    await page.getByText("第一次用星注？").waitFor();
    assert(!await page.getByLabel("本地 PDF 路径").isVisible());
    assert(!await page.evaluate(()=>performance.getEntriesByType("resource").some(e=>/ReaderWorkbench|pdf\.worker/.test(e.name))));
    await button("用路径打开（不复制）").click();
    await page.getByLabel("本地 PDF 路径").fill("only a test");
    await button("收起路径").click();
    assert.equal(uploads.length,0);
    await shot("01-empty");
    await pick(native);
    await page.getByText(path.basename(native),{exact:true}).waitFor();
    await button("取消选择").click();
    await pick(native,"Control+o");
    await page.getByText(path.basename(native),{exact:true}).waitFor();
    assert.equal(uploads.length,0);
    await shot("02-picker");
    const [book] = await open(true);
    assert.equal(book.title,path.parse(native).name);
    await button("从第 1 页开始").click();
    const passage=page.locator(".textLayer span").filter({hasText:"reason reliable"}).first();
    await passage.waitFor();
    const tools=page.getByRole("dialog",{name:"研读工具"});
    const toolButton=name=>tools.getByRole("button",{name,exact:true});
    await button("脚注与尾注").click();
    await tools.getByText(/Compare the second clock/).waitFor();
    await tools.getByRole("button",{name:/链接 1.*PDF p.2/}).click();
    await tools.locator('canvas[aria-label="预览 PDF 第 2 页"]').waitFor();
    await tools.getByText(/正在载入原页/).waitFor({state:"hidden"});
    await shot("footnote");
    await toolButton("回到正文").click();
    assert.equal(await page.getByLabel("跳转页码").getAttribute("placeholder"),"1");
    await passage.hover();
    await passage.evaluate(el=>{
      const r=document.createRange();
      r.selectNodeContents(el);
      window.getSelection().removeAllRanges();
      window.getSelection().addRange(r);
      el.dispatchEvent(new MouseEvent("mouseup",{bubbles:true}));
    });
    await button("翻译").click();
    await tools.locator("summary").filter({hasText:"可用译名"}).click();
    await tools.getByLabel(/reason → 理由/).check();
    const guide=page.getByRole("dialog",{name:"模型怎么选"});
    const compare=guide.getByLabel("比较模型用途");
    const modelPosts=[];
    page.on("request",r=>{
      if (r.method()==="POST" && /\/(translate|ai\/config|ai\/test|qa\/stream|prelude\/generate)$/.test(r.url())) modelPosts.push(r.url());
    });
    await toolButton("模型怎么选").click();
    await guide.getByText(/短句可先试本机多语模型/).waitFor();
    await compare.selectOption(JSON.stringify(["gemini","gemini-4-hydrogen"]));
    await guide.getByText(/尚未配置 Gemini 密钥/).waitFor();
    assert.equal(await guide.getByRole("button",{name:/选作/}).count(),0);
    await page.keyboard.press("Escape");
    assert(await tools.isVisible());
    assert(await tools.getByLabel(/reason → 理由/).isChecked());
    assert.deepEqual(modelPosts,[]);
    const request=page.waitForRequest(r=>r.url().endsWith("/translate"));
    await toolButton("模拟翻译请求").click();
    assert.deepEqual((await request).postDataJSON().terms,[{original:"reason",preferred:"理由"}]);
    await tools.getByText(/模拟请求已完成/).waitFor();
    await shot("translate");
    await toolButton("带入笔记").click();
    await tools.getByLabel("笔记类型").selectOption("假说");
    await tools.getByLabel("原书定位").fill("卷一 §7");
    await tools.getByLabel("我的判断").fill("待核查的理由");
    await toolButton("保存到本书").click();
    await toolButton("编辑笔记").click();
    await tools.getByLabel("修订笔记").fill("已修订的依据");
    await toolButton("保存修改").click();
    await tools.getByText("已修订的依据",{exact:true}).waitFor();
    const download=page.waitForEvent("download");
    await toolButton("导出全书笔记 Markdown").click();
    const md=require("node:fs").readFileSync(await (await download).path(),"utf8");
    for (const s of ["假说","PDF p.1","A51","卷一 §7","已修订的依据","reason reliable",book.source_abs_path.split("/").at(-2)])
      assert(md.includes(s),s);
    assert(!md.includes(book.source_abs_path));
    await shot("notes");
    await toolButton("回到正文").click();
    await button("导读台").click();
    await button("模型怎么选").click();
    await guide.getByText(/专著会分多次处理/).waitFor();
    await button("关闭模型怎么选").click();
    await button("在精读台设置 AI 连接").click();
    await button("暂不连接，继续阅读").click();
    assert.equal(modelPosts.length,1);
    console.log("Translation & guide advice: mock lock, no config saves, terms preserved OK");
    console.log("Native footnote + link preview, no page drift, term consent, offline request, note edit/export and skip AI OK");
    await button("书架").click();
    await button("导入 PDF").waitFor();
    await drop([native,scan]);
    await page.getByText(/一次选择一本/).waitFor();
    await drop([wrong]);
    await page.getByText(/扩展名/).waitFor();
    assert.equal(uploads.length,1);
    await drop([bad]);
    await button("导入并开书").click();
    await page.getByText(/文件内容不是 PDF/).waitFor();
    await button("取消选择").click();
    await button("收起导入").click();
    await drop([scan]);
    await page.getByText(path.basename(scan),{exact:true}).waitFor();
    await button("导入选项").click();
    await page.getByLabel("自定义书名").fill("夜读 · 测试 #1");
    await shot("03-drop");
    const second=(await open()).find(b=>b.book_id!==book.book_id);
    assert.equal(second.title,"夜读 · 测试 #1");
    assert.equal(second.has_text_layer,false);
    await page.locator('[data-page-num="1"] canvas[data-tone]').waitFor();
    await button("写笔记").click();
    await page.getByPlaceholder(/记录本页疑问/).fill("保留该笔记");
    await button("保存页批注").click();
    await page.getByText("保留该笔记",{exact:true}).waitFor();
    await button("书架").click();
    await button("导入 PDF").waitFor();
    await drop([scan]);
    assert.deepEqual((await open()).map(b=>b.book_id).sort(),[book.book_id,second.book_id].sort());
    await page.getByText("保留该笔记",{exact:true}).waitFor();
    await button("书架").click();
    await page.reload();
    await button("管理《夜读 · 测试 #1》").click();
    await page.getByText(/书库副本/).waitFor();
    assert.equal(await page.locator('[id^="library-book-"]').count(),2);
    assert.equal(uploads.length,4);
    assert.equal(decodeURIComponent(uploads[0].headers()["x-pdf-name"]),path.basename(native));
    await button("导入 PDF").click();
    const dialog = page.getByRole("dialog");
    const folderPick = async () => {
      const event = page.waitForEvent("filechooser");
      await button("选择文件夹").click();
      await (await event).setFiles(folder);
      await dialog.waitFor();
    };
    await folderPick();
    await page.keyboard.press("Escape");
    await dialog.waitFor({state:"hidden"});
    await folderPick();
    assert.equal(await dialog.getByRole("checkbox",{name:/\.pdf$/i}).count(),4);
    assert(!/03.txt|第二册/.test(await dialog.innerText()));
    await page.getByLabel(/包含子文件夹/).check();
    await page.getByLabel(/全选/).uncheck();
    assert(await button("导入所选").isDisabled());
    await page.getByLabel(/全选/).check();
    await page.getByLabel("04.pdf").uncheck();
    await shot("04-folder");
    assert.equal(uploads.length,4);
    let release;
    const hold = new Promise(resolve=>{release=resolve;});
    await page.route("**/import-file?*",async route=>{await hold; await route.continue();},{times:1});
    const first = page.waitForRequest(r=>r.url().includes("import-file?"));
    await button("导入所选").click();
    await first;
    await button("当前文件完成后暂停").click();
    await page.keyboard.press("Escape");
    assert(await dialog.isVisible());
    release();
    await dialog.getByText(/已暂停 · 新增 0 · 复用 1 · 失败 0 · 待处理 3/).waitFor();
    await button("继续导入").click();
    await dialog.getByText(/处理完成 · 新增 2 · 复用 1 · 失败 1/).waitFor();
    await shot("05-results");
    await button("重试失败项").click();
    await dialog.getByText(/文件内容不是 PDF/).waitFor();
    await button("返回书架").click();
    assert.deepEqual(uploads.slice(4).map(r=>decodeURIComponent(r.headers()["x-pdf-name"])),
      ["01.pdf","02.pdf","05.PDF","05.PDF","02.pdf"]);
    await page.getByText("4 本",{exact:true}).waitFor();
    await button("管理《夜读 · 测试 #1》").click();
    let releasePdf;
    const delayed = new Promise(resolve=>{releasePdf=resolve;});
    const pendingPdf = page.waitForRequest(r=>r.url().includes("/pdf?"));
    await page.route("**/pdf?*",async route=>{await delayed; await route.continue();},{times:1});
    await page.locator("#library-book-"+second.book_id).getByRole("button",{name:/开始阅读|继续阅读/}).click();
    await page.getByText("保留该笔记",{exact:true}).waitFor();
    await pendingPdf;
    console.log("Folder picker: cancel, subfolders, checkboxes, pause/resume, corrupt PDF, selective retry, same-name distinct books, duplicates and notes OK");
    await button("书架").click();
    releasePdf();
    await button("导入 PDF").click();
    await page.route("**/prelude",async route=>{
      const response=await route.fetch(), data=await response.json();
      data.reading_map_md+="\n\n![插图](https://example.invalid/sample.png) [DOI](https://doi.org/10.0000/sample)";
      await route.fulfill({response,json:data});
    },{times:1});
    await button("试读《两只钟》").click();
    await page.getByText(/未加载图片/).waitFor();
    assert.equal(await page.locator("article img").count(),0);
    assert.equal(await page.getByRole("link",{name:"DOI"}).getAttribute("href"),"https://doi.org/10.0000/sample");
    const quote = page.locator('article [data-inline-page="2"]').first();
    await quote.waitFor();
    await shot("06-guide");
    await quote.click();
    const highlight = page.locator('[data-page-num="2"] [data-citation-fragment]').first();
    await highlight.waitFor();
    const qa = page.locator(".qa-input");
    await page.waitForFunction(() => {
      const r=document.querySelector('[data-page-num="2"] [data-citation-fragment]')?.getBoundingClientRect();
      return r && r.top < innerHeight * .75 && r.top > 60;
    });
    await qa.fill("请保留我的问题");
    const span = page.locator('[data-page-num="2"] .textLayer span').filter({hasText:"不知道来客"}).first();
    async function word(text) {
      await span.hover();
      await span.evaluate((el,word)=>{
        const range = document.createRange(), start = el.firstChild.data.indexOf(word);
        range.setStart(el.firstChild,start);
        range.setEnd(el.firstChild,start+word.length);
        window.getSelection().removeAllRanges();
        window.getSelection().addRange(range);
        el.dispatchEvent(new MouseEvent("mouseup",{bubbles:true}));
      },text);
    }
    await word("来客");
    await button("追问此段").click();
    await page.getByLabel("阅读方式",{exact:true}).selectOption("research");
    await page.getByRole("button",{name:"模型怎么选",exact:true}).click();
    await guide.getByText(/检验假说或比较解释/).waitFor();
    await compare.selectOption(JSON.stringify(["ollama","qwen2.5:14b"]));
    await guide.getByText(/本机地址。请确认/).waitFor();
    await shot("qa-help");
    await button("关闭模型怎么选").click();
    assert.equal(await qa.inputValue(),"请保留我的问题");
    await page.getByLabel("阅读方式",{exact:true}).selectOption("auto");
    await word("知道");
    const card=page.locator("[data-quick-definition]");
    await card.waitFor();
    assert.match(await card.innerText(),/知识/);
    assert(await card.evaluate(el=>el.getBoundingClientRect().top>=0 && el.getBoundingClientRect().bottom<innerHeight));
    await shot("08-card");
    await card.click();
    const query=page.getByLabel("检索术语",{exact:true});
    assert.equal(await query.inputValue(),"知道");
    await button("查本书用例").click();
    await page.getByRole("button",{name:/p.2 · 原生文字/}).first().waitFor();
    const dict = page.getByRole("region",{name:"离线词典"});
    for(const [w,zh] of [["Anschauungen","直观"],["sensibilite","感性"],["λόγος","逻各斯"],["virtus","德性"],["´unknown´","暂未收录"],["Verstand","知性"]]) {
      await query.fill(w);
      assert((await dict.innerText()).includes(zh),w);
    }
    await query.fill("reason");
    await shot("09-multiple");
    await button("查本机挂载词库").click();
    await dict.getByText("本地测试词义").waitFor();
    await button("个人词库 · 0").click();
    await page.getByLabel("词目或译名").fill("理由示例");
    await page.getByLabel("个人释义").fill("测试专用释义");
    await button("新增词条").click();
    await page.getByLabel("导入个人词库").setInputFiles({name:"bad.json",mimeType:"application/json",buffer:Buffer.from("[{}]")});
    await dict.getByText(/无法导入/).waitFor();
    await page.getByLabel("导入个人词库").setInputFiles({name:"local.json",mimeType:"application/json",buffer:Buffer.from(JSON.stringify([{zh:"虚构测试术语", forms:["term1"],gloss:"注意上下文"}]))});
    await dict.getByText(/导入 1 条/).waitFor();
    await button("返回查词").click();
    await query.fill("reason");
    assert.match(await dict.locator("article").first().innerText(),/理由示例/);
    assert.equal(await dict.locator("article").count(),3);
    await button("语境问答").click();
    assert.equal(await qa.inputValue(),"请保留我的问题");
    await page.getByText("“来客”",{exact:true}).waitFor();
    console.log("Instant multi-lingual lookup, source, book, personal JSON, ambiguity & preserved QA selection OK");
    const divider = page.getByRole("separator",{name:"伴读宽度"});
    await divider.press("ArrowLeft");
    assert.equal(await divider.getAttribute("aria-valuenow"),"412");
    const box = await divider.boundingBox();
    await page.mouse.move(box.x+2,box.y+80);
    await page.mouse.down();
    await page.mouse.move(box.x-38,box.y+80,{steps:4});
    await page.mouse.up();
    assert.equal(await divider.getAttribute("aria-valuenow"),"452");
    await button("沉浸阅读").click();
    await button("退出沉浸 · Esc").waitFor();
    assert(!await qa.isVisible());
    await highlight.waitFor();
    await page.waitForTimeout(350);
    await shot("07-focus");
    await page.keyboard.press("Escape");
    assert.equal(await qa.inputValue(),"请保留我的问题");
    await page.keyboard.press("F8");
    await button("退出沉浸 · Esc").click();
    await highlight.waitFor();
    await page.reload();
    await button("导入 PDF").click();
    await button("试读《两只钟》").click();
    await quote.click();
    await highlight.waitFor();
    assert.equal(await divider.getAttribute("aria-valuenow"),"452");
    await button("术语速查").click();
    await query.fill("term1");
    await dict.getByText("虚构测试术语",{exact:true}).waitFor();
    await button("语境问答").click();
    await divider.dblclick();
    assert.equal(await divider.getAttribute("aria-valuenow"),"396");
    assert.equal((await (await page.request.get(url+"api/v1/books")).json()).length,5);
    console.log("Offline reading sample, citation, focus, resize, draft, restore & reset OK");
    // Windows scrollbars change the fitted page width after PDF.js mounts.
    // Check the actual viewport as well as the stored page and the notes tab.
    const pageField = page.getByLabel("跳转页码");
    const pageTwo = page.locator('[data-page-num="2"]');
    const note = "续读定位 · 第二页";
    await page.getByPlaceholder("2",{exact:true}).and(pageField).waitFor();
    await button("笔记与 OCR").click();
    await page.getByPlaceholder(/记录本页疑问/).fill(note);
    await button("保存页批注").click();
    await page.getByText(note,{exact:true}).waitFor();
    await button("书架").click();
    const sample = page.locator('[id^="library-book-"]').filter({hasText:"两只钟 · 星注试读"});
    for (const [width,height] of [[817,719],[1463,737]]) {
      await page.setViewportSize({width,height});
      await sample.getByText(/上次阅读 p\.2/).waitFor();
      let allow;
      const gate = new Promise(resolve=>{allow=resolve;});
      const requested = page.waitForRequest(r=>r.url().includes("/pdf?"));
      await page.route("**/pdf?*",async route=>{await gate; await route.continue();},{times:1});
      await sample.getByRole("button",{name:"继续阅读"}).click();
      try {
        await requested;
        await page.getByText(note,{exact:true}).waitFor();
        assert.equal(await pageField.getAttribute("placeholder"),"2");
      } finally {
        allow();
      }
      await pageTwo.locator("canvas[data-tone]").waitFor();
      await page.waitForFunction(()=>{
        const target = document.querySelector('[data-page-num="2"]');
        const pane = target.parentElement.getBoundingClientRect();
        const rect = target.getBoundingClientRect();
        return Math.min(pane.bottom,rect.bottom)-Math.max(pane.top,rect.top) >
          Math.min(pane.height,rect.height)*0.8;
      });
      assert.equal(await pageField.getAttribute("placeholder"),"2");
      assert(await page.getByText(note,{exact:true}).isVisible());
      await button("书架").click();
    }
    await sample.getByText(/上次阅读 p\.2/).waitFor();
    console.log("Resume: delayed PDF, visible page 2, note and persisted progress at both widths OK");
    let blockedWrites=0;
    await page.route("**/reading-state", async route=>{
      if(route.request().method()!=="GET") {blockedWrites++;return route.abort();}
      const response=await route.fetch();
      await route.fulfill({response,json:{...await response.json(),progress_blocked:true}});
    });
    await sample.getByRole("button",{name:"继续阅读"}).click();
    await page.getByRole("alert").filter({hasText:"暂停保存页码"}).waitFor();
    await pageField.fill("1");
    await pageField.press("Enter");
    await button("书架").click();
    await sample.getByText(/上次阅读 p\.2/).waitFor();
    assert.equal(blockedWrites,0);
    await page.unroute("**/reading-state");
    console.log("Unreadable progress: warning, no overwrites. No automatic Markdown image fetch.");
    // UI fixture only: no service override in the simulated config. Never send a question.
    await page.route("**/ai/config",async route=>{
      assert.equal(route.request().method(),"GET");
      const response=await route.fetch(),data=await response.json();
      data.provider_override=null;
      data.config.ollama_base_url="https://example.invalid/v1?auth=DO_NOT_DISPLAY";
      await route.fulfill({response,json:data});
    });
    await page.reload();
    await sample.getByRole("button",{name:"继续阅读"}).click();
    await button("语境问答").click();
    await page.getByRole("button",{name:"模型怎么选",exact:true}).click();
    await compare.selectOption(JSON.stringify(["ollama","qwen2.5:14b"]));
    await guide.getByText(/非本机回环地址/).waitFor();
    assert(!(await guide.innerText()).includes("DO_NOT_DISPLAY"));
    await button("选作本次提问模型").click();
    assert.equal(await page.getByLabel("本次模型",{exact:true}).inputValue(),JSON.stringify(["ollama","qwen2.5:14b"]));
    await button("仅本次 · 恢复默认").click();
    assert.equal(modelPosts.length,1);
    assert.deepEqual(models,[]);
    assert.deepEqual(errors,[]);
    console.log("Chromium + Vite proxy: picker, Ctrl+O, Enter, cancel, real file drops, bad input, PDF.js, duplicate notes and reload OK");
  } catch(error) {
    console.error((await page.locator("body").innerText()).slice(-840),errors);
    await shot("error");
    throw error;
  } finally {
    await browser.close();
    await proxy.close();
  }
}
run().catch(e=>{console.error(e);process.exitCode=1});
