const { chromium } = require("playwright");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const [, , url, stage] = process.argv;

async function test() {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  try {
    const page = await browser.newPage();
    page.setDefaultTimeout(9500);
    await page.route("**/*", r => r.request().url().startsWith(url) ? r.continue() : r.abort());
    await page.goto(url);
    await page.getByRole("button",{name:"书库管理"}).click();
    const panel = page.getByRole("region", { name: "书库健康检查" });
    const click = name => panel.getByRole("button", { name, exact: true }).click();
    const status = text => panel.getByRole("status").filter({ hasText: text }).waitFor();
    async function download(format, path) {
      const received = page.waitForEvent("download");
      await panel.getByRole("link", { name: "导出 " + format + " 报告" }).click();
      const file = await received;
      assert.ok(file.suggestedFilename().endsWith("." + format.toLowerCase()));
      await file.saveAs(path);
    }
    if (stage === "relink") {
      await click("重新检查全库");
      await status("全库检查完成 · 4 / 4");
      await click("异常提醒");
      const notice = panel.getByRole("region", { name: "异常提醒" });
      await notice.getByRole("button", { name: /3 本异常/ }).click();
      await notice.getByRole("button", { name: "定位《Volume A》" }).click();
      await page.locator('[data-located="true"]').getByText("原 PDF 路径暂不可见").waitFor();
      await page.getByRole("button", { name: "返回异常提醒" }).click();
      await notice.getByRole("button", { name: "重新关联原件（3）" }).click();
      const preview = notice.getByRole("region", { name: "原件匹配" });
      await preview.getByLabel("候选原件路径").fill(process.cwd() + "/候选文件");
      await preview.getByLabel("包含子目录").check();
      await preview.getByRole("button", { name: "按指纹匹配" }).click();
      await preview.getByText("同名 PDF 指纹不符，已拦截错版").waitFor();
      await preview.getByText(/找到 2 份相同副本/).waitFor();
      assert.ok(await preview.getByRole("checkbox", { name: /Volume A 关联到/ }).isChecked());
      assert.ok(!await preview.getByRole("checkbox", { name: /Volume B 关联到.*副本/ }).isChecked());
      await preview.getByRole("checkbox", { name: /Volume B 关联到.*乙原件/ }).check();
      await preview.getByRole("button", { name: "确认关联并复查（2）" }).click();
      await status("原件关联中");
      await click("暂停任务");
      await status("原件关联已暂停 · 1 / 2");
      await download("JSON", "relink-paused.json");
      assert.ok(!fs.readFileSync("relink-paused.json", "utf8").includes("候选文件"));
    } else if (stage === "linked") {
      await status("原件关联已暂停 · 1 / 2");
      await click("继续任务");
      await status("原件关联完成 · 2 / 2");
      await page.getByRole("button",{name:"管理《Volume A》"}).click();
      await page.locator('[id^="library-book-"]').getByText(/甲改名\.PDF/).waitFor();
      await page.getByRole("button",{name:"管理《Volume B》"}).click();
      await page.locator('[id^="library-book-"]').getByText(/乙原件\.pdf/).waitFor();
      await click("异常提醒");
      const notice = panel.getByRole("region", { name: "异常提醒" });
      await notice.getByRole("button", { name: /3 本异常/ }).click();
      await notice.getByText("待处理 1 本 · 已解决 2 本").waitFor();
      await click("异常提醒");
      await click("重新关联原件（1）");
      const preview = panel.getByRole("region", { name: "原件匹配" });
      await preview.getByLabel("候选原件路径").fill(process.cwd() + "/丙移位.pdf");
      await click("按指纹匹配");
      await click("确认关联并复查（1）");
      await status("原件关联完成 · 1 / 1");
      await click("异常提醒");
      await notice.getByRole("button", { name: /3 本异常/ }).click();
      await notice.getByText("待处理 0 本 · 已解决 3 本").waitFor();
      await page.reload();
      await page.getByRole("button", { name: "Volume B", exact: true }).click();
      await page.locator(".editorial-prose").getByText("p.7", { exact: true }).click();
      const marks = page.locator('[data-page-num="7"] [data-citation-fragment]');
      await marks.first().waitFor();
      await page.getByRole("button", { name: "关闭引文定位" }).click();
      await marks.first().waitFor({ state: "detached" });
      await page.locator(".qa-prose").getByText("p.7", { exact: true }).click();
      await marks.first().waitFor();
      console.log("Relink alerts, wrong edition, duplicate choice, pause/restart and citation jumps OK");
    } else if (stage === "history") {

      await click("查看结果");
      await status("定期检查完成 · 4 / 4");
      await click("任务档案");
      const archive = panel.getByRole("region", { name: "任务档案" });
      assert.equal(await archive.getByRole("button", { name: /查看详情/ }).count(), 5);
      assert.equal(await archive.getByRole("button", { name: /定期检查/ }).count(), 2);
      await click("异常提醒");
      await panel.getByText("暂无未读提醒").waitFor();
      await click("定期检查");
      await panel.getByText(/下次检查/).waitFor();
      assert.equal(await panel.getByLabel("检查频率").inputValue(), "daily");
      await panel.getByLabel("检查频率").selectOption("off");
      await click("保存计划");
      await panel.getByText("定期检查已关闭").waitFor();
      console.log("History catch-up, deduplication and acknowledgement survived restart");
    } else if (stage === "pause") {
      await click("检查全库");
      await status("全库检查完成 · 4 / 4");
      await click("全选当前可修复项");
      await click("修复已选（4）");
      await status("Volume A");
      await click("暂停任务");
      await status("批量修复已暂停 · 1 / 4");
      await download("JSON", "paused.json");
      const snapshot = JSON.parse(fs.readFileSync("paused.json", "utf8"));
      assert.ok(snapshot.paused && !snapshot.running && snapshot.done === 1);
      assert.equal(snapshot.rows.filter(r => r.state === "queued").length, 3);
    } else {
      await click("查看结果");
      if (stage === "after") {
        await status("批量修复已暂停 · 1 / 4");
        await click("继续任务");
        await status("Volume B");
      } else if (stage === "before") {
        await status("批量修复中 · 2 / 4");
        await status("Volume C");
      } else {
        await status("批量修复完成 · 4 / 4");
        await panel.getByText("已从中断恢复").waitFor();
        await download("JSON", "report.json");
        await download("CSV", "report.csv");
        const data = JSON.parse(fs.readFileSync("report.json", "utf8"));
        assert.equal(data.recoveries, 2);
        assert.equal(data.run_id, JSON.parse(fs.readFileSync("paused.json", "utf8")).run_id);
        assert.deepEqual(data.rows.map(row => row.issue), ["ok", "ok", "ok", "ok"]);
        assert.equal(data.done, 4);
        assert.ok(data.rows.every(row => row.initial_issue === "corrupt"));
        assert.deepEqual(data.rows.map(row => row.state), ["repaired", "skipped", "repaired", "repaired"]);
        assert.match(data.rows[1].detail, /未重复修复/);
        assert.ok(!data.running && !data.paused);
        assert.ok(!JSON.stringify(data).includes("source_sha256"));
      }
      if (stage === "after" || stage === "before") {
        await page.waitForFunction(() => document.body.innerText.includes("处理中"));
        for (let i = 0; i < 200; i++) {
          if (fs.existsSync("checkpoint") && fs.readFileSync("checkpoint", "utf8") === stage) break;
          await new Promise(resolve => setTimeout(resolve, 25));
        }
      }
    }
    if (stage === "reopen") {
      await click("异常提醒");
      await panel.getByRole("button", { name: /4 本异常/ }).click();
      await click("标为已读");
      await panel.getByText("暂无未读提醒").waitFor();
      await click("重新检查全库");
      await status("全库检查完成 · 4 / 4");
      await click("健康趋势");
      await panel.getByText("恢复正常 4 本").waitFor();
      await click("任务档案");
      const archive = panel.getByRole("region", { name: "任务档案" });
      await archive.getByRole("button", { name: /查看详情/ }).nth(2).click();
      const downloaded = page.waitForEvent("download");
      await panel.getByRole("link", { name: "下载历史 JSON" }).click();
      await (await downloaded).saveAs("first-scan.json");
      const saved = JSON.parse(fs.readFileSync("first-scan.json", "utf8"));
      assert.ok(saved.rows.every(row => row.issue === "corrupt"));
      assert.ok(!JSON.stringify(saved).includes("source_sha256"));
      await click("定期检查");
      await panel.getByLabel("检查频率").selectOption("daily");
      await panel.getByLabel("检查时间").fill("10:30");
      await click("保存计划");
      await panel.getByText(/下次检查.*10:30/).waitFor();
      fs.writeFileSync("tick", "due");
      await status("定期检查完成 · 4 / 4");
      await click("健康趋势");
      await panel.getByText("新增异常 1 本").waitFor();
      await click("异常提醒");
      await panel.getByRole("button", { name: /1 本异常/ }).click();
      const notice = panel.getByRole("region", { name: "异常提醒" });
      await notice.getByText("Volume D").waitFor();
      await notice.getByText("测试原件离线").waitFor();
      await click("标为已读");
      await panel.getByText("暂无未读提醒").waitFor();
      console.log("History archived JSON, trend, scheduled scan and notifications OK");
    }
    console.log("Recovery Chromium", stage, "OK");
  } finally {
    await browser.close();
  }
}
test().catch(e => { console.error(e); process.exitCode = 1; });
