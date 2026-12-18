import { ChevronLeft, ChevronRight, Lock, Loader2, Search, Unlock, X } from "lucide-react";
import { useEffect, useState } from "react";
import { api } from "../../api/client";
import type { SegmentRecord } from "../../types/bookpack";

export function ReanchorPopover({
  bookId,
  sourceEditionId,
  sourceSegmentId,
  targetEditionId,
  targetShortLabel,
  targetPageCount,
  initialCenterPage,
  currentTargetSegmentIds,
  locked,
  onPinned,
  onClose,
}: {
  bookId: string;
  sourceEditionId: string;
  sourceSegmentId: string;
  targetEditionId: string;
  targetShortLabel: string;
  targetPageCount: number;
  initialCenterPage: number;
  currentTargetSegmentIds: string[];
  locked: boolean;
  onPinned: () => void;
  onClose: () => void;
}) {
  const [pageRange, setPageRange] = useState<[number, number]>(() => [
    Math.max(1, initialCenterPage - 2),
    Math.min(Math.max(1, targetPageCount), initialCenterPage + 2),
  ]);
  const [query, setQuery] = useState("");
  const [submittedQuery, setSubmittedQuery] = useState("");
  const [candidates, setCandidates] = useState<SegmentRecord[]>([]);
  const [selectedIds, setSelectedIds] = useState<string[]>(currentTargetSegmentIds);
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [errorMsg, setErrorMsg] = useState("");

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setErrorMsg("");
    const useQuery = submittedQuery.trim().length > 0;
    void api
      .getEditionSegments(
        bookId,
        targetEditionId,
        useQuery ? undefined : pageRange[0],
        useQuery ? undefined : pageRange[1],
        useQuery ? submittedQuery.trim() : undefined,
        50
      )
      .then((doc) => {
        if (!cancelled) {
          setCandidates(doc.segments.filter((s) => s.kind !== "footnote"));
        }
      })
      .catch((err) => {
        if (!cancelled) {
          setErrorMsg(err instanceof Error ? err.message : "加载候选段落失败");
        }
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [bookId, targetEditionId, pageRange, submittedQuery]);

  const toggleSelect = (segmentId: string) => {
    setSelectedIds((prev) =>
      prev.includes(segmentId) ? prev.filter((id) => id !== segmentId) : [...prev, segmentId]
    );
  };

  const alignedEditionId = sourceEditionId === "primary" ? targetEditionId : sourceEditionId;

  const handleLock = async () => {
    if (!selectedIds.length || saving) return;
    setSaving(true);
    setErrorMsg("");
    try {
      const payload =
        sourceEditionId === "primary"
          ? { pivot_segment_ids: [sourceSegmentId], edition_segment_ids: selectedIds }
          : { pivot_segment_ids: selectedIds, edition_segment_ids: [sourceSegmentId] };
      await api.addManualAnchor(bookId, alignedEditionId, payload);
      onPinned();
      onClose();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "人工锚定失败");
    } finally {
      setSaving(false);
    }
  };

  const handleUnlock = async () => {
    if (saving) return;
    setSaving(true);
    setErrorMsg("");
    try {
      const detail = await api.getEditionAlignment(bookId, alignedEditionId);
      const anchor = detail.manual_anchors?.find((a) =>
        sourceEditionId === "primary"
          ? a.pivot_segment_ids.includes(sourceSegmentId)
          : a.edition_segment_ids.includes(sourceSegmentId)
      );
      if (!anchor) {
        setErrorMsg("未找到对应的人工锚点记录。");
        setSaving(false);
        return;
      }
      await api.deleteManualAnchor(bookId, alignedEditionId, anchor.anchor_id);
      onPinned();
      onClose();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "解除人工锚定失败");
    } finally {
      setSaving(false);
    }
  };

  return (
    <div
      data-parallel-controls="true"
      data-reanchor-popover="true"
      className="mt-2 border p-3 rounded-[3px] text-xs space-y-2.5 shadow-sm select-none"
      style={{
        borderColor: "var(--border-heavy)",
        backgroundColor: "var(--bg-elevated)",
        color: "var(--text-primary)",
      }}
      onClick={(e) => e.stopPropagation()}
      onMouseUp={(e) => e.stopPropagation()}
    >
      <div className="flex items-center justify-between gap-2">
        <span className="font-medium">
          手动指定 {targetShortLabel} 对应段落（支持多选合并）
        </span>
        <button
          type="button"
          aria-label="关闭重锚面板"
          onClick={onClose}
          className="p-0.5 rounded-[2px] cursor-pointer"
          style={{ color: "var(--text-muted)" }}
        >
          <X size={13} />
        </button>
      </div>

      <div className="flex flex-wrap items-center gap-1.5">
        <form
          onSubmit={(e) => {
            e.preventDefault();
            setSubmittedQuery(query);
          }}
          className="flex items-center gap-1 flex-1 min-w-[160px]"
        >
          <input
            type="text"
            aria-label="搜索目标版本段落"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder={`搜索 ${targetShortLabel} 关键词 / 边码…`}
            className="flex-1 min-w-0 border px-2 py-1 rounded-[2px] text-xs"
            style={{
              borderColor: "var(--border-hairline)",
              backgroundColor: "var(--bg-canvas)",
            }}
          />
          <button
            type="submit"
            className="inline-flex items-center gap-1 border px-2 py-1 rounded-[2px] cursor-pointer"
            style={{
              borderColor: "var(--border-hairline)",
              backgroundColor: "var(--bg-surface)",
            }}
          >
            <Search size={11} />
            检索
          </button>
          {submittedQuery ? (
            <button
              type="button"
              onClick={() => {
                setQuery("");
                setSubmittedQuery("");
              }}
              className="px-1.5 py-1 underline cursor-pointer text-[11px]"
              style={{ color: "var(--text-secondary)" }}
            >
              按页看
            </button>
          ) : null}
        </form>

        {!submittedQuery ? (
          <div className="inline-flex items-center gap-1 font-index text-[11px]">
            <button
              type="button"
              aria-label="上一组页码"
              disabled={pageRange[0] <= 1}
              onClick={() =>
                setPageRange(([s]) => {
                  const nextStart = Math.max(1, s - 3);
                  return [nextStart, Math.min(Math.max(1, targetPageCount), nextStart + 4)];
                })
              }
              className="border p-1 rounded-[2px] cursor-pointer disabled:opacity-40"
              style={{ borderColor: "var(--border-hairline)" }}
            >
              <ChevronLeft size={12} />
            </button>
            <span style={{ color: "var(--text-secondary)" }}>
              p.{pageRange[0]}–{pageRange[1]}
            </span>
            <button
              type="button"
              aria-label="下一组页码"
              disabled={pageRange[1] >= targetPageCount}
              onClick={() =>
                setPageRange(([, end]) => {
                  const nextEnd = Math.min(Math.max(1, targetPageCount), end + 3);
                  return [Math.max(1, nextEnd - 4), nextEnd];
                })
              }
              className="border p-1 rounded-[2px] cursor-pointer disabled:opacity-40"
              style={{ borderColor: "var(--border-hairline)" }}
            >
              <ChevronRight size={12} />
            </button>
          </div>
        ) : null}
      </div>

      {errorMsg ? (
        <div role="alert" className="text-[11px]" style={{ color: "var(--accent-vermilion)" }}>
          {errorMsg}
        </div>
      ) : null}

      {selectedIds.length > 0 ? (
        <div
          data-reanchor-selected-bar="true"
          className="flex flex-wrap items-center gap-1 text-[11px] font-index"
        >
          <span style={{ color: "var(--text-muted)" }}>当前已选：</span>
          {selectedIds.map((sid) => {
            const hit = candidates.find((c) => c.segment_id === sid);
            const hint = hit?.fragments[0] ? ` · p.${hit.fragments[0].page_label || hit.fragments[0].page_num}` : "";
            return (
              <button
                key={sid}
                type="button"
                onClick={() => toggleSelect(sid)}
                data-reanchor-remove={sid}
                title="点击移除此已选段落"
                className="inline-flex items-center gap-1 border px-1.5 py-0.5 rounded-[2px] cursor-pointer"
                style={{
                  borderColor: "var(--accent-gold)",
                  backgroundColor: "var(--accent-gold-soft)",
                  color: "var(--text-primary)",
                }}
              >
                <span>{sid}{hint}</span>
                <X size={10} />
              </button>
            );
          })}
          <button
            type="button"
            onClick={() => setSelectedIds([])}
            className="underline cursor-pointer ml-1"
            style={{ color: "var(--text-secondary)" }}
          >
            清空选择
          </button>
        </div>
      ) : null}

      <div
        className="max-h-52 overflow-y-auto border divide-y rounded-[2px]"
        style={{
          borderColor: "var(--border-hairline)",
          backgroundColor: "var(--bg-canvas)",
        }}
      >
        {loading ? (
          <div className="p-4 text-center flex items-center justify-center gap-1.5" style={{ color: "var(--text-muted)" }}>
            <Loader2 size={12} className="animate-spin" />
            正在读取候选段落…
          </div>
        ) : candidates.length === 0 ? (
          <div className="p-4 text-center" style={{ color: "var(--text-muted)" }}>
            当前范围未找到候选段落，请翻页或换关键词检索。
          </div>
        ) : (
          candidates.map((seg) => {
            const checked = selectedIds.includes(seg.segment_id);
            const firstFrag = seg.fragments[0];
            const pgText = firstFrag ? `p.${firstFrag.page_label || firstFrag.page_num}` : "";
            return (
              <label
                key={seg.segment_id}
                data-reanchor-candidate={seg.segment_id}
                className="flex items-start gap-2 p-2 cursor-pointer hover:bg-[var(--bg-surface)]"
                style={{
                  backgroundColor: checked ? "var(--accent-gold-soft)" : undefined,
                }}
              >
                <input
                  type="checkbox"
                  checked={checked}
                  onChange={() => toggleSelect(seg.segment_id)}
                  className="mt-0.5 shrink-0"
                />
                <div className="min-w-0 flex-1 space-y-0.5">
                  <div className="font-index text-[10.5px] flex items-center gap-2" style={{ color: "var(--text-muted)" }}>
                    <span>{pgText}</span>
                    {seg.chapter_title ? <span className="truncate">{seg.chapter_title}</span> : null}
                    {seg.margin_markers.length > 0 ? (
                      <span style={{ color: "var(--accent-gold)" }}>{seg.margin_markers.join(" · ")}</span>
                    ) : null}
                  </div>
                  <div className="line-clamp-3 leading-relaxed" style={{ color: "var(--text-primary)" }}>
                    {seg.text}
                  </div>
                </div>
              </label>
            );
          })
        )}
      </div>

      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="text-[11px] font-index" style={{ color: "var(--text-muted)" }}>
          已选 {selectedIds.length} 段（锁定后仅在相邻锚点间局部重排）
        </span>
        <div className="flex items-center gap-1.5">
          {locked ? (
            <button
              type="button"
              disabled={saving}
              onClick={() => void handleUnlock()}
              className="inline-flex items-center gap-1 border px-2 py-1 rounded-[2px] cursor-pointer disabled:opacity-50"
              style={{
                borderColor: "var(--border-hairline)",
                color: "var(--text-secondary)",
              }}
            >
              <Unlock size={11} />
              解除锚定
            </button>
          ) : null}
          <button
            type="button"
            disabled={saving || selectedIds.length === 0}
            onClick={() => void handleLock()}
            className="inline-flex items-center gap-1 px-2.5 py-1 rounded-[2px] cursor-pointer disabled:opacity-45 font-medium"
            style={{
              backgroundColor: "var(--border-heavy)",
              color: "var(--bg-canvas)",
            }}
          >
            <Lock size={11} />
            {saving ? "保存中…" : "锁定为对应段"}
          </button>
        </div>
      </div>
    </div>
  );
}
