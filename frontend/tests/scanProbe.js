// Synthetic scan workload. This file runs only inside the isolated benchmark.
export default async function scanProbe(count = 300, rasterPressure = false) {
  performance.setResourceTimingBufferSize(10000);
  const now = () => performance.now();
  const sleep = ms => new Promise(resolve => setTimeout(resolve,ms));
  const frame = () => new Promise(requestAnimationFrame);
  const wait = async (test,label,limit=30000) => {
    const start = now();
    while(!test()){
      if(now()-start>limit) throw Error("Timeout: "+label);
      await frame();
    }
  };
  const button = text => Array.from(document.querySelectorAll("button")).find(b=>b.textContent.trim()===text);
  const input = () => document.querySelector('input[aria-label="跳转页码"]');
  const page = n => document.querySelector('[data-page-num="'+n+'"]');
  const loaded = n => page(n)?.querySelector("canvas[data-tone]");
  const stats = xs => {
    const sorted = xs.slice().sort((a,b)=>a-b);
    const pick = q => Math.round(sorted[Math.ceil(sorted.length*q)-1]||0);
    return {n:xs.length,p50:pick(.5),p95:pick(.95),max:pick(1)};
  };
  const setText = (field,text)=>{
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,"value").set.call(field,text);
    field.dispatchEvent(new Event("input",{bubbles:true}));
  };
  await wait(()=>(button("开始阅读") || button("继续阅读")),"library");
  const t0 = now();
  (button("开始阅读") || button("继续阅读")).click();
  await wait(()=>loaded(1),"paint");
  const first = Math.round(now()-t0);
  await wait(()=>document.querySelector('[data-ocr-line]'),"cached OCR");
  const pane = page(1).parentElement;
  const job = async()=> {
    const books = await (await fetch("/api/v1/books")).json();
    const res = await fetch("/api/v1/books/"+encodeURIComponent(books[0].book_id)+"/ocr-job");
    return res.json();
  };
  // Optional browser-only proxy for CPU contention on machines without the
  // OCR executable. Single worker, actual scan pixels, bounded lifetime.
  let worker, encoded = 0;
  if (rasterPressure) {
    const bitmap = await createImageBitmap(loaded(1));
    const code = async ({data:image}) => {
      const canvas = new OffscreenCanvas(1512,2160);
      const ctx = canvas.getContext("2d");
      const end = performance.now()+90000;
      for(let i=1;i<=300 && performance.now()<end;i++) {
        ctx.drawImage(image,0,0,1512,2160);
        await canvas.convertToBlob({type:"image/png"});
        postMessage(i);
      }
      image.close();
      close();
    };
    const script = URL.createObjectURL(new Blob(["onmessage="+code.toString()],{type:"application/javascript"}));
    worker = new Worker(script);
    worker.onmessage = e => { encoded = e.data; };
    worker.postMessage(bitmap,[bitmap]);
    URL.revokeObjectURL(script);
  }
  const before = await job();
  await sleep(800);
  const gaps=[], turns=[], jumps=[], search=[], paint=[];
  let run = true, last=now(), peakTokens=0, peakCanvases=0;
  const loop = () => {
    if(!run)return;
    const t=now();
    gaps.push(t-last);last=t;
    requestAnimationFrame(loop);
  };
  requestAnimationFrame(loop);
  const visible = n => {
    const box = page(n)?.getBoundingClientRect(), bounds=pane.getBoundingClientRect();
    return box && box.top < bounds.top+30 && box.bottom>bounds.top+bounds.height/2 && loaded(n);
  };
  function record(){
    peakTokens=Math.max(peakTokens,document.querySelectorAll("[data-ocr-token]").length);
    peakCanvases=Math.max(peakCanvases,document.querySelectorAll("[data-page-num] canvas").length);
  }
  for(let n=2;n<=15;n++){
    const start=now();
    pane.scrollTop+=page(n).getBoundingClientRect().top-pane.getBoundingClientRect().top-8;
    await wait(()=>visible(n)&&Number(input().placeholder)===n,"turn "+n);
    await frame();
    turns.push(now()-start);
    await wait(()=>page(n).querySelector("[data-ocr-line]"),"layer "+n);
    paint.push(now()-start);
    record();
    await sleep(260);
  }
  for(const n of [count-3,9,Math.floor(count*.68),5,Math.floor(count*.35),12,Math.floor(count*.85),1]){
    const field = input();
    setText(field,String(n));
    await frame();
    const start=now();
    field.form.requestSubmit();
    await wait(()=>visible(n)&&Number(input().placeholder)===n,"jump "+n);
    await frame();
    jumps.push(now()-start);
    record();
    await sleep(220);
  }
  run=false;
  const summary = {first,turns:stats(turns),layer:stats(paint),jumps:stats(jumps),
      frameGap:stats(gaps),over100:gaps.filter(v=>v>100).length,peakTokens,peakCanvases};
  button("全书检索").click();
  performance.clearResourceTimings();
  const query=()=>document.querySelector('input[placeholder*="关键词检索全书"]');
  await wait(query,"search");
  for(let i=0;i<5;i++){
    setText(query(),"missingprobe"+i);
    await frame();
    const t=now();
    query().form.requestSubmit();
    await wait(()=>performance.getEntriesByType("resource").some(x=>x.name.includes("q=missingprobe"+i)) &&
      query().form.parentElement.innerText.includes("未命中"),"search "+i);
    search.push(now()-t);
  }
  worker?.terminate();
  const after=await job();
  return {...summary,encoded,search:stats(search),state:[before.state,after.state],pages:[before.cursor,after.cursor],
    width:innerWidth,height:innerHeight,dpr:devicePixelRatio,
    heapMiB:Math.round((performance.memory?.usedJSHeapSize||0)/1048576)};
}

