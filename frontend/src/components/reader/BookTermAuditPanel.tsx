import { Download, RefreshCw, ShieldAlert } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { api } from "../../api/client";
import { useReaderStore } from "../../store/readerStore";
import type { BookTermAuditReport } from "../../types/bookpack";
import type { Term } from "./terms";

function buildAuditMarkdown(
  report: BookTermAuditReport,
  bookTitle: string,
  editionLabel: string
): string {
  const modeText = report.mode === "zh_zh" ? "中–中译名异同" : "双语术语一致性";
  const lines = [
    `# ${bookTitle} · ${modeText}离线核查（${editionLabel}）`,
    "",
    `- 核查段组：**${report.checked_links}**（命中段组：**${report.links_with_hits}**，存在偏差：**${report.links_with_mismatches}**）`,
    `- 命中术语：**${report.total_term_hits}**（一致：**${report.aligned_count}**，偏差/异译：**${report.mismatch_count}**）`,
    "",
  ];
  if (!report.items.length) {
    lines.push("> 当前筛选条件下无偏差或命中条目。");
    return lines.join("\n");
  }
  for (const item of report.items) {
    const pStr = item.pivot_pages.join(",") || "?";
    const eStr = item.edition_pages.join(",") || "?";
    lines.push(`## 主读 p.${pStr} ⇄ 对照 p.${eStr}`);
    lines.push(`- ${report.mode === "zh_zh" ? "主读摘录" : "外文摘录"}：${item.foreign_excerpt}`);
    lines.push(`- ${report.mode === "zh_zh" ? "对照摘录" : "中文摘录"}：${item.zh_excerpt}`);
    for (const hit of item.audit.hits) {
      const exp = hit.expected_zh.join(" / ");
      if (hit.status === "aligned") {
        lines.push(`  - ✓ \`${hit.matched_foreign}\` → 已对齐「${hit.matched_zh ?? exp}」（${hit.source_label}）`);
      } else {
        lines.push(
          report.mode === "zh_zh"
            ? `  - ⚠ \`${hit.original_term}\`：${hit.matched_foreign} / ${hit.matched_zh ?? ""}（期望「${exp}」，${hit.source_label}）`
            : `  - ⚠ \`${hit.matched_foreign}\` → 期望「${exp}」（${hit.source_label}）`
        );
      }
    }
    lines.push("");
  }
  return lines.join("\n");
}

