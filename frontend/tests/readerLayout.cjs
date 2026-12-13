const {chromium}=require("playwright");
const assert=require("node:assert/strict");
const path=require("node:path");
const [url,out]=process.argv.slice(2);

async function run(){
  const browser=await chromium.launch({executablePath:process.env.CHROMIUM_PATH,ignoreDefaultArgs:["--hide-scrollbars"]});
  try {
    for(const [width,height,dpr,dark] of [[1440,900,1,false],[1280,800,1.25,false],[975,514,2.625,true],[390,780,2,true],[1170,617,2.1875,false]]){
      const page=await browser.newPage({viewport:{width,height},deviceScaleFactor:dpr});
      const issues=[];
      page.on("pageerror",e=>issues.push(e.message));
      page.setDefaultTimeout(14000);
      await page.route("**/*",r=>{
        const u=r.request().url();
        if(!u.startsWith(url) || /prelude\/generate/.test(u) || (u.endsWith("/qa/stream") && width!==1170)){
          issues.push("unexpected network request");
          return r.abort();
        }
        return r.continue();
      });
      const button=name=>page.getByRole("button",{name,exact:true});
      const tab=name=>page.getByRole("tab",{name,exact:true});
      const field=page.getByLabel("跳转页码");
      const list=page.locator("#nav-panel-toc");
      const active=list.locator("[data-active-toc]");
      const canvas=page.locator('[data-page-num="280"] canvas[data-tone]');
      const reader=page.locator("main > div.overflow-auto");
      const shot=name=>page.screenshot({path:path.join(out,width+"-"+name+".png"),scale:"css"});
      const click=async loc=>{
        await loc.waitFor();
        const pos=await loc.evaluate(el=>{
          const b=el.getBoundingClientRect(),x=b.x+b.width/2,y=b.y+b.height/2;
          return b.top>=0 && b.bottom<=innerHeight && b.left>=0 && b.right<=innerWidth &&
            el.contains(document.elementFromPoint(x,y)) ? {x,y} : null;
        });
        assert(pos,"clipped or covered: "+loc+" at "+width);
        await page.mouse.click(pos.x,pos.y);
      };
      async function go(n){
        await field.fill(String(n));
        await field.press("Enter");
        await page.locator('[data-page-num="'+n+'"] canvas[data-tone]').waitFor();
        await page.waitForFunction(v=>document.querySelector('[aria-label="跳转页码"]')?.placeholder===String(v),n);
        await page.waitForTimeout(450);
        assert.equal(await field.getAttribute("placeholder"),String(n));
      }
      async function checkToc(){
        assert.equal(await active.count(),1);
        assert.equal(await active.getAttribute("title"),"05　理由与证据");
        assert(await active.evaluate(el=>{
          const b=el.getBoundingClientRect(),l=el.parentElement.getBoundingClientRect();
          return b.top>=l.top && b.bottom<=l.bottom && el.parentElement.scrollTop>1000 &&
            el.parentElement.scrollWidth<=el.parentElement.clientWidth && scrollY===0;
        }),"active row must be visible within TOC");
      }
      async function geometry(label){
        const metrics=await page.evaluate(()=>{
          const h=document.querySelector(".reader-bar");
          const form=document.querySelector(".qa-composer");
          const view=document.querySelector("main > div.overflow-auto");
          const controls=[...h.querySelectorAll("button,input"),...form.querySelectorAll("select,textarea,button")]
            .filter(el=>el.getClientRects().length && el.offsetWidth);
          const clipped=[],overlap=[];
          for(const [i,el] of controls.entries()){
            const b=el.getBoundingClientRect(), owner=el.closest("header,.qa-composer").getBoundingClientRect();
            const label=el.getAttribute("aria-label") || el.innerText;
            if(b.top<owner.top-.5 || b.bottom>owner.bottom+.5 || b.left<owner.left-.5 || b.right>owner.right+.5 ||
              b.bottom>innerHeight || b.right>innerWidth || b.left<0 ||
              !el.contains(document.elementFromPoint(b.left+b.width/2,b.top+b.height/2))) clipped.push(label);
            for(const other of controls.slice(i+1)){
              const r=other.getBoundingClientRect();
              if(Math.min(b.bottom,r.bottom)-Math.max(b.top,r.top)>1 &&
                 Math.min(b.right,r.right)-Math.max(b.left,r.left)>1)overlap.push(label);
            }
          }
          const model=form.querySelector('[aria-label="本次模型"]');
          const paper=document.querySelector('[data-page-num="280"] canvas');
          return {width:innerWidth, theme:document.documentElement.dataset.theme,header:h.offsetHeight,
            main:view.clientWidth,paper:paper.getBoundingClientRect().width,
            qa:form.clientWidth,modelWidth:model.offsetWidth,
            overflow:[document.documentElement,h,view,form,form.closest("aside"),form.querySelector(".qa-selectors")]
              .map(el=>el.scrollWidth-el.clientWidth),
            zoom:h.querySelector('[aria-label="适合页宽"]').innerText,clipped,overlap,scrollY};
        });
        console.log(label,JSON.stringify(metrics));
        assert.equal(metrics.theme,dark?"dark":"paper");
        assert(metrics.overflow.every(n=>n<=0));
        assert.deepEqual(metrics.clipped,[]);
        assert.deepEqual(metrics.overlap,[]);
        assert.equal(metrics.scrollY,0);
        if(width>=975){
          assert(metrics.header<55 && metrics.main>=530);
          assert(metrics.paper>=495 && metrics.paper<=585);
          assert(metrics.zoom.includes("适读"));
        }
        assert(metrics.modelWidth>=132);
        assert.deepEqual(issues,[]);
      }
      await page.goto(url);
      await click(page.getByRole("button",{name:/^(开始|继续)阅读$/}));
      await field.waitFor();
      if(dark) await click(button("切换日夜主题"));
      await go(280);
      await page.locator('[data-page-num="280"] .textLayer span').first().waitFor();
      await page.getByLabel("本次模型",{exact:true}).waitFor();
      await geometry("initial");
      if(width>=1170){
        assert.equal(await tab("目录").getAttribute("aria-selected"),"true");
        assert.equal(await list.locator("button").count(),164);
        await checkToc();
        assert(await list.evaluate(el=>el.clientHeight>el.parentElement.clientHeight-65));
      }
      if(width===1440){
        await shot("toc");
        // Browsing the list must survive both a same-chapter turn and a new chapter.
        const box=await list.boundingBox();
        await page.mouse.move(box.x+100,box.y+125);
        const initialOffset=await list.evaluate(el=>el.scrollTop);
        await page.mouse.wheel(0,-1400);
        await page.waitForTimeout(350);
        const offset=await list.evaluate(el=>el.scrollTop);
        assert(offset<initialOffset-850,"wheel did not move the active row out of view");
        await go(279);
        await go(282);
        assert.equal(await list.evaluate(el=>el.scrollTop),offset);
        const pane=await reader.boundingBox();
        await page.mouse.move(pane.x+100,pane.y+110);
        await page.mouse.wheel(0,-Math.round((await page.locator('[data-page-num="282"]').boundingBox()).height*2+72));
        await page.waitForFunction(()=>document.querySelector('[aria-label="跳转页码"]').placeholder==="280");
        await page.waitForTimeout(400);
        await checkToc();
        await click(tab("本章导读"));
        await click(button("在导读台全宽查看"));
        const entry=page.locator('aside nav [aria-current="location"]');
        await entry.waitFor();
        assert.match(await entry.innerText(),/理由与证据/);
        assert(await entry.evaluate(el=>{
          const b=el.getBoundingClientRect(),r=el.parentElement.getBoundingClientRect();
          const c=document.activeElement.getBoundingClientRect();
          return b.top>=r.top && b.bottom<=r.bottom && c.top>=50 && c.top<=110;
        }));
        await shot("full-chapter");
        await click(button("精读台"));
        await canvas.waitFor();
        await page.waitForTimeout(550);
        assert.equal(await field.getAttribute("placeholder"),"280");
        await checkToc();
        for(let i=0;i<6;i++) await click(button("放大页面"));
        await page.waitForFunction(()=>document.querySelector('[aria-label="适合页宽"]').innerText.includes("240%"));
        await click(button("适合页宽"));
        await page.waitForTimeout(600);
        assert.equal(await field.getAttribute("placeholder"),"280");
        await geometry("manual-reset");
        for(const [n,expected] of [[510,630],[515,748.5],[520,800]]){
          await go(n);
          await page.keyboard.press("F8");
          await button("退出沉浸 · Esc").waitFor();
          const paper=page.locator('[data-page-num="'+n+'"]');
          await page.waitForFunction(({n,expected})=>{
            const el=document.querySelector('[data-page-num="'+n+'"]');
            return el?.querySelector("canvas[data-tone]") && Math.abs(el.getBoundingClientRect().width-expected)<1;
          },{n,expected});
          console.log("format",n,(await paper.boundingBox()).width);
          await page.keyboard.press("Escape");
          await field.waitFor();
        }
        await go(280);
      }
      if(width===1280 || width===1170){
        await click(tab("本章导读"));
        const chapter=page.locator("#nav-panel-chapter");
        assert(await chapter.isVisible() && !(await list.isVisible()));
        assert.match(await chapter.innerText(),/05\s+理由与证据/);
        assert(await chapter.evaluate(el=>el.scrollWidth<=el.clientWidth));
        if(width===1280) await shot("chapter");
        await click(tab("目录"));
        await checkToc();
      }
      if(width<=975){
        await click(button("目录"));
        await checkToc();
        await click(tab("本章导读"));
      }
      if(width!==1440){
        if(width>975) await click(tab("本章导读"));
        await click(page.locator('#nav-panel-chapter [data-inline-page="280"]').first());
        if(width<=975) await click(button("伴读与笔记"));
        const mark=page.locator('[data-page-num="280"] [data-citation-fragment]').first();
        await mark.waitFor();
        await page.waitForTimeout(650);
        await page.getByRole("group",{name:"页内引文定位"}).waitFor();
        const color=await mark.evaluate(el=>getComputedStyle(el).outlineStyle);
        assert.equal(color,"none");
        await geometry("citation");
        assert(await mark.evaluate(el=>{
          const r=el.getBoundingClientRect(),p=el.closest("[data-page-num]").parentElement.getBoundingClientRect();
          return r.top>=p.top && r.bottom<=p.bottom;
        }));
        if(width===975 || width===390) await shot("citation");
        await click(button("下一处引文"));
        await page.getByText("2 / 2",{exact:true}).waitFor();
        await click(button("上一处引文"));
        await click(button("关闭引文定位"));
      }
      if(width===1170){
        const choice=page.getByLabel("阅读方式",{exact:true});
        const composer=page.locator(".qa-input");
        await choice.selectOption("research");
        await composer.fill("同样的记录足以支持这个判断吗？");
        await geometry("manual-mode");
        const divider=page.getByRole("separator",{name:"伴读宽度"});
        for(const w of [300,360]){
          const b=await divider.boundingBox();
          const x=b.x+b.width/2, y=b.y+110;
          await page.mouse.move(x,y);
          await page.mouse.down();
          await page.mouse.move(x+Number(await divider.getAttribute("aria-valuenow"))-w,y,{steps:6});
          await page.mouse.up();
          await page.waitForTimeout(420);
          assert.equal(Number(await divider.getAttribute("aria-valuenow")),w);
          await geometry("sidebar-"+w);
          if(w===300){
            await page.mouse.move(50,110);
            await shot("qa-300");
          }
          assert.equal(await composer.inputValue(),"同样的记录足以支持这个判断吗？");
        }
        await choice.selectOption("auto");
        await click(button("发送提问"));
        await page.locator(".qa-last-mode").filter({hasText:"上轮"}).waitFor();
        await geometry("after-offline-answer");
      }
      assert.deepEqual(issues,[]);
      await page.close();
    }
  }finally{await browser.close()}
}
run().catch(e=>{console.error(e);process.exitCode=1});
