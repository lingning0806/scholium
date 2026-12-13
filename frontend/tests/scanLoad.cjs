const {chromium}=require("playwright");

const {url,book,pages}=JSON.parse(require("node:fs").readFileSync(process.argv[2],"utf8"));
const rate=Number(process.argv[3]||1);
if (new URL(url).hostname !== "127.0.0.1" || !book.startsWith("扫描专著-benchmark-") || pages<30)
  throw Error("Expected scan_load.py loopback fixture with at least 30 pages");
const jobUrl=url+"/api/v1/books/"+encodeURIComponent(book)+"/ocr-job";
const job=async()=> (await fetch(jobUrl)).json();
async function change(action){
  const j=await job();
  const res=await fetch(jobUrl,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({action,job_id:j.id})});
  if(!res.ok)throw Error(await res.text());
}
async function walk(page) {
  const status = await job();
  if(status?.cursor !== pages || Object.keys(status.failed).length) throw Error("Complete OCR before the continuous walk");
  await page.getByRole("button",{name:/^(开始|继续)阅读$/}).click();
  await page.locator('[data-page-num="1"] canvas[data-tone]').waitFor();
  await page.waitForTimeout(750);
  for(let i=1;i<=pages;i++){
    await page.evaluate(n=>{
      const el=document.querySelector('[data-page-num="'+n+'"]');
      const pane=el.parentElement;
      pane.scrollTop+=el.getBoundingClientRect().top-pane.getBoundingClientRect().top-7;
    },i);
    await page.waitForFunction(n=>{
      const el=document.querySelector('[data-page-num="'+n+'"]');
      return el.querySelector("canvas[data-tone]") && el.querySelector("[data-ocr-line]")
        && document.querySelector('[aria-label="跳转页码"]').placeholder===String(n);
    },i,{timeout:10000});
    if (i===1 || i%25===0 || i===pages) {
      const canvases=await page.locator("[data-page-num] canvas").count();
      if(canvases>3) throw Error("Unexpected canvas count "+canvases);
      console.log(JSON.stringify({page:i,canvases}));
    }
    await page.waitForTimeout(130);
  }
  await page.waitForTimeout(1500);
}

async function run(){
  const {default:probe}=await import("./scanProbe.js");
  const initial=await job();
  const browser=await chromium.launch({executablePath:process.env.CHROMIUM_PATH});
  try {
    const phases=process.argv.slice(4);
    for (const phase of phases.length ? phases : ["current"]){
      if(phase==="paused") {
        await change("pause");
        while((await job()).in_flight) await new Promise(r=>setTimeout(r,100));
      }
      if(phase==="running" && (await job()).state==="paused") await change("resume");
      const page=await browser.newPage({viewport:{width:1200,height:740},deviceScaleFactor:1.25});
      const session=await page.context().newCDPSession(page);
      await session.send("Emulation.setCPUThrottlingRate",{rate});
      const errors=[];
      let ocrGets=0;
      page.on("pageerror",e=>errors.push(e.message));
      await page.route("**/*",r=>{
        if(!r.request().url().startsWith(url+"/"))return r.abort();
        if(r.request().url().includes("/ocr/"))ocrGets++;
        return r.continue();
      });
      await page.request.patch(url+"/api/v1/books/"+encodeURIComponent(book)+"/reading-state",{data:{last_page:1,view_mode:"reader",active_right_tab:"marginalia"}});
      await page.goto(url+"/");
      const result=phase==="walk" ? await walk(page) : phase==="raster" ? await page.evaluate("("+probe.toString()+")("+pages+",true)") :
        await page.evaluate(probe,pages);
      console.log(JSON.stringify({phase,rate,errors,ocrGets,...result}));
      await page.close();
      if(errors.length)throw Error(errors);
      if(result && (result.peakCanvases>3 || ocrGets>160))
        throw Error("Excessive scan prefetch: "+ocrGets+" OCR requests");
    }
  } finally {
    if(initial?.state==="running" && (await job()).state==="paused")await change("resume");
    await browser.close();
  }
}
run().catch(e=>{console.error(e); process.exitCode=1});