export function BookTermAuditPanel({
  bookId,
  personalTerms,
}: {
  bookId: string;
  personalTerms: Term[];
}) {
  const {
    manifest,
    editions,
    activeEditionId,
    compareEditionId,
    jumpToPage,
    jumpToEditionPage,
  } = useReaderStore();

  const nonPrimaryEditions = useMemo(
    () => editions.filter((ed) => !ed.is_primary),
    [editions]
  );

  const [targetEditionId, setTargetEditionId] = useState<string>("");
  const [onlyMismatches, setOnlyMismatches] = useState(true);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [report, setReport] = useState<BookTermAuditReport | null>(null);

  useEffect(() => {
    if (!nonPrimaryEditions.length) {
      setTargetEditionId("");
      setReport(null);
      return;
    }
    const preferred =
      (compareEditionId && nonPrimaryEditions.find((e) => e.edition_id === compareEditionId)?.edition_id) ||
      nonPrimaryEditions.find((e) => e.alignment_status === "ready")?.edition_id ||
      nonPrimaryEditions[0].edition_id;
    setTargetEditionId((prev) =>
      prev && nonPrimaryEditions.some((e) => e.edition_id === prev) ? prev : preferred
    );
  }, [nonPrimaryEditions, compareEditionId]);

  const extraTerms = useMemo(
    () =>
      personalTerms
        .filter((t) => t.forms.length > 0 && t.zh.trim())
        .map((t) => ({ original: t.forms.join(" / "), preferred: t.zh.trim() })),
    [personalTerms]
  );

  const selectedEdition = nonPrimaryEditions.find((e) => e.edition_id === targetEditionId);

  const runAudit = async (eid = targetEditionId, onlyMis = onlyMismatches) => {
    if (!eid) return;
    setLoading(true);
    setError("");
    try {
      const res = await api.bookTermAudit(bookId, eid, {
        only_mismatches: onlyMis,
        extra_terms: extraTerms,
      });
      setReport(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : "整书术语体检失败");
      setReport(null);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    if (selectedEdition && selectedEdition.alignment_status !== "none") {
      void runAudit(selectedEdition.edition_id, onlyMismatches);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [bookId, selectedEdition?.edition_id, onlyMismatches]);

  const handleDownload = () => {
    if (!report || !manifest) return;
    const md = buildAuditMarkdown(report, manifest.title, selectedEdition?.label ?? report.edition_id);
    const a = document.createElement("a");
    a.href = URL.createObjectURL(new Blob([md], { type: "text/markdown;charset=utf-8" }));
    a.download = `${manifest.book_id}-${report.edition_id}-术语体检.md`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 5000);
  };

  if (!nonPrimaryEditions.length) {
    return (
      <div className="p-3 text-xs space-y-2 text-[var(--text-secondary)]">
        <p>本书尚未挂接其他语言或译本对照版本。</p>
        <p>点击工具栏「版本管理」挂载外文原典或另一中译本并完成对齐后，即可运行零 AI 整书术语一致性体检。</p>
      </div>
    );
  }

  return (
    <div data-book-term-audit-panel="true" className="p-3 space-y-3 text-xs">
      <div className="space-y-2">
        <div className="flex items-center gap-2">
          <select
            aria-label="选择体检对照版本"
            value={targetEditionId}
            onChange={(e) => setTargetEditionId(e.target.value)}
            className="flex-1 min-w-0 px-2 py-1 border border-[var(--border-hairline)] rounded-sm bg-[var(--bg-canvas)] text-[var(--text-primary)]"
          >
            {nonPrimaryEditions.map((ed) => (
              <option key={ed.edition_id} value={ed.edition_id}>
                {ed.short_label} · {ed.label}
              </option>
            ))}
          </select>
          <button
            type="button"
            data-run-book-audit-btn="true"
            disabled={loading || !targetEditionId}
            onClick={() => void runAudit()}
            className="inline-flex items-center gap-1 px-2.5 py-1 rounded-sm border cursor-pointer disabled:opacity-50"
            style={{
              borderColor: "var(--accent-gold)",
              backgroundColor: "var(--accent-gold-soft)",
              color: "var(--accent-gold)",
            }}
          >
            <RefreshCw size={11} className={loading ? "animate-spin" : ""} />
            {loading ? "核查中…" : "重新体检"}
          </button>
        </div>

        <div className="flex items-center justify-between gap-2 text-[var(--text-secondary)]">
          <label className="inline-flex items-center gap-1.5 cursor-pointer select-none">
            <input
              type="checkbox"
              checked={onlyMismatches}
              onChange={(e) => setOnlyMismatches(e.target.checked)}
            />
            仅显示存在偏差/异译的段落
          </label>
          {report ? (
            <button
              type="button"
              onClick={handleDownload}
              className="inline-flex items-center gap-1 cursor-pointer text-[var(--accent-gold)] hover:underline"
            >
              <Download size={11} />
              导出报告
            </button>
          ) : null}
        </div>
        <p className="text-[11px] leading-snug text-[var(--text-secondary)]">
          提示：零 AI 脚本校验仅按词表字面比对，会忽视语境与词性，请结合上下文判断。
        </p>
      </div>

      {selectedEdition && selectedEdition.alignment_status === "none" ? (
        <div className="p-2.5 rounded-sm border border-[var(--border-hairline)] bg-[var(--bg-canvas)] text-[var(--text-secondary)]">
          所选版本「{selectedEdition.short_label}」尚未与主版本对齐，请先在「版本管理」中执行一次双语对齐。
        </div>
      ) : null}

      {error ? (
        <div
          role="alert"
          className="p-2 rounded-sm border text-[var(--accent-vermilion)]"
          style={{ borderColor: "var(--border-hairline)", backgroundColor: "var(--accent-vermilion-soft)" }}
        >
          {error}
        </div>
      ) : null}

      {report ? (
        <>
          <div
            data-book-audit-summary="true"
            className="p-2 rounded-sm border border-[var(--border-hairline)] bg-[var(--bg-canvas)] flex flex-wrap items-center justify-between gap-2"
          >
            <span>
              已核 <strong>{report.checked_links}</strong> 段 · 命中{" "}
              <strong>{report.links_with_hits}</strong> 段（{report.total_term_hits} 词条）
            </span>
            <span
              style={{
                color: report.mismatch_count > 0 ? "var(--accent-vermilion)" : "var(--accent-gold)",
              }}
            >
              {report.mode === "zh_zh" ? "中–中异译 " : "术语偏差 "}
              <strong>{report.mismatch_count}</strong>
            </span>
          </div>

          {!report.items.length ? (
            <p className="py-3 text-[var(--text-secondary)]">
              {onlyMismatches
                ? "太棒了：已对齐段组中未检出术语偏差（可取消「仅显示偏差」查看全部命中）。"
                : "暂无命中条目（可先为本书生成导读术语表、挂载术语主库或添加个人词库）。"}
            </p>
          ) : (
            <div className="space-y-2.5">
              {report.items.map((item) => {
                const pPage = item.pivot_pages[0] ?? 1;
                const ePage = item.edition_pages[0] ?? 1;
                return (
                  <article
                    key={item.link_id}
                    data-book-audit-item={item.link_id}
                    className="p-2.5 rounded-sm border border-[var(--border-hairline)] bg-[var(--bg-canvas)] space-y-1.5 break-words"
                  >
                    <div className="flex items-center justify-between gap-2 font-index text-[11px]">
                      <div className="flex items-center gap-2">
                        <button
                          type="button"
                          onClick={() => {
                            if (activeEditionId !== "primary") {
                              void jumpToEditionPage("primary", pPage);
                            } else {
                              jumpToPage(pPage);
                            }
                          }}
                          className="cursor-pointer underline text-[var(--accent-gold)]"
                        >
                          主读 p.{pPage}
                        </button>
                        <span className="text-[var(--text-muted)]">⇄</span>
                        <button
                          type="button"
                          onClick={() => void jumpToEditionPage(targetEditionId, ePage)}
                          className="cursor-pointer underline text-[var(--accent-gold)]"
                        >
                          {selectedEdition?.short_label ?? targetEditionId} p.{ePage}
                        </button>
                      </div>
                      {item.audit.mismatch_count > 0 ? (
                        <span className="inline-flex items-center gap-0.5 text-[var(--accent-vermilion)]">
                          <ShieldAlert size={11} />
                          {item.audit.mismatch_count} 处偏差
                        </span>
                      ) : null}
                    </div>

                    <div className="space-y-1">
                      {item.audit.hits.map((hit, idx) => (
                        <div key={`${hit.original_term}-${idx}`} className="leading-snug">
                          <span
                            className={
                              hit.status === "mismatch" ? "reflow-diff-del" : "reflow-diff-ins"
                            }
                          >
                            {hit.status === "mismatch"
                              ? report.mode === "zh_zh"
                                ? "异译"
                                : "未对齐"
                              : "一致"}
                          </span>{" "}
                          <em className="font-term">
                            {report.mode === "zh_zh" ? hit.original_term : hit.matched_foreign}
                          </em>{" "}
                          →{" "}
                          {report.mode === "zh_zh"
                            ? `${hit.matched_foreign} / ${hit.matched_zh ?? hit.expected_zh.join(" / ")}`
                            : hit.status === "aligned" && hit.matched_zh
                              ? `「${hit.matched_zh}」`
                              : `期望「${hit.expected_zh.join(" / ")}」`}
                        </div>
                      ))}
                    </div>

                    <p className="text-[11px] line-clamp-2 text-[var(--text-secondary)]">
                      {item.zh_excerpt}
                    </p>
                  </article>
                );
              })}
            </div>
          )}
        </>
      ) : null}
    </div>
  );
}
