/**
 * Zero-dependency Node 24 CDP E2E regression test for Scholium reflow far-jump accuracy,
 * P2 p.113 heading hierarchy & superscript footnote resolution, and Timaeus anti-regression checks.
 *
 * Strictly READ-ONLY against the live local server (http://127.0.0.1:5178/).
 * Never deletes books/notes, never triggers TOC reparse, never re-imports files.
 *
 * Usage:
 *   node frontend/tests/reflowFarJump.cjs [--url http://127.0.0.1:5178/] [--shots-dir /path/to/dir]
 */
"use strict";

const assert = require("node:assert/strict");
const { spawn } = require("node:child_process");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

function parseArgs(argv) {
  let url = "http://127.0.0.1:5178/";
  let shotsDir = null;
  let bookMatch = "蒂迈欧";
  for (let i = 2; i < argv.length; i++) {
    if (argv[i] === "--url" && argv[i + 1]) url = argv[++i];
    else if (argv[i] === "--shots-dir" && argv[i + 1]) shotsDir = argv[++i];
    else if (argv[i] === "--book" && argv[i + 1]) bookMatch = argv[++i];
  }
  return { url, shotsDir, bookMatch };
}

function findChromeBinary() {
  const candidates = [
    process.env.CHROMIUM_PATH,
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
    "/usr/bin/google-chrome",
    "/usr/bin/chromium",
  ].filter(Boolean);
  for (const p of candidates) {
    if (fs.existsSync(p)) return p;
  }
  throw new Error("Chrome/Chromium executable not found. Set CHROMIUM_PATH.");
}

async function waitForPortFile(userDataDir, timeoutMs = 15000) {
  const file = path.join(userDataDir, "DevToolsActivePort");
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (fs.existsSync(file)) {
      const content = fs.readFileSync(file, "utf8").trim();
      const lines = content.split(/\r?\n/);
      if (lines.length >= 2 && Number(lines[0]) > 0) {
        return { port: Number(lines[0]), wsPath: lines[1] };
      }
    }
    await new Promise((r) => setTimeout(r, 80));
  }
  throw new Error("Timed out waiting for Chrome DevToolsActivePort");
}

class CdpClient {
  constructor(wsUrl) {
    this.ws = new WebSocket(wsUrl);
    this.nextId = 1;
    this.pending = new Map();
    this.listeners = new Map();
    this.ready = new Promise((resolve, reject) => {
      this.ws.addEventListener("open", resolve, { once: true });
      this.ws.addEventListener("error", (e) => reject(e.error || new Error("WebSocket error")), { once: true });
    });
    this.ws.addEventListener("message", (ev) => {
      const msg = JSON.parse(String(ev.data));
      if (msg.id) {
        const entry = this.pending.get(msg.id);
        if (!entry) return;
        this.pending.delete(msg.id);
        if (msg.error) entry.reject(new Error(`CDP ${entry.method}: ${msg.error.message}`));
        else entry.resolve(msg.result);
      } else if (msg.method) {
        const list = this.listeners.get(msg.method);
        if (list) {
          for (const fn of list) fn(msg.params);
        }
      }
    });
  }

  on(method, fn) {
    if (!this.listeners.has(method)) this.listeners.set(method, []);
    this.listeners.get(method).push(fn);
  }

  async send(method, params = {}) {
    await this.ready;
    const id = this.nextId++;
    return new Promise((resolve, reject) => {
      this.pending.set(id, { method, resolve, reject });
      this.ws.send(JSON.stringify({ id, method, params }));
    });
  }

  async eval(expression) {
    const res = await this.send("Runtime.evaluate", {
      expression,
      returnByValue: true,
      awaitPromise: true,
    });
    if (res.exceptionDetails) {
      const desc = res.exceptionDetails.exception?.description || res.exceptionDetails.text;
      throw new Error(`Page eval failed: ${desc}`);
    }
    return res.result?.value;
  }

  async sleep(ms) {
    return new Promise((r) => setTimeout(r, ms));
  }

  async setViewport(width, height) {
    await this.send("Emulation.setDeviceMetricsOverride", {
      width,
      height,
      deviceScaleFactor: 1,
      mobile: false,
    });
    await this.sleep(160);
  }

  async screenshot(outPath) {
    const res = await this.send("Page.captureScreenshot", { format: "png" });
    fs.mkdirSync(path.dirname(outPath), { recursive: true });
    fs.writeFileSync(outPath, Buffer.from(res.data, "base64"));
  }

  async clickCenter(selector) {
    const box = await this.eval(`(() => {
      const el = document.querySelector(${JSON.stringify(selector)});
      if (!el) return null;
      const r = el.getBoundingClientRect();
      return { x: r.left + r.width / 2, y: r.top + r.height / 2, w: r.width, h: r.height };
    })()`);
    assert(box && box.w > 0 && box.h > 0, `Element not visible: ${selector}`);
    await this.send("Input.dispatchMouseEvent", { type: "mouseMoved", x: box.x, y: box.y });
    await this.send("Input.dispatchMouseEvent", { type: "mousePressed", x: box.x, y: box.y, button: "left", clickCount: 1 });
    await this.send("Input.dispatchMouseEvent", { type: "mouseReleased", x: box.x, y: box.y, button: "left", clickCount: 1 });
  }

