// R3 Windows 175% display scaling. Use measured CSS viewports and effective DPR.
// Setting deviceScaleFactor alone would leave the CSS layout unchanged.
const assert = require("node:assert/strict");
const path = require("node:path");

module.exports = async function checkWelcome(browser, url, out) {
  const sizes = [[100,1463,771,1.75],[125,1170,617,2.1875],[150,975,514,2.625]];
  const pages = [], errors = [];
  try {
    // Load every empty shelf before any one tab adds the same built-in sample.
    for (const [zoom,width,height,deviceScaleFactor] of sizes) {
      const tab = await browser.newPage({viewport:{width,height},deviceScaleFactor});
      pages.push({tab,zoom});
      tab.setDefaultTimeout(12000);
      tab.on("pageerror", e=>errors.push(e.message));
      await tab.route("**/*", r=>{
        const u=r.request().url();
        if (!u.startsWith(url) || /qa\/stream|prelude\/generate/.test(u)) {
          errors.push("unexpected request");
          return r.abort();
        }
        return r.continue();
      });
      await tab.goto(url);
      await tab.getByText(/临时书架仅供样本/).waitFor();
      const button=tab.getByRole("button",{name:"试读《两只钟》",exact:true});
      await button.waitFor();
      await tab.getByText("书架尚空",{exact:true}).waitFor();
      const hint=tab.getByText("加入书架 · 无需联网",{exact:true});
      await hint.waitFor();
      await tab.evaluate(()=>document.fonts.ready);
      const measure=el=>{
        const {left,top,right,bottom,width,height}=el.getBoundingClientRect();
        const points=[left+2,(left+right)/2,right-2].flatMap(x=>
          [top+2,(top+bottom)/2,bottom-2].map(y=>[x,y]));
        return {left,top,right,bottom,width,height,
          exposed:points.every(([x,y])=>el.contains(document.elementFromPoint(x,y)))};
      };
      const a=await button.evaluate(measure), b=await hint.evaluate(measure);
      const viewport=await tab.evaluate(()=>({
        width:innerWidth,height:innerHeight,dpr:devicePixelRatio,scroll:scrollY,
        overflow:document.documentElement.scrollWidth-document.documentElement.clientWidth,
      }));
      console.log("welcome-"+zoom,JSON.stringify({viewport,button:a,hint:b}));
      await tab.screenshot({path:path.join(out,"welcome-"+zoom+".png"),scale:"css"});
      assert.equal(viewport.scroll,0);
      assert.equal(viewport.overflow,0);
      for (const rect of [a,b]) {
        assert(rect.width>0 && rect.height>0 && rect.left>=0 && rect.right<=width);
        assert(rect.top>=0 && rect.bottom<=height,"welcome-"+zoom+" bottom "+rect.bottom+" exceeds "+height);
        assert(rect.exposed,"covered control at "+zoom);
      }
      assert(a.right<=b.left || b.right<=a.left || a.bottom<=b.top || b.bottom<=a.top);
    }
    for(const {tab,zoom} of pages){
      await tab.bringToFront();
      const box=await tab.getByRole("button",{name:"试读《两只钟》",exact:true}).boundingBox();
      // Mouse coordinates cannot auto-scroll the control into view.
      await tab.mouse.click(box.x+box.width/2,box.y+box.height/2);
      await tab.getByRole("heading",{name:/两只钟/}).waitFor();
      await tab.locator('article [data-inline-page="2"]').first().click();
      const mark=tab.locator('[data-page-num="2"] [data-citation-fragment]').first();
      await mark.waitFor();
      await tab.waitForFunction(()=>{
        const el=document.querySelector('[data-page-num="2"] [data-citation-fragment]');
        if (!el) return false;
        const r=el.getBoundingClientRect(), pane=el.closest("[data-page-num]").parentElement.getBoundingClientRect();
        return r.top>=pane.top && r.bottom<=pane.bottom;
      });
      assert.equal(await tab.getByLabel("跳转页码").getAttribute("placeholder"),"2");
      const header=await tab.locator("header").evaluate(h=>[h.clientHeight,h.scrollWidth-h.clientWidth]);
      assert(header[0]<55 && header[1]===0,"toolbar overflow "+header);
      console.log("welcome-reader-"+zoom, "p.2", header);
      await tab.screenshot({path:path.join(out,"reader-"+zoom+".png"),scale:"css"});
      await tab.getByRole("button",{name:"书架",exact:true}).click();
      await tab.getByText(/上次阅读 p\.2/).waitFor();
      await tab.close();
    }
    assert.deepEqual(errors,[]);
  } finally {
    for(const {tab} of pages) if (!tab.isClosed()) await tab.close();
  }
};
