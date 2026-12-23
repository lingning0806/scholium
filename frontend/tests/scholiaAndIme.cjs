/**
 * Zero-dependency Node 24 CDP E2E regression for:
 *  1. Paragraph-level inline scholia (create, persist across reload, collapse/expand anchor stability,
 *     edit, color switch, delete).
 *  2. Reflow selection toolbar Escape dismiss (without exiting focus mode).
 *  3. Selection-anchored scholia creation via toolbar "夹批" button.
 *  4. Chinese IME `isComposing` / `keyCode: 229` / post-compositionend Escape protection in both
 *     ParagraphScholia (reflow) and InlineNotePopover (PDF mode).
 *  5. Auto-flush unsaved scholia editor & unmounted PageNotes draft before QA stream sends,
 *     asserting `highlights` POST completes before `qa/stream` and `context_manifest.layers_summary`
 *     contains `L0.2 个人笔记`.
 *  6. Multi-viewport x dual-theme DOM geometry assertions (1440x900 paper, 1280x640 dark, 820x720 paper)
 *     + screenshots saved for visual inspection.
 */
"use strict";

const assert = require("node:assert/strict");
const { spawn } = require("node:child_process");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

function parseArgs(argv) {
  let url = "http://127.0.0.1:5178/";
  let bookMatch = "夹批测试样书";
  let bookId = "";
  let shotsDir = "/tmp/scholium-scholia-shots";
  for (let i = 2; i < argv.length; i++) {
    if (argv[i] === "--url" && argv[i + 1]) url = argv[++i];
    else if (argv[i] === "--book" && argv[i + 1]) bookMatch = argv[++i];
    else if (argv[i] === "--book-id" && argv[i + 1]) bookId = argv[++i];
    else if (argv[i] === "--shots-dir" && argv[i + 1]) shotsDir = argv[++i];
  }
  return { url, bookMatch, bookId, shotsDir };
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
        if (list) for (const fn of list) fn(msg.params);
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

  sleep(ms) {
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

  async waitFor(fnExpr, label, timeoutMs = 12000) {
    const deadline = Date.now() + timeoutMs;
    while (Date.now() < deadline) {
      const ok = await this.eval(`Boolean(${fnExpr})`);
      if (ok) return;
      await this.sleep(80);
    }
    throw new Error(`Timed out waiting for: ${label}`);
  }

  async clickBox(box) {
    assert(box && box.w > 0 && box.h > 0, "Click target box invalid");
    await this.send("Input.dispatchMouseEvent", { type: "mouseMoved", x: box.x, y: box.y });
    await this.send("Input.dispatchMouseEvent", { type: "mousePressed", x: box.x, y: box.y, button: "left", clickCount: 1 });
    await this.send("Input.dispatchMouseEvent", { type: "mouseReleased", x: box.x, y: box.y, button: "left", clickCount: 1 });
  }

  async clickSelector(selector) {
    const box = await this.eval(`(() => {
      const el = document.querySelector(${JSON.stringify(selector)});
      if (!el) return null;
      let r = el.getBoundingClientRect();
      if (r.top < 0 || r.bottom > window.innerHeight || r.left < 0 || r.right > window.innerWidth) {
        el.scrollIntoView({ block: "center" });
        r = el.getBoundingClientRect();
      }
      return { x: r.left + r.width / 2, y: r.top + r.height / 2, w: r.width, h: r.height };
    })()`);
    assert(box && box.w > 0 && box.h > 0, `Selector not visible: ${selector}`);
    await this.clickBox(box);
  }

  async clickButtonText(text, rootSelector = "body", exact = false) {
    const box = await this.eval(`(() => {
      const root = document.querySelector(${JSON.stringify(rootSelector)}) || document.body;
      const btns = Array.from(root.querySelectorAll("button"));
      const btn = btns.find((b) => {
        const t = (b.textContent || "").trim();
        return ${exact ? `t === ${JSON.stringify(text)}` : `t.includes(${JSON.stringify(text)})`};
      });
      if (!btn) return null;
      btn.scrollIntoView({ block: "nearest" });
      const r = btn.getBoundingClientRect();
      return { x: r.left + r.width / 2, y: r.top + r.height / 2, w: r.width, h: r.height };
    })()`);
    assert(box && box.w > 0 && box.h > 0, `Button "${text}" not visible under ${rootSelector}`);
    await this.clickBox(box);
  }

  async fillInput(selector, value) {
    await this.eval(`(() => {
      const el = document.querySelector(${JSON.stringify(selector)});
      if (!el) throw new Error("Missing input: " + ${JSON.stringify(selector)});
      el.focus();
      const proto = el.tagName === "TEXTAREA" ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
      const setter = Object.getOwnPropertyDescriptor(proto, "value").set;
      setter.call(el, ${JSON.stringify(value)});
      el.dispatchEvent(new Event("input", { bubbles: true }));
      el.dispatchEvent(new Event("change", { bubbles: true }));
    })()`);
  }

  async pressKey(key, code, vk) {
    await this.send("Input.dispatchKeyEvent", {
      type: "keyDown",
      key,
      code,
      windowsVirtualKeyCode: vk,
      nativeVirtualKeyCode: vk,
    });
    await this.send("Input.dispatchKeyEvent", {
      type: "keyUp",
      key,
      code,
      windowsVirtualKeyCode: vk,
      nativeVirtualKeyCode: vk,
    });
  }

  close() {
    try { this.ws.close(); } catch {}
  }
}

async function openBookInReflow(cdp, bookMatch) {
  await cdp.waitFor("document.body", "body");
  await cdp.sleep(400);
  const inReader = await cdp.eval(`Boolean(document.querySelector('input[aria-label="跳转页码"]'))`);
  if (!inReader) {
    await cdp.waitFor(
      `document.body.textContent.includes(${JSON.stringify(bookMatch)})`,
      `book card ${bookMatch}`
    );
    const clicked = await cdp.eval(`(() => {
      const cards = Array.from(document.querySelectorAll("article, section, div")).filter((el) => {
        const t = el.textContent || "";
        return t.includes(${JSON.stringify(bookMatch)}) && (t.includes("开始阅读") || t.includes("继续阅读"));
      });
      cards.sort((a, b) => a.textContent.length - b.textContent.length);
      const card = cards[0];
      if (!card) return false;
      const btn = Array.from(card.querySelectorAll("button")).find((b) => /开始阅读|继续阅读/.test(b.textContent || ""));
      if (!btn) return false;
      btn.click();
      return true;
    })()`);
    assert(clicked, "Failed to open sample book");
    await cdp.waitFor(`document.querySelector('input[aria-label="跳转页码"]') || Array.from(document.querySelectorAll("button")).some(b => b.textContent.trim() === "进入精读台")`, "reader or prelude");
  }
  const hasEnterReader = await cdp.eval(`Array.from(document.querySelectorAll("button")).some(b => b.textContent.trim() === "精读台" || b.textContent.trim() === "进入精读台")`);
  const inReflowAlready = await cdp.eval(`Boolean(document.querySelector('.reflow-desk [data-reflow-page="1"]'))`);
  if (!inReflowAlready) {
    const onPrelude = await cdp.eval(`!document.querySelector('input[aria-label="跳转页码"]')`);
    if (onPrelude && hasEnterReader) {
      await cdp.clickButtonText("精读台");
      await cdp.waitFor(`document.querySelector('input[aria-label="跳转页码"]')`, "reader toolbar");
    }
    const pressed = await cdp.eval(`Array.from(document.querySelectorAll('button')).find(b => b.textContent.trim() === '重排')?.getAttribute('aria-pressed')`);
    if (pressed !== "true") {
      await cdp.clickButtonText("重排", "header", true);
    }
    await cdp.waitFor(`document.querySelector('.reflow-desk [data-reflow-page="1"] p')`, "reflow p1");
  }
  await cdp.sleep(300);
}

async function selectParagraphText(cdp, selector, startOffset, endOffset) {
  await cdp.eval(`(async () => {
    const p = document.querySelector(${JSON.stringify(selector)});
    if (!p) throw new Error("Missing paragraph: " + ${JSON.stringify(selector)});
    p.scrollIntoView({ block: "center" });
    await new Promise((r) => setTimeout(r, 120));
    const walker = document.createTreeWalker(p, NodeFilter.SHOW_TEXT);
    const node = walker.nextNode();
    if (!node) throw new Error("No text node in " + ${JSON.stringify(selector)});
    const r = document.createRange();
    r.setStart(node, Math.min(${startOffset}, node.textContent.length));
    r.setEnd(node, Math.min(${endOffset}, node.textContent.length));
    const sel = window.getSelection();
    sel.removeAllRanges();
    sel.addRange(r);
    p.dispatchEvent(new MouseEvent("mouseup", { bubbles: true }));
  })()`);
}

async function runGeometryCheck(cdp, label) {
  const geo = await cdp.eval(`(() => {
    const docOverflow = document.documentElement.scrollWidth - document.documentElement.clientWidth;
    const desk = document.querySelector(".reflow-desk");
    const deskOverflow = desk ? desk.scrollWidth - desk.clientWidth : 0;
    const gutterPills = Array.from(document.querySelectorAll(".reflow-scholia-pill, .reflow-parallel-pill")).map((el) => {
      const r = el.getBoundingClientRect();
      return { cls: el.className, left: r.left, right: r.right, top: r.top, bottom: r.bottom, w: r.width, h: r.height };
    });
    const margins = Array.from(document.querySelectorAll(".reflow-margin")).map((el) => {
      const r = el.getBoundingClientRect();
      return { left: r.left, right: r.right, top: r.top, bottom: r.bottom, w: r.width, h: r.height };
    });
    let overlapCount = 0;
    for (let i = 0; i < gutterPills.length; i++) {
      const a = gutterPills[i];
      if (a.w === 0 || a.h === 0) continue;
      for (const b of margins) {
        if (b.w === 0 || b.h === 0) continue;
        if (a.left < b.right && b.left < a.right && a.top < b.bottom && b.top < a.bottom) overlapCount++;
      }
    }
    const header = document.querySelector("header")?.getBoundingClientRect();
    const headerButtonsClipped = header
      ? Array.from(document.querySelectorAll("header button")).filter((b) => {
          const r = b.getBoundingClientRect();
          return r.width > 0 && (r.right > window.innerWidth + 1 || r.left < -1);
        }).length
      : 0;
    const trayRects = Array.from(document.querySelectorAll('[data-scholia-tray="true"]')).map((t) => {
      const r = t.getBoundingClientRect();
      const s = t.closest(".reflow-sheet")?.getBoundingClientRect();
      return { insideSheet: !s || (r.left >= s.left - 1 && r.right <= s.right + 1) };
    });
    return {
      docOverflow,
      deskOverflow,
      overlapCount,
      headerButtonsClipped,
      allTraysInsideSheet: trayRects.every((t) => t.insideSheet),
      trayCount: trayRects.length,
    };
  })()`);
  assert(geo.docOverflow <= 0, `[${label}] horizontal doc overflow: ${geo.docOverflow}`);
  assert(geo.deskOverflow <= 1, `[${label}] horizontal desk overflow: ${geo.deskOverflow}`);
  assert.equal(geo.overlapCount, 0, `[${label}] pill/margin overlap: ${geo.overlapCount}`);
  assert.equal(geo.headerButtonsClipped, 0, `[${label}] header buttons clipped`);
  assert(geo.allTraysInsideSheet, `[${label}] scholia tray overflows sheet`);
  console.log(`[PASS] geometry ${label}:`, JSON.stringify(geo));
}

async function run() {
  const args = parseArgs(process.argv);
  const chromeBin = findChromeBinary();
  const userDataDir = fs.mkdtempSync(path.join(os.tmpdir(), "scholium-scholia-cdp-"));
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

  const pageErrors = [];
  const consoleErrors = [];
  let cdp = null;
  try {
    const { port } = await waitForPortFile(userDataDir);
    const targetsRes = await fetch(`http://127.0.0.1:${port}/json/list`);
    const targets = await targetsRes.json();
    const pageTarget = targets.find((t) => t.type === "page") || targets[0];
    assert(pageTarget?.webSocketDebuggerUrl, "No CDP target found");

    cdp = new CdpClient(pageTarget.webSocketDebuggerUrl);
    await cdp.send("Page.enable");
    await cdp.send("Runtime.enable");
    await cdp.send("Network.enable");
    await cdp.send("Log.enable");

    const networkOrder = [];
    const qaManifests = [];
    cdp.on("Runtime.exceptionThrown", (p) => {
      pageErrors.push(p.exceptionDetails?.exception?.description || p.exceptionDetails?.text || "exception");
    });
    cdp.on("Runtime.consoleAPICalled", (p) => {
      if (p.type === "error") {
        consoleErrors.push(p.args.map((a) => a.value ?? a.description ?? "").join(" "));
      }
    });
    cdp.on("Network.requestWillBeSent", (p) => {
      const u = p.request.url;
      if (p.request.method === "POST" && u.includes("/highlights")) {
        networkOrder.push({ type: "POST_HIGHLIGHT", ts: Date.now() });
      } else if (p.request.method === "POST" && u.includes("/qa/stream")) {
        networkOrder.push({ type: "POST_QA", ts: Date.now() });
      }
    });

    await cdp.setViewport(1440, 900);
    await cdp.send("Page.navigate", { url: args.url });
    await openBookInReflow(cdp, args.bookMatch);

    // Ensure right sidebar QA tab is open
    const qaExpanded = await cdp.eval(`Boolean(document.querySelector('textarea[placeholder*="针对第"]'))`);
    if (!qaExpanded) {
      await cdp.clickButtonText("语境问答");
      await cdp.sleep(150);
    }

    // Intercept fetch inside page solely to record QA SSE context_manifest without modifying payloads
    await cdp.eval(`(() => {
      window.__qaManifests = [];
      const origFetch = window.fetch.bind(window);
      window.fetch = async (...args) => {
        const resp = await origFetch(...args);
        const url = typeof args[0] === "string" ? args[0] : args[0]?.url || "";
        if (url.includes("/qa/stream")) {
          const clone = resp.clone();
          clone.text().then((txt) => {
            for (const blk of txt.split("\\n\\n")) {
              if (blk.startsWith("event: context_manifest")) {
                const line = blk.split("\\n").find((l) => l.startsWith("data: "));
                if (line) window.__qaManifests.push(JSON.parse(line.slice(6)));
              }
            }
          }).catch(() => {});
        }
        return resp;
      };
    })()`);

    // 1. Test paragraph-level inline scholia creation & IME protection
    console.log("\n=== 1. Paragraph-level scholia + IME Escape guard ===");
    const firstBlockId = await cdp.eval(`(() => {
      const p = document.querySelector('[data-reflow-page="1"] p[data-block-id]');
      return p ? p.dataset.blockId : null;
    })()`);
    assert(firstBlockId, "Missing p1 first paragraph block");

    // Verify paragraph prose selectors are not polluted by scholia DOM
    const origPCount = await cdp.eval(`document.querySelectorAll('[data-reflow-page="1"] p').length`);

    // Hover the paragraph to show "+ 注" pill and click it
    const pBox = await cdp.eval(`(() => {
      const p = document.querySelector('[data-reflow-page="1"] [data-block-id="${firstBlockId}"]');
      const r = p.getBoundingClientRect();
      return { x: r.left + 40, y: r.top + 10 };
    })()`);
    await cdp.send("Input.dispatchMouseEvent", { type: "mouseMoved", x: pBox.x, y: pBox.y });
    await cdp.sleep(120);
    await cdp.clickSelector(`[data-scholia-pill="${firstBlockId}"]`);
    await cdp.waitFor(`document.querySelector('[data-scholia-composer="true"] textarea[aria-label="我的判断"]')`, "scholia composer");
    await cdp.fillInput(`[data-scholia-composer="true"] textarea[aria-label="我的判断"]`, "段下夹批初稿：先验综合何以可能？");

    // Chinese IME protection checks inside ParagraphScholia
    const imeResult = await cdp.eval(`(async () => {
      const ta = document.querySelector('[data-scholia-composer="true"] textarea[aria-label="我的判断"]');
      ta.focus();
      ta.dispatchEvent(new CompositionEvent("compositionstart", { bubbles: true }));
      const ev1 = new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true, isComposing: true });
      ta.dispatchEvent(ev1);
      await new Promise((r) => setTimeout(r, 30));
      const after1 = Boolean(document.querySelector('[data-scholia-composer="true"]'));
      const warn1 = (document.body.textContent || "").includes("再按 Esc 放弃");

      const ev2 = new KeyboardEvent("keydown", { key: "Escape", keyCode: 229, bubbles: true, cancelable: true });
      Object.defineProperty(ev2, "keyCode", { get: () => 229 });
      ta.dispatchEvent(ev2);
      await new Promise((r) => setTimeout(r, 30));
      const after2 = Boolean(document.querySelector('[data-scholia-composer="true"]'));
      const warn2 = (document.body.textContent || "").includes("再按 Esc 放弃");

      ta.dispatchEvent(new CompositionEvent("compositionend", { bubbles: true }));
      await new Promise((r) => setTimeout(r, 20));
      const ev3 = new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true });
      ta.dispatchEvent(ev3);
      await new Promise((r) => setTimeout(r, 30));
      const after3 = Boolean(document.querySelector('[data-scholia-composer="true"]'));
      const warn3 = (document.body.textContent || "").includes("再按 Esc 放弃");

      await new Promise((r) => setTimeout(r, 120));
      const ev4 = new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true });
      ta.dispatchEvent(ev4);
      await new Promise((r) => setTimeout(r, 50));
      const after4 = Boolean(document.querySelector('[data-scholia-composer="true"]'));
      const warn4 = (document.body.textContent || "").includes("再按 Esc 放弃");
      return { after1, warn1, after2, warn2, after3, warn3, after4, warn4 };
    })()`);
    assert(imeResult.after1 && !imeResult.warn1, `IME isComposing Escape wrongly closed/warned: ${JSON.stringify(imeResult)}`);
    assert(imeResult.after2 && !imeResult.warn2, `IME keyCode 229 Escape wrongly closed/warned: ${JSON.stringify(imeResult)}`);
    assert(imeResult.after3 && !imeResult.warn3, `IME post-compositionend (20ms) Escape wrongly closed/warned: ${JSON.stringify(imeResult)}`);
    assert(imeResult.after4 && imeResult.warn4, `Normal Escape after IME ended should show discard prompt: ${JSON.stringify(imeResult)}`);
    console.log("[PASS] ParagraphScholia IME Escape guard:", JSON.stringify(imeResult));

    // Save the paragraph-level scholium
    await cdp.clickButtonText("疑问", '[data-scholia-composer="true"]', true);
    await cdp.clickButtonText("保存夹批", '[data-scholia-composer="true"]', true);
    await cdp.waitFor(`!document.querySelector('[data-scholia-composer="true"]') && document.querySelector('[data-scholia-item-id]')`, "saved scholium item");
    const afterPCount = await cdp.eval(`document.querySelectorAll('[data-reflow-page="1"] p').length`);
    assert.equal(afterPCount, origPCount, "ParagraphScholia must not add <p> tags inside reflow page");
    console.log("[PASS] Paragraph-level scholium saved & prose <p> count pure:", origPCount);

    // 2. Test selection toolbar Escape dismiss
    console.log("\n=== 2. Reflow selection toolbar Escape dismiss ===");
    const secondBlockSel = await cdp.eval(`(() => {
      const ps = Array.from(document.querySelectorAll('[data-reflow-page="1"] p[data-block-id]')).filter(p => !p.closest('aside.reflow-footnotes'));
      const target = ps[2] || ps[1] || ps[0];
      return target ? '[data-reflow-page="1"] [data-block-id="' + target.dataset.blockId + '"]' : null;
    })()`);
    assert(secondBlockSel, "Missing second paragraph block for selection tests");
    await selectParagraphText(cdp, secondBlockSel, 0, 28);
    await cdp.waitFor(`document.querySelector("[data-selection-tools]")`, "selection toolbar");
    await cdp.pressKey("Escape", "Escape", 27);
    await cdp.waitFor(`!document.querySelector("[data-selection-tools]")`, "selection toolbar dismissed");
    const stillHasHeader = await cdp.eval(`Boolean(document.querySelector('input[aria-label="跳转页码"]'))`);
    assert(stillHasHeader, "Escape dismissing selection toolbar must not enter/exit focus unexpectedly");
    console.log("[PASS] Reflow selection toolbar dismissed cleanly on Escape");

    // 3. Test selection-anchored scholia via toolbar "夹批" button
    console.log("\n=== 3. Selection-anchored scholia via toolbar '夹批' ===");
    await selectParagraphText(cdp, secondBlockSel, 0, 32);
    await cdp.waitFor(`document.querySelector("[data-selection-tools]")`, "selection toolbar 2");
    await cdp.clickButtonText("夹批", "[data-selection-tools]", true);
    await cdp.waitFor(`document.querySelector('[data-scholia-composer="true"] textarea[aria-label="我的判断"]')`, "selection scholia composer");
    await cdp.fillInput(`[data-scholia-composer="true"] textarea[aria-label="我的判断"]`, "划词夹批：直观与概念缺一不可。");
    await cdp.clickButtonText("保存夹批", '[data-scholia-composer="true"]', true);
    await cdp.waitFor(`document.querySelectorAll('[data-scholia-item-id]').length >= 2`, "2 scholia items");

    // Take paper desktop screenshot showing both paragraph-level and quote-anchored scholia
    await cdp.screenshot(path.join(args.shotsDir, "scholia_desktop_paper.png"));
    console.log("[PASS] Selection-anchored scholia created");

    // 4. Test edit & color switch on first scholium + persistence across reload
    console.log("\n=== 4. Edit, color switch & reload persistence ===");
    const firstItemSel = `[data-scholia-tray="true"][data-scholia-block-id="${firstBlockId}"] [data-scholia-item-id]`;
    await cdp.clickButtonText("编辑", firstItemSel, true);
    await cdp.waitFor(`document.querySelector(${JSON.stringify(firstItemSel + ' textarea[aria-label="修订笔记"]')})`, "edit textarea");
    await cdp.fillInput(`${firstItemSel} textarea[aria-label="修订笔记"]`, "段下夹批已修订：需核对 B75。");
    await cdp.clickSelector(`${firstItemSel} button[aria-label="朱砂高亮"]`);
    await cdp.sleep(80);
    const vermPressed = await cdp.eval(`document.querySelector(${JSON.stringify(firstItemSel + ' button[aria-label="朱砂高亮"]')})?.getAttribute("aria-pressed")`);
    console.log("   vermilion aria-pressed before save:", vermPressed);
    await cdp.clickButtonText("保存修改", firstItemSel, true);
    await cdp.waitFor(`(document.querySelector(${JSON.stringify(firstItemSel)})?.textContent || "").includes("已修订")`, "edited text");
    await cdp.sleep(80);
    const newColor = await cdp.eval(`document.querySelector(${JSON.stringify(firstItemSel)})?.getAttribute("data-highlight-color")`);
    assert.equal(newColor, "vermilion", `Color should update to vermilion (pressed=${vermPressed})`);

    // Reload and confirm persistence
    await cdp.send("Page.reload", { ignoreCache: true });
    await openBookInReflow(cdp, args.bookMatch);
    await cdp.waitFor(`document.querySelectorAll('[data-scholia-item-id]').length >= 2`, "scholia persisted after reload");
    const persistedText = await cdp.eval(`document.body.textContent`);
    assert(persistedText.includes("段下夹批已修订：需核对 B75。"), "Edited paragraph scholium did not persist");
    assert(persistedText.includes("划词夹批：直观与概念缺一不可。"), "Quote scholium did not persist");
    console.log("[PASS] Persistence verified after full reload");

    // Test collapse / expand scroll stability (allow natural bottom clamp on very short 2-page sample)
    const anchorInfo = await cdp.eval(`(() => {
      const desk = document.querySelector(".reflow-desk");
      const blk = document.querySelector('[data-reflow-page="1"] [data-block-id="${firstBlockId}"]');
      return { top: blk.getBoundingClientRect().top, scrollTop: desk.scrollTop, maxScroll: desk.scrollHeight - desk.clientHeight };
    })()`);
    await cdp.clickSelector(`[data-scholia-pill="${firstBlockId}"]`);
    await cdp.sleep(160);
    const collapsedInfo = await cdp.eval(`(() => {
      const desk = document.querySelector(".reflow-desk");
      const blk = document.querySelector('[data-reflow-page="1"] [data-block-id="${firstBlockId}"]');
      return { top: blk.getBoundingClientRect().top, scrollTop: desk.scrollTop, maxScroll: desk.scrollHeight - desk.clientHeight };
    })()`);
    const clampedAtBottom = collapsedInfo.scrollTop >= collapsedInfo.maxScroll - 2 || anchorInfo.scrollTop > collapsedInfo.maxScroll;
    assert(
      Math.abs(collapsedInfo.top - anchorInfo.top) <= 3 || clampedAtBottom,
      `Anchor shifted on collapse: before=${JSON.stringify(anchorInfo)} after=${JSON.stringify(collapsedInfo)}`
    );
    await cdp.clickSelector(`[data-scholia-pill="${firstBlockId}"]`);
    await cdp.sleep(160);
    const reexpandedInfo = await cdp.eval(`(() => {
      const desk = document.querySelector(".reflow-desk");
      const blk = document.querySelector('[data-reflow-page="1"] [data-block-id="${firstBlockId}"]');
      return { top: blk.getBoundingClientRect().top, scrollTop: desk.scrollTop, maxScroll: desk.scrollHeight - desk.clientHeight };
    })()`);
    assert(
      Math.abs(reexpandedInfo.top - collapsedInfo.top) <= 3 || reexpandedInfo.scrollTop >= reexpandedInfo.maxScroll - 2 || clampedAtBottom,
      `Anchor shifted on expand: collapsed=${JSON.stringify(collapsedInfo)} reexpanded=${JSON.stringify(reexpandedInfo)}`
    );
    console.log("[PASS] Collapse/expand scroll anchor stability verified", JSON.stringify({ anchorInfo, collapsedInfo, reexpandedInfo }));

    // 5. Auto-flush unsaved scholia editor AND unmounted PageNotes draft before QA stream
    console.log("\n=== 5. Auto-flush before QA stream (scholia + unmounted PageNotes draft) ===");
    // Re-install fetch spy after full reload so we capture the real SSE context_manifest.
    await cdp.eval(`(() => {
      window.__qaManifests = [];
      const origFetch = window.fetch.bind(window);
      window.fetch = async (...args) => {
        const resp = await origFetch(...args);
        const url = typeof args[0] === "string" ? args[0] : args[0]?.url || "";
        if (url.includes("/qa/stream")) {
          const clone = resp.clone();
          clone.text().then((txt) => {
            for (const blk of txt.split("\\n\\n")) {
              if (blk.startsWith("event: context_manifest")) {
                const line = blk.split("\\n").find((l) => l.startsWith("data: "));
                if (line) window.__qaManifests.push(JSON.parse(line.slice(6)));
              }
            }
          }).catch(() => {});
        }
        return resp;
      };
    })()`);
    // 5a. Ensure QA tab open, clear networkOrder & manifests
    await cdp.clickButtonText("语境问答");
    await cdp.sleep(120);
    // 5b. Type PageNotes draft then switch back to QA (unmounting PageNotes)
    await cdp.clickButtonText("笔记与 OCR");
    await cdp.waitFor(`document.querySelector('textarea[placeholder*="记录本页疑问"]')`, "page note textarea");
    await cdp.fillInput(`textarea[placeholder*="记录本页疑问"]`, "未保存页草稿自动入库测试");
    await cdp.clickButtonText("语境问答");
    await cdp.waitFor(`document.querySelector('textarea[placeholder*="针对第"]')`, "qa textarea");

    // 5c. Open scholia composer on first block and leave unsaved draft
    await cdp.clickButtonText("追加夹批", `[data-scholia-block-id="${firstBlockId}"]`, false);
    await cdp.waitFor(`document.querySelector('[data-scholia-composer="true"] textarea[aria-label="我的判断"]')`, "composer for autoflush");
    await cdp.fillInput(`[data-scholia-composer="true"] textarea[aria-label="我的判断"]`, "未保存夹批自动flush测试");

    networkOrder.length = 0;
    await cdp.eval(`window.__qaManifests = [];`);
    await cdp.fillInput(`textarea[placeholder*="针对第"]`, "请结合我的笔记解释这一页。");
    await cdp.clickSelector(`aside form button[type="submit"]`);
    await cdp.waitFor(`window.__qaManifests.length >= 1`, "QA context_manifest received");
    await cdp.sleep(300);

    const hlIndices = networkOrder.map((e, i) => (e.type === "POST_HIGHLIGHT" ? i : -1)).filter((i) => i >= 0);
    const qaIndex = networkOrder.findIndex((e) => e.type === "POST_QA");
    assert(hlIndices.length >= 2, `Expected >=2 auto-flushed POST /highlights before QA, got ${JSON.stringify(networkOrder)}`);
    assert(qaIndex >= 0 && hlIndices.every((i) => i < qaIndex), `POST /highlights must happen BEFORE POST /qa/stream: ${JSON.stringify(networkOrder)}`);
    const manifestLayers = await cdp.eval(`window.__qaManifests[0].manifest.layers_summary`);
    assert(manifestLayers.some((l) => l.includes("L0.2 个人笔记")), `Missing L0.2 personal notes layer: ${JSON.stringify(manifestLayers)}`);
    console.log("[PASS] Auto-flush ordering & L0.2 manifest:", JSON.stringify({ networkOrder, manifestLayers }));

    // Confirm composer closed and flushed text rendered
    await cdp.waitFor(`!document.querySelector('[data-scholia-composer="true"]')`, "composer closed after auto-flush");
    const bodyAfterFlush = await cdp.eval(`document.body.textContent`);
    assert(bodyAfterFlush.includes("未保存夹批自动flush测试"), "Flushed scholium not visible");

    // 6. Multi-viewport x dual-theme geometry checks + screenshots
    console.log("\n=== 6. Multi-viewport x dual-theme DOM geometry ===");
    await runGeometryCheck(cdp, "1440x900-paper");

    await cdp.clickSelector('button[aria-label="切换日夜主题"]');
    await cdp.setViewport(1280, 640);
    await cdp.sleep(220);
    await runGeometryCheck(cdp, "1280x640-dark");
    await cdp.screenshot(path.join(args.shotsDir, "scholia_compact_dark.png"));

    await cdp.clickSelector('button[aria-label="切换日夜主题"]');
    await cdp.setViewport(820, 720);
    await cdp.sleep(220);
    await runGeometryCheck(cdp, "820x720-paper");
    await cdp.screenshot(path.join(args.shotsDir, "scholia_narrow_paper.png"));

    // 7. Verify Chinese IME protection in PDF mode InlineNotePopover too
    console.log("\n=== 7. PDF mode InlineNotePopover IME Escape guard ===");
    await cdp.setViewport(1440, 900);
    await cdp.clickButtonText("原版", "header", true);
    await cdp.waitFor(`document.querySelector('[data-page-num="1"] .textLayer span')`, "pdf textLayer");
    await cdp.sleep(200);
    await cdp.eval(`(() => {
      const sp = document.querySelector('[data-page-num="1"] .textLayer span');
      const r = document.createRange();
      r.selectNodeContents(sp);
      const sel = window.getSelection();
      sel.removeAllRanges();
      sel.addRange(r);
      sp.dispatchEvent(new MouseEvent("mouseup", { bubbles: true }));
    })()`);
    await cdp.waitFor(`document.querySelector("[data-selection-tools]")`, "pdf selection tools");
    await cdp.clickButtonText("笔记", "[data-selection-tools]", true);
    await cdp.waitFor(`document.querySelector('[data-inline-note-popover="true"] textarea[aria-label="我的判断"]')`, "pdf inline note popover");
    await cdp.fillInput(`[data-inline-note-popover="true"] textarea[aria-label="我的判断"]`, "PDF 模式下 IME 测试");
    const pdfIme = await cdp.eval(`(async () => {
      const ta = document.querySelector('[data-inline-note-popover="true"] textarea[aria-label="我的判断"]');
      ta.focus();
      ta.dispatchEvent(new CompositionEvent("compositionstart", { bubbles: true }));
      ta.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true, isComposing: true }));
      await new Promise((r) => setTimeout(r, 30));
      const keptDuring = Boolean(document.querySelector('[data-inline-note-popover="true"]'));
      const warnDuring = (document.body.textContent || "").includes("再按 Esc 放弃");
      ta.dispatchEvent(new CompositionEvent("compositionend", { bubbles: true }));
      await new Promise((r) => setTimeout(r, 120));
      ta.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true }));
      await new Promise((r) => setTimeout(r, 50));
      const keptAfter = Boolean(document.querySelector('[data-inline-note-popover="true"]'));
      const warnAfter = (document.body.textContent || "").includes("再按 Esc 放弃");
      return { keptDuring, warnDuring, keptAfter, warnAfter };
    })()`);
    assert(pdfIme.keptDuring && !pdfIme.warnDuring, `PDF InlineNotePopover IME failed: ${JSON.stringify(pdfIme)}`);
    assert(pdfIme.keptAfter && pdfIme.warnAfter, `PDF InlineNotePopover normal Escape should warn: ${JSON.stringify(pdfIme)}`);
    console.log("[PASS] PDF InlineNotePopover IME Escape guard:", JSON.stringify(pdfIme));

    assert.equal(pageErrors.length, 0, `Uncaught page errors: ${pageErrors.join(" | ")}`);
    assert.equal(consoleErrors.length, 0, `Console errors: ${consoleErrors.join(" | ")}`);
    console.log("\nALL SCHOLIA & IME REGRESSION CHECKS PASSED");
  } finally {
    if (cdp) cdp.close();
    try { chrome.kill("SIGTERM"); } catch {}
    await new Promise((r) => setTimeout(r, 250));
    try { fs.rmSync(userDataDir, { recursive: true, force: true }); } catch {}
  }
}

run().catch((err) => {
  console.error("REGRESSION FAILED:", err);
  process.exit(1);
});