  async clickByText(selector, textSub) {
    const box = await this.eval(`(() => {
      const els = Array.from(document.querySelectorAll(${JSON.stringify(selector)}));
      const el = els.find((e) => (e.textContent || "").includes(${JSON.stringify(textSub)}));
      if (!el) return null;
      el.scrollIntoView({ block: "nearest" });
      const r = el.getBoundingClientRect();
      return { x: r.left + r.width / 2, y: r.top + r.height / 2, w: r.width, h: r.height };
    })()`);
    assert(box && box.w > 0 && box.h > 0, `Element matching ${selector} containing "${textSub}" not found`);
    await this.send("Input.dispatchMouseEvent", { type: "mouseMoved", x: box.x, y: box.y });
    await this.send("Input.dispatchMouseEvent", { type: "mousePressed", x: box.x, y: box.y, button: "left", clickCount: 1 });
    await this.send("Input.dispatchMouseEvent", { type: "mouseReleased", x: box.x, y: box.y, button: "left", clickCount: 1 });
  }

  async hoverElement(selector) {
    const box = await this.eval(`(() => {
      const el = document.querySelector(${JSON.stringify(selector)});
      if (!el) return null;
      const r = el.getBoundingClientRect();
      return { x: r.left + r.width / 2, y: r.top + r.height / 2, w: r.width, h: r.height };
    })()`);
    assert(box && box.w > 0 && box.h > 0, `Hover element not visible: ${selector}`);
    await this.send("Input.dispatchMouseEvent", { type: "mouseMoved", x: box.x, y: box.y });
  }

  async pressKey(key, code, windowsVirtualKeyCode, text) {
    const payload = {
      key,
      code,
      windowsVirtualKeyCode,
      nativeVirtualKeyCode: windowsVirtualKeyCode,
    };
    if (text !== undefined) payload.text = text;
    await this.send("Input.dispatchKeyEvent", {
      type: "keyDown",
      ...payload,
    });
    await this.send("Input.dispatchKeyEvent", {
      type: "keyUp",
      key,
      code,
      windowsVirtualKeyCode,
      nativeVirtualKeyCode: windowsVirtualKeyCode,
    });
  }

  async enterPageNumber(pageNum) {
    const box = await this.eval(`(() => {
      const inp = document.querySelector('input[aria-label="跳转页码"]');
      if (!inp) return null;
      const r = inp.getBoundingClientRect();
      return { x: r.left + r.width / 2, y: r.top + r.height / 2, w: r.width, h: r.height };
    })()`);
    assert(box && box.w > 0, "Page jump input not visible");
    await this.send("Input.dispatchMouseEvent", { type: "mousePressed", x: box.x, y: box.y, button: "left", clickCount: 1 });
    await this.send("Input.dispatchMouseEvent", { type: "mouseReleased", x: box.x, y: box.y, button: "left", clickCount: 1 });
    await this.eval(`(() => {
      const inp = document.querySelector('input[aria-label="跳转页码"]');
      inp.focus();
      inp.select();
    })()`);
    await this.pressKey("Backspace", "Backspace", 8);
    await this.send("Input.insertText", { text: String(pageNum) });
    await this.pressKey("Enter", "Enter", 13, "\r");
  }

  async dispatchWheel(selector, deltaX, deltaY) {
    const box = await this.eval(`(() => {
      const el = document.querySelector(${JSON.stringify(selector)});
      if (!el) return null;
      const r = el.getBoundingClientRect();
      return { x: r.left + r.width / 2, y: r.top + Math.min(r.height / 2, 180), w: r.width, h: r.height };
    })()`);
    assert(box && box.w > 0, `Wheel target not visible: ${selector}`);
    await this.send("Input.dispatchMouseEvent", {
      type: "mouseWheel",
      x: box.x,
      y: box.y,
      deltaX,
      deltaY,
    });
  }

  close() {
    try {
      this.ws.close();
    } catch {
      // ignore
    }
  }
}

async function sampleReaderState(cdp, targetPage) {
  return cdp.eval(`(() => {
    const container = document.querySelector(".reflow-desk");
    if (!container) return { error: "no .reflow-desk" };
    const cRect = container.getBoundingClientRect();
    const sections = Array.from(container.querySelectorAll("[data-reflow-page]"));
    const loadedPages = sections.map((s) => Number(s.dataset.reflowPage)).sort((a, b) => a - b);
    let visiblePage = null;
    let bestPx = -1;
    let bestDist = Infinity;
    let targetRelTop = null;
    let targetHeight = null;
    let targetIsScanOnly = false;
    for (const s of sections) {
      const pg = Number(s.dataset.reflowPage);
      const r = s.getBoundingClientRect();
      if (pg === ${Number(targetPage)}) {
        targetRelTop = Math.round((r.top - cRect.top) * 10) / 10;
        targetHeight = Math.round(r.height);
        targetIsScanOnly = (s.textContent || "").includes("暂无可重排文字");
      }
      const vis = Math.max(0, Math.min(r.bottom, cRect.bottom) - Math.max(r.top, cRect.top));
      const dist = Math.abs(r.top - (cRect.top + 32));
      if (vis > bestPx + 4 || (Math.abs(vis - bestPx) <= 4 && dist < bestDist)) {
        bestPx = vis;
        bestDist = dist;
        visiblePage = pg;
      }
    }
    const inp = document.querySelector('input[aria-label="跳转页码"]');
    const topBarPage = inp ? (inp.value || inp.placeholder) : null;
    const tocAside = Array.from(document.querySelectorAll("aside")).find((a) => a.querySelector('button[aria-label="重新识别章节目录"]'));
    let activeToc = null;
    if (tocAside) {
      const activeTocBtn = tocAside.querySelector('button[aria-current="location"], button[aria-current="true"], button[data-active="true"]');
      activeToc = activeTocBtn ? activeTocBtn.textContent.replace(/\\s+/g, " ").trim().slice(0, 60) : null;
      if (!activeToc) {
        const highlighted = Array.from(tocAside.querySelectorAll("button")).find((b) => {
          const bg = getComputedStyle(b).backgroundColor;
          const idx = b.querySelector(".font-index");
          return bg && bg !== "rgba(0, 0, 0, 0)" && bg !== "transparent" && idx && /^\\d+$/.test((idx.textContent || "").trim());
        });
        if (highlighted) activeToc = highlighted.textContent.replace(/\\s+/g, " ").trim().slice(0, 60);
      }
    }
    const qaTextarea = document.querySelector('textarea[placeholder*="第 "]');
    const qaMatch = qaTextarea ? qaTextarea.getAttribute("placeholder").match(/第\\s*(\\d+)\\s*页/) : null;
    const rightPage = qaMatch ? Number(qaMatch[1]) : null;
    const docOverflow = document.documentElement.scrollWidth - document.documentElement.clientWidth;
    return {
      ts: Math.round(performance.now()),
      scrollTop: Math.round(container.scrollTop),
      scrollHeight: Math.round(container.scrollHeight),
      loadedRange: loadedPages.length ? loadedPages[0] + "-" + loadedPages[loadedPages.length - 1] : "empty",
      visiblePage,
      targetRelTop,
      targetHeight,
      targetIsScanOnly,
      topBarPage,
      activeToc,
      rightPage,
      docOverflow,
    };
  })()`);
}

async function waitForSelector(cdp, selector, timeoutMs = 15000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    const ok = await cdp.eval(`Boolean(document.querySelector(${JSON.stringify(selector)}))`);
    if (ok) return;
    await cdp.sleep(100);
  }
  throw new Error(`Timed out waiting for selector: ${selector}`);
}

async function ensureBothSidebarsExpanded(cdp) {
  const leftExpanded = await cdp.eval(`document.querySelector('button[aria-label="目录"]')?.getAttribute("aria-expanded")`);
  if (leftExpanded === "false") {
    await cdp.clickCenter('button[aria-label="目录"]');
    await cdp.sleep(120);
  }
  const rightBtn = await cdp.eval(`(() => {
    const btn = Array.from(document.querySelectorAll("header button")).find((b) => {
      const a = b.getAttribute("aria-label") || "";
      const t = b.getAttribute("title") || "";
      return a.includes("伴读") || a.includes("侧栏") || t.includes("折叠/展开右栏") || t.includes("伴读面板");
    });
    if (!btn) return null;
    return { expanded: btn.getAttribute("aria-expanded"), label: btn.getAttribute("aria-label") || btn.getAttribute("title") };
  })()`);
  if (rightBtn && rightBtn.expanded === "false") {
    await cdp.eval(`(() => {
      const btn = Array.from(document.querySelectorAll("header button")).find((b) => {
        const a = b.getAttribute("aria-label") || "";
        const t = b.getAttribute("title") || "";
        return a.includes("伴读") || a.includes("侧栏") || t.includes("折叠/展开右栏") || t.includes("伴读面板");
      });
      if (btn) btn.click();
    })()`);
    await cdp.sleep(120);
  }
}

async function measureJump(cdp, label, targetPage, failures) {
  const t0 = Date.now();
  await cdp.enterPageNumber(targetPage);
  const samples = [];
  let firstTarget = null;
  const deadline = t0 + 2100;
  while (Date.now() < deadline) {
    const s = await sampleReaderState(cdp, targetPage);
    s.elapsedMs = Date.now() - t0;
    samples.push(s);
    if (!firstTarget && s.targetRelTop !== null) {
      firstTarget = s;
    }
    await cdp.sleep(100);
  }
  const finalState = samples[samples.length - 1];
  const driftFromFirst =
    firstTarget && finalState.targetRelTop !== null
      ? Math.round((finalState.targetRelTop - firstTarget.targetRelTop) * 10) / 10
      : null;
  const okShortScan = Boolean(finalState.targetIsScanOnly && (finalState.targetHeight ?? 999) < 200);
  const okVisible = finalState.visiblePage === targetPage || (okShortScan && finalState.targetRelTop !== null && finalState.targetRelTop >= -24 && finalState.targetRelTop <= 56);
  const okTop = finalState.targetRelTop !== null && finalState.targetRelTop >= -24 && finalState.targetRelTop <= 56;
  const okDrift = driftFromFirst !== null && (Math.abs(driftFromFirst) <= 20 || (okShortScan && okTop));
  const okTopBar = Number(finalState.topBarPage) === targetPage;
  const okRight = finalState.rightPage === null || finalState.rightPage === targetPage;
  const okOverflow = finalState.docOverflow <= 0;
  const passed = okVisible && okTop && okDrift && okTopBar && okRight && okOverflow;
  console.log(
    `[${passed ? "PASS" : "FAIL"}] ${label} -> req=${targetPage} | ` +
      `first=(t=${firstTarget?.elapsedMs ?? "-"}ms, relTop=${firstTarget?.targetRelTop ?? "-"}, vis=${firstTarget?.visiblePage ?? "-"}, range=${firstTarget?.loadedRange ?? "-"}) | ` +
      `final=(t=${finalState.elapsedMs}ms, relTop=${finalState.targetRelTop}, drift=${driftFromFirst}, vis=${finalState.visiblePage}, topBar=${finalState.topBarPage}, right=${finalState.rightPage}, range=${finalState.loadedRange}, toc="${finalState.activeToc ?? ""}", overflow=${finalState.docOverflow})`
  );
  if (!passed) {
    const interesting = samples.filter((s, idx) => idx === 0 || idx === samples.length - 1 || (idx > 0 && (s.visiblePage !== samples[idx - 1].visiblePage || Math.abs((s.targetRelTop ?? 0) - (samples[idx - 1].targetRelTop ?? 0)) > 10 || s.loadedRange !== samples[idx - 1].loadedRange)));
    console.log("   timeline:", interesting.map((s) => `${s.elapsedMs}ms:vis=${s.visiblePage},rel=${s.targetRelTop},rng=${s.loadedRange},bar=${s.topBarPage}`).join(" | "));
    failures.push(`${label}: req=${targetPage}, vis=${finalState.visiblePage}, relTop=${finalState.targetRelTop}, drift=${driftFromFirst}, topBar=${finalState.topBarPage}, right=${finalState.rightPage}, range=${finalState.loadedRange}, overflow=${finalState.docOverflow}`);
  }
  return finalState;
}

async function run() {
  const args = parseArgs(process.argv);
  const chromeBin = findChromeBinary();
  const userDataDir = fs.mkdtempSync(path.join(os.tmpdir(), "scholium-cdp-"));
  const chrome = spawn(
    chromeBin,
    [
      "--headless=new",
      "--disable-gpu",
      "--no-first-run",
      "--no-default-browser-check",
      "--disable-background-timer-throttling",
      "--disable-renderer-backgrounding",
      "--remote-debugging-port=0",
      `--user-data-dir=${userDataDir}`,
      "about:blank",
    ],
    { stdio: "ignore" }
  );

  let cdp = null;
  const failures = [];
  const consoleErrors = [];
  const pageErrors = [];
  try {
    const { port } = await waitForPortFile(userDataDir);
    const targetsRes = await fetch(`http://127.0.0.1:${port}/json/list`);
    const targets = await targetsRes.json();
    const pageTarget = targets.find((t) => t.type === "page") || targets[0];
    assert(pageTarget && pageTarget.webSocketDebuggerUrl, "No CDP page target found");

    cdp = new CdpClient(pageTarget.webSocketDebuggerUrl);
    await cdp.send("Page.enable");
    await cdp.send("Runtime.enable");
    await cdp.send("Log.enable");
    cdp.on("Runtime.exceptionThrown", (params) => {
      pageErrors.push(params.exceptionDetails?.exception?.description || params.exceptionDetails?.text || "unknown exception");
    });
    cdp.on("Runtime.consoleAPICalled", (params) => {
      if (params.type === "error") {
        consoleErrors.push(params.args.map((a) => a.value ?? a.description ?? "").join(" "));
      }
    });

    await cdp.setViewport(1600, 693);
    await cdp.send("Page.navigate", { url: args.url });
    await cdp.sleep(400);
    // Hard reload bypassing cache
    await cdp.send("Page.reload", { ignoreCache: true });
    await waitForSelector(cdp, "body");
    await cdp.sleep(800);

    // Open target book if we're on the library shelf
    const inReader = await cdp.eval(`Boolean(document.querySelector('input[aria-label="跳转页码"]'))`);
    if (!inReader) {
      const opened = await cdp.eval(`(() => {
        const cards = Array.from(document.querySelectorAll("article, section, li, div")).filter((el) => {
          const txt = el.textContent || "";
          return txt.includes(${JSON.stringify(args.bookMatch)}) && (txt.includes("继续阅读") || txt.includes("开始阅读"));
        });
        cards.sort((a, b) => a.textContent.length - b.textContent.length);
        const card = cards[0];
        if (!card) return false;
        const btn = Array.from(card.querySelectorAll("button")).find((b) => {
          const t = b.textContent || "";
          return t.includes("继续阅读") || t.includes("开始阅读");
        });
        if (!btn) return false;
        btn.scrollIntoView({ block: "center" });
        btn.click();
        return true;
      })()`);
      assert(opened, `Could not find open button for book matching "${args.bookMatch}"`);
      await waitForSelector(cdp, 'input[aria-label="跳转页码"]');
    }
    // Switch to Reflow mode
    const reflowActive = await cdp.eval(`(() => {
      const btn = Array.from(document.querySelectorAll('button')).find(b => b.textContent.trim() === '重排');
      return btn ? btn.getAttribute('aria-pressed') : null;
    })()`);
    if (reflowActive !== "true") {
      await cdp.clickByText('button', '重排');
    }
    await waitForSelector(cdp, ".reflow-desk [data-reflow-page]");
    await ensureBothSidebarsExpanded(cdp);
    await cdp.sleep(600);

    // Ensure QA tab is visible on right sidebar so rightPage is observable
    await cdp.eval(`(() => {
      const qaTab = Array.from(document.querySelectorAll('button[role="tab"], aside button')).find((b) => (b.textContent || "").includes("问答"));
      if (qaTab) qaTab.click();
    })()`);
    await cdp.sleep(200);

    // === 1. Primary sequence at 1600x693 (both sidebars expanded) ===
    console.log("\n=== Suite A: 1600x693 Both Sidebars Expanded (Primary Sequence) ===");
    for (const pg of [45, 113, 115, 116, 150, 45]) {
      await measureJump(cdp, `1600x693 seq`, pg, failures);
      if (args.shotsDir && pg === 45) {
        await cdp.screenshot(path.join(args.shotsDir, "p45_desktop_paper.png"));
      }
      if (args.shotsDir && pg === 113) {
        await cdp.screenshot(path.join(args.shotsDir, "p113_desktop_paper.png"));
      }
      if (args.shotsDir && pg === 116) {
        await cdp.screenshot(path.join(args.shotsDir, "p116_desktop_paper.png"));
      }
    }

    // === 2. Check P2 p.113 heading hierarchy & superscript ===
    console.log("\n=== Suite B: p.113 Heading Hierarchy & Superscript Footnote ===");
    await measureJump(cdp, "p113-check", 113, failures);
    const p113Info = await cdp.eval(`(() => {
      const sec = document.querySelector('[data-reflow-page="113"]');
      if (!sec) return null;
      const headings = Array.from(sec.querySelectorAll("h2, h3, h4")).map((h) => ({
        tag: h.tagName,
        text: h.textContent.trim(),
        hasSup: Boolean(h.querySelector("sup, .reflow-noteref")),
        supText: (h.querySelector("sup, .reflow-noteref")?.textContent || "").trim(),
      }));
      const tables = sec.querySelectorAll("table").length;
      const fakeIvIx = headings.some((h) => h.text.includes("IV") && h.text.includes("IX"));
      return { headings, tables, fakeIvIx };
    })()`);
    console.log("p113 headings:", JSON.stringify(p113Info));
    if (
      !p113Info ||
      p113Info.headings.length !== 2 ||
      !p113Info.headings[0].text.includes("Stellenkonkordanzen") ||
      p113Info.headings[0].text.includes("I. Schelling") ||
      !p113Info.headings[1].text.includes("I. Schelling") ||
      !p113Info.headings[1].hasSup ||
      p113Info.headings[1].supText !== "1" ||
      p113Info.tables < 1 ||
      p113Info.fakeIvIx
    ) {
      failures.push(`P2 p.113 heading hierarchy failed: ${JSON.stringify(p113Info)}`);
      console.log("[FAIL] P2 p.113 heading hierarchy");
    } else {
      console.log("[PASS] P2 p.113 heading hierarchy & superscript '1'");
    }

    // === 3. TOC & Tooltip regression ===
    console.log("\n=== Suite C: TOC (14 entries) & Tooltip ===");
    const tocCheck = await cdp.eval(`(() => {
      const tocAside = Array.from(document.querySelectorAll("aside")).find((a) => a.querySelector('button[aria-label="重新识别章节目录"]')) || document.querySelector("aside");
      const btns = Array.from(tocAside ? tocAside.querySelectorAll("button") : []).filter((b) => {
        const idx = b.querySelector(".font-index");
        return idx && /^\\d+$/.test((idx.textContent || "").trim());
      });
      const texts = btns.map((b) => b.textContent.replace(/\\s+/g, " ").trim());
      return {
        count: texts.length,
        texts,
        hasVorwort: texts.some((t) => t.includes("Vorwort") && t.includes("7")),
        hasText31: texts.some((t) => t.includes("Text") && t.includes("31")),
        hasKonk: texts.some((t) => t.includes("Stellenkonkordanzen") && t.includes("113")),
        hasSiglen: texts.some((t) => t.includes("Verzeichnis der Siglen") && t.includes("183")),
        hasFake: texts.some((t) => t.includes("IX 344") || t.includes("IV IX")),
      };
    })()`);
    if (tocCheck.count !== 14 || !tocCheck.hasVorwort || !tocCheck.hasText31 || !tocCheck.hasKonk || !tocCheck.hasSiglen || tocCheck.hasFake) {
      failures.push(`TOC check failed: ${JSON.stringify(tocCheck)}`);
      console.log("[FAIL] TOC check:", JSON.stringify(tocCheck));
    } else {
      console.log(`[PASS] TOC check (${tocCheck.count} entries, 0 fake)`);
    }
    const reparseSel = 'button[aria-label="重新识别章节目录"]';
    const hasReparse = await cdp.eval(`Boolean(document.querySelector(${JSON.stringify(reparseSel)}))`);
    if (hasReparse) {
      await cdp.hoverElement(reparseSel);
      await cdp.sleep(220);
      const tipInfo = await cdp.eval(`(() => {
        const btn = document.querySelector(${JSON.stringify(reparseSel)});
        const tip = document.getElementById("toc-reparse-tip");
        const sidebar = btn?.closest("aside");
        if (!btn || !tip || !sidebar) return null;
        const tr = tip.getBoundingClientRect();
        const sr = sidebar.getBoundingClientRect();
        return {
          hasNativeTitle: btn.hasAttribute("title"),
          text: tip.textContent.trim(),
          opacity: Number(getComputedStyle(tip).opacity),
          clippedLeft: tr.left < sr.left - 1,
          clippedRight: tr.right > sr.right + 1,
        };
      })()`);
      if (!tipInfo || tipInfo.hasNativeTitle || tipInfo.opacity < 0.9 || tipInfo.clippedLeft || tipInfo.clippedRight) {
        failures.push(`TOC tooltip check failed: ${JSON.stringify(tipInfo)}`);
        console.log("[FAIL] TOC tooltip:", JSON.stringify(tipInfo));
      } else {
        console.log("[PASS] TOC tooltip fast & zero-clipping:", JSON.stringify(tipInfo));
      }
      if (args.shotsDir) {
        await cdp.screenshot(path.join(args.shotsDir, "toc_tooltip_paper.png"));
      }
      await cdp.send("Input.dispatchMouseEvent", { type: "mouseMoved", x: 600, y: 300 });
    }

    // === 4. p.45 critical edition regression ===
    console.log("\n=== Suite D: p.45 Critical Edition Regression ===");
    await measureJump(cdp, "p45-regression", 45, failures);
    const p45Check = await cdp.eval(`(() => {
      const sec = document.querySelector('[data-reflow-page="45"]');
      if (!sec) return null;
      const allParas = Array.from(sec.querySelectorAll("p")).map((p) => p.textContent.trim());
      const hasFolio37 = allParas.some((t) => t === "37");
      const asidePs = Array.from(sec.querySelectorAll("aside.reflow-footnotes p")).map((p) => p.textContent.trim());
      const apparatus = asidePs.filter((t) => /^\\d+(?:-\\d+)?\\s+[^\\]]+\\]/.test(t));
      return { hasFolio37, apparatus, footnoteCount: asidePs.length };
    })()`);
    const expectedHeads = ["1 die]", "3 ihre]", "5 also]", "7 sie]", "9-10 Entstandnes u.]", "14 eine]", "19 nur]", "22 Form]"];
    const p45Ok =
      p45Check &&
      !p45Check.hasFolio37 &&
      p45Check.apparatus.length === 8 &&
      expectedHeads.every((h, i) => p45Check.apparatus[i].startsWith(h)) &&
      p45Check.apparatus[4].includes("Vcrlohrengchendcs überhaupt") &&
      !p45Check.apparatus[5].includes("Vcrlohrengchendcs überhaupt");
    if (!p45Ok) {
      failures.push(`p.45 check failed: ${JSON.stringify(p45Check)}`);
      console.log("[FAIL] p.45 critical edition:", JSON.stringify(p45Check));
    } else {
      console.log("[PASS] p.45 critical edition (8 apparatus rows, exact order, folio 37 filtered)");
    }

    // === 5. p.115 & p.116 table regression ===
    console.log("\n=== Suite E: p.115 & p.116 Multi-column Tables ===");
    await measureJump(cdp, "p115-regression", 115, failures);
    const p115Check = await cdp.eval(`(() => {
      const sec = document.querySelector('[data-reflow-page="115"]');
      if (!sec) return null;
      const rows = Array.from(sec.querySelectorAll("tr")).map((tr) => ({
        text: (tr.textContent || "").replace(/\\s+/g, " ").trim(),
        cells: Array.from(tr.children).map((el) => ({
          tag: el.tagName,
          text: el.textContent.trim(),
          fw: Number(getComputedStyle(el).fontWeight),
        })),
      }));
      const dataRow3929 = rows.find((r) => r.text.includes("39, 29"));
      const hasFolio107 = Array.from(sec.querySelectorAll("p, td")).some((el) => el.textContent.trim() === "107");
      return { dataRow3929, hasFolio107 };
    })()`);
    const p115Ok =
      p115Check &&
      !p115Check.hasFolio107 &&
      p115Check.dataRow3929 &&
      p115Check.dataRow3929.cells.every((c) => c.tag === "TD" && c.fw < 600);
    if (!p115Ok) {
      failures.push(`p.115 table check failed: ${JSON.stringify(p115Check)}`);
      console.log("[FAIL] p.115 table:", JSON.stringify(p115Check));
    } else {
      console.log("[PASS] p.115 table (39, 29 row is normal TD weight <600, real header allowed, folio 107 filtered)");
    }

    // === 6. Compact viewport 1180x620 primary sequence + table horizontal scroll ===
    console.log("\n=== Suite F: 1180x620 Compact Viewport ===");
    await cdp.setViewport(1180, 620);
    await ensureBothSidebarsExpanded(cdp);
    for (const pg of [45, 113, 115, 116, 150, 45]) {
      await measureJump(cdp, `1180x620 seq`, pg, failures);
    }
    await measureJump(cdp, "1180x620 p116-scroll", 116, failures);
    const p116Scroll = await cdp.eval(`(() => {
      const sec = document.querySelector('[data-reflow-page="116"]');
      const desk = document.querySelector('.reflow-desk');
      const wrap = sec?.querySelector('.reflow-table-wrap');
      const tbl = sec?.querySelector('.reflow-table');
      if (!sec || !desk || !wrap || !tbl) return null;
      const beforeY = desk.scrollTop;
      const thTexts = Array.from(tbl.querySelectorAll('th')).map(t => t.textContent.trim());
      const thLineWraps = Array.from(tbl.querySelectorAll('th')).map(t => {
        const range = document.createRange();
        range.selectNodeContents(t);
        const rects = Array.from(range.getClientRects()).filter(r => r.width > 1);
        return { text: t.textContent.trim(), lines: rects.length };
      });
      wrap.scrollLeft = wrap.scrollWidth;
      const afterLeft = wrap.scrollLeft;
      const afterY = desk.scrollTop;
      wrap.scrollLeft = 0;
      return {
        wrapW: Math.round(wrap.clientWidth),
        tblW: Math.round(tbl.scrollWidth),
        maxScrollLeft: Math.round(wrap.scrollWidth - wrap.clientWidth),
        afterLeft: Math.round(afterLeft),
        deskScrollDrift: Math.round(afterY - beforeY),
        docOverflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
        thTexts,
        thLineWraps,
      };
    })()`);
    console.log("p116 compact table:", JSON.stringify(p116Scroll));
    const bipontiBroken = p116Scroll?.thLineWraps?.some((h) => /Bipontina|Schelling|Burnet/i.test(h.text) && h.lines > 1);
    if (!p116Scroll || p116Scroll.docOverflow > 0 || bipontiBroken || Math.abs(p116Scroll.deskScrollDrift) > 1 || (p116Scroll.maxScrollLeft > 0 && p116Scroll.afterLeft <= 0)) {
      failures.push(`p.116 compact table check failed: ${JSON.stringify(p116Scroll)}`);
      console.log("[FAIL] p.116 compact table");
    } else {
      console.log("[PASS] p.116 compact table (no mid-word wrap, container scroll only, zero vertical drift)");
    }
    if (args.shotsDir) {
      await cdp.screenshot(path.join(args.shotsDir, "p116_compact_1180x620.png"));
    }

    // === 7. Extra sequences: forward/backward far jumps, repeat same page, rapid sequence, manual wheel ===
    console.log("\n=== Suite G: Forward/Backward, Repeat, Rapid & Manual Wheel ===");
    await cdp.setViewport(1600, 693);
    for (const pg of [10, 160, 31, 180, 7]) {
      await measureJump(cdp, "far-jump", pg, failures);
    }
    // Repeat jump after scrolling away from p.113
    await measureJump(cdp, "repeat-setup", 113, failures);
    await cdp.dispatchWheel(".reflow-desk", 0, 500);
    await cdp.sleep(400);
    await measureJump(cdp, "repeat-after-scroll", 113, failures);
    await measureJump(cdp, "repeat-inplace", 113, failures);

    // Rapid jump sequence (latest wins: 45 -> 150 -> 80)
    await cdp.enterPageNumber(45);
    await cdp.sleep(70);
    await cdp.enterPageNumber(150);
    await cdp.sleep(70);
    await measureJump(cdp, "rapid-final-80", 80, failures);

    // Manual wheel immediately after jump (must NOT snap back to p.150 top)
    await cdp.enterPageNumber(150);
    await cdp.sleep(160);
    await cdp.dispatchWheel(".reflow-desk", 0, 650);
    await cdp.sleep(250);
    const afterWheelImmediate = await sampleReaderState(cdp, 150);
    await cdp.sleep(1500);
    const afterWheelSettled = await sampleReaderState(cdp, 150);
    const stayedScrolled = afterWheelSettled.scrollTop > 120 && Math.abs(afterWheelSettled.scrollTop - afterWheelImmediate.scrollTop) < 80;
    const wheelSynced = Number(afterWheelSettled.topBarPage) === afterWheelSettled.visiblePage;
    console.log(
      `[${stayedScrolled && wheelSynced ? "PASS" : "FAIL"}] manual-wheel-after-jump | imm=(scroll=${afterWheelImmediate.scrollTop}, vis=${afterWheelImmediate.visiblePage}, bar=${afterWheelImmediate.topBarPage}) | settled=(scroll=${afterWheelSettled.scrollTop}, vis=${afterWheelSettled.visiblePage}, bar=${afterWheelSettled.topBarPage})`
    );
    if (!stayedScrolled || !wheelSynced) {
      failures.push(`manual-wheel-after-jump failed: imm=${JSON.stringify(afterWheelImmediate)}, settled=${JSON.stringify(afterWheelSettled)}`);
    }

    // Load earlier button stability (sample the anchor page AFTER scrolling button into view)
    await measureJump(cdp, "load-earlier-setup", 113, failures);
    const earlierBtnPos = await cdp.eval(`(() => {
      const btn = Array.from(document.querySelectorAll('.reflow-desk button')).find(el => (el.textContent || '').includes('加载前几页'));
      if (!btn) return null;
      btn.scrollIntoView({ block: "nearest" });
      const r = btn.getBoundingClientRect();
      return { x: r.left + r.width / 2, y: r.top + r.height / 2 };
    })()`);
    if (earlierBtnPos) {
      await cdp.sleep(120);
      const beforeAnchor = await sampleReaderState(cdp, 111);
      const anchorPage = beforeAnchor.visiblePage || 111;
      const beforeSnap = await sampleReaderState(cdp, anchorPage);
      await cdp.send("Input.dispatchMouseEvent", { type: "mousePressed", x: earlierBtnPos.x, y: earlierBtnPos.y, button: "left", clickCount: 1 });
      await cdp.send("Input.dispatchMouseEvent", { type: "mouseReleased", x: earlierBtnPos.x, y: earlierBtnPos.y, button: "left", clickCount: 1 });
      await cdp.sleep(1200);
      const afterEarlier = await sampleReaderState(cdp, anchorPage);
      const drift = afterEarlier.targetRelTop !== null && beforeSnap.targetRelTop !== null ? Math.round((afterEarlier.targetRelTop - beforeSnap.targetRelTop) * 10) / 10 : null;
      const okEarlier = afterEarlier.visiblePage === anchorPage && drift !== null && Math.abs(drift) <= 20;
      console.log(`[${okEarlier ? "PASS" : "FAIL"}] load-earlier-stability (anchor p.${anchorPage}) | before=(rel=${beforeSnap.targetRelTop}, rng=${beforeSnap.loadedRange}) | after=(rel=${afterEarlier.targetRelTop}, rng=${afterEarlier.loadedRange}, drift=${drift})`);
      if (!okEarlier) failures.push(`load-earlier-stability failed: anchor=${anchorPage}, drift=${drift}, vis=${afterEarlier.visiblePage}`);
    }

    // === 8. Dark theme + collapsed sidebars ===
    console.log("\n=== Suite H: Dark Theme & Collapsed Sidebars ===");
    await cdp.eval(`(() => {
      const btn = Array.from(document.querySelectorAll("header button")).find((b) => {
        const l = (b.getAttribute("aria-label") || "") + (b.getAttribute("title") || "");
        return l.includes("主题") || l.includes("深色") || l.includes("夜间") || l.includes("纸感");
      });
      if (btn) btn.click();
    })()`);
    await cdp.sleep(200);
    await measureJump(cdp, "dark-p113", 113, failures);
    if (args.shotsDir) {
      await cdp.screenshot(path.join(args.shotsDir, "p113_desktop_dark.png"));
    }
    // Collapse both sidebars
    await cdp.clickCenter('button[aria-label="目录"]');
    await cdp.eval(`(() => {
      const btn = Array.from(document.querySelectorAll("header button")).find((b) => {
        const a = b.getAttribute("aria-label") || "";
        const t = b.getAttribute("title") || "";
        return a.includes("伴读") || a.includes("侧栏") || t.includes("折叠/展开右栏") || t.includes("伴读面板");
      });
      if (btn) btn.click();
    })()`);
    await cdp.sleep(200);
    await measureJump(cdp, "collapsed-dark-p150", 150, failures);
    // Restore theme & sidebars
    await cdp.eval(`(() => {
      const btn = Array.from(document.querySelectorAll("header button")).find((b) => {
        const l = (b.getAttribute("aria-label") || "") + (b.getAttribute("title") || "");
        return l.includes("主题") || l.includes("深色") || l.includes("夜间") || l.includes("纸感");
      });
      if (btn) btn.click();
    })()`);
    await ensureBothSidebarsExpanded(cdp);

    if (consoleErrors.length) failures.push(`Console errors: ${consoleErrors.join(" | ")}`);
    if (pageErrors.length) failures.push(`Page errors: ${pageErrors.join(" | ")}`);

    console.log(`\n=== SUMMARY: ${failures.length} failure(s), consoleErrors=${consoleErrors.length}, pageErrors=${pageErrors.length} ===`);
    if (failures.length) {
      for (const f of failures) console.log(" - " + f);
      process.exitCode = 1;
    } else {
      console.log("PASS reflowFarJump real-Chrome E2E");
    }
  } finally {
    cdp?.close();
    chrome.kill("SIGTERM");
    try {
      fs.rmSync(userDataDir, { recursive: true, force: true });
    } catch {
      // ignore cleanup errors
    }
  }
}

run().catch((err) => {
  console.error("FATAL:", err);
  process.exit(1);
});
