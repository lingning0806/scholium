import { Check, ChevronDown } from "lucide-react";
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";

export interface EditorialSelectOption {
  value: string;
  label: string;
  meta?: string;
}

export function EditorialSelect({
  value,
  options,
  onChange,
  disabled = false,
  placeholder = "请选择…",
  placement = "auto",
  compact = false,
  className = "",
  title,
}: {
  value: string;
  options: EditorialSelectOption[];
  onChange: (value: string) => void;
  disabled?: boolean;
  placeholder?: string;
  placement?: "auto" | "up" | "down";
  compact?: boolean;
  className?: string;
  title?: string;
}) {
  const [open, setOpen] = useState(false);
  const [coords, setCoords] = useState<{
    top?: number;
    bottom?: number;
    left: number;
    width: number;
    maxHeight: number;
  } | null>(null);

  const triggerRef = useRef<HTMLButtonElement | null>(null);
  const menuRef = useRef<HTMLDivElement | null>(null);

  const selected = options.find((o) => o.value === value);

  const updatePosition = () => {
    const el = triggerRef.current;
    if (!el) return;
    const rect = el.getBoundingClientRect();
    const spaceBelow = window.innerHeight - rect.bottom - 8;
    const spaceAbove = rect.top - 8;
    const estimatedHeight = Math.min(240, Math.max(40, options.length * 32 + 12));

    let openUp = false;
    if (placement === "up") {
      openUp = spaceAbove >= 80 || spaceAbove > spaceBelow;
    } else if (placement === "down") {
      openUp = spaceBelow < 110 && spaceAbove > spaceBelow;
    } else {
      openUp = spaceBelow < estimatedHeight && spaceAbove > spaceBelow;
    }

    const maxHeight = Math.max(
      96,
      Math.min(260, openUp ? spaceAbove : spaceBelow)
    );
    const width = Math.min(
      window.innerWidth - 16,
      Math.max(rect.width, 196)
    );
    const left = Math.max(
      8,
      Math.min(rect.left, window.innerWidth - width - 8)
    );

    if (openUp) {
      setCoords({
        bottom: Math.max(8, window.innerHeight - rect.top + 3),
        left,
        width,
        maxHeight,
      });
    } else {
      setCoords({
        top: rect.bottom + 3,
        left,
        width,
        maxHeight,
      });
    }
  };

  useLayoutEffect(() => {
    if (!open) return;
    updatePosition();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, options.length, placement]);

  useEffect(() => {
    if (!open) return;
    const onPointerDown = (ev: MouseEvent) => {
      const target = ev.target as Node;
      if (
        triggerRef.current?.contains(target) ||
        menuRef.current?.contains(target)
      ) {
        return;
      }
      setOpen(false);
    };
    const onKeyDown = (ev: KeyboardEvent) => {
      if (ev.key === "Escape") setOpen(false);
    };
    const onReposition = () => updatePosition();

    document.addEventListener("mousedown", onPointerDown);
    document.addEventListener("keydown", onKeyDown);
    window.addEventListener("resize", onReposition);
    window.addEventListener("scroll", onReposition, true);
    return () => {
      document.removeEventListener("mousedown", onPointerDown);
      document.removeEventListener("keydown", onKeyDown);
      window.removeEventListener("resize", onReposition);
      window.removeEventListener("scroll", onReposition, true);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, options.length, placement]);

  return (
    <>
      <button
        ref={triggerRef}
        type="button"
        disabled={disabled}
        title={title ?? selected?.label}
        onClick={() => !disabled && setOpen((v) => !v)}
        className={`inline-flex items-center justify-between gap-1.5 border rounded-[2px] text-left transition-colors cursor-pointer disabled:opacity-45 min-w-0 ${
          compact ? "px-2 py-1 text-[10.5px]" : "px-2.5 py-1.5 text-xs"
        } ${className}`}
        style={{
          borderColor: open ? "var(--accent-gold)" : "var(--border-hairline)",
          backgroundColor: "var(--bg-canvas)",
          color: selected ? "var(--text-primary)" : "var(--text-muted)",
        }}
      >
        <span className="truncate min-w-0 font-index">
          {selected?.label ?? placeholder}
        </span>
        <ChevronDown
          size={11}
          className={`shrink-0 transition-transform ${open ? "rotate-180" : ""}`}
          style={{ color: "var(--text-muted)" }}
        />
      </button>

      {open && coords
        ? createPortal(
            <div
              ref={menuRef}
              role="listbox"
              className="fixed z-[9999] border rounded-[2px] overflow-y-auto py-1"
              style={{
                ...(coords.top !== undefined ? { top: `${coords.top}px` } : {}),
                ...(coords.bottom !== undefined ? { bottom: `${coords.bottom}px` } : {}),
                left: `${coords.left}px`,
                width: `${coords.width}px`,
                maxHeight: `${coords.maxHeight}px`,
                borderColor: "var(--border-heavy)",
                backgroundColor: "var(--bg-elevated)",
                boxShadow: "var(--pdf-page-shadow)",
              }}
            >
              {options.length === 0 ? (
                <div
                  className="px-2.5 py-1.5 text-[11px] font-index"
                  style={{ color: "var(--text-muted)" }}
                >
                  暂无可选项
                </div>
              ) : (
                options.map((opt) => {
                  const active = opt.value === value;
                  return (
                    <button
                      key={opt.value}
                      type="button"
                      role="option"
                      aria-selected={active}
                      onClick={() => {
                        onChange(opt.value);
                        setOpen(false);
                      }}
                      className="w-full px-2.5 py-1.5 text-left flex items-center justify-between gap-2 cursor-pointer transition-colors hover:bg-[var(--bg-hover)]"
                      style={{
                        borderLeft: active
                          ? "2px solid var(--accent-gold)"
                          : "2px solid transparent",
                        backgroundColor: active
                          ? "var(--accent-gold-soft)"
                          : "transparent",
                        color: active
                          ? "var(--text-primary)"
                          : "var(--text-secondary)",
                        fontWeight: active ? 600 : 400,
                      }}
                    >
                      <span className="inline-flex items-center gap-1.5 min-w-0 flex-1 text-[11px] font-index">
                        <span className="w-3 shrink-0 inline-flex justify-center">
                          {active ? (
                            <Check
                              size={11}
                              style={{ color: "var(--accent-gold)" }}
                            />
                          ) : null}
                        </span>
                        <span className="truncate">{opt.label}</span>
                      </span>
                      {opt.meta ? (
                        <span
                          className="font-index text-[9.5px] px-1 py-0.2 border rounded-[2px] shrink-0"
                          style={{
                            borderColor: "var(--border-hairline)",
                            backgroundColor: "var(--bg-surface)",
                            color: "var(--text-muted)",
                          }}
                        >
                          {opt.meta}
                        </span>
                      ) : null}
                    </button>
                  );
                })
              )}
            </div>,
            triggerRef.current?.closest("dialog") ?? document.body
          )
        : null}
    </>
  );
}

export function EditorialCheckbox({
  checked,
  onChange,
  label,
  disabled = false,
}: {
  checked: boolean;
  onChange: (checked: boolean) => void;
  label: string;
  disabled?: boolean;
}) {
  return (
    <button
      type="button"
      role="checkbox"
      aria-checked={checked}
      disabled={disabled}
      onClick={() => !disabled && onChange(!checked)}
      className="flex items-start gap-1.5 text-left cursor-pointer disabled:opacity-45 leading-snug w-full min-w-0"
      style={{ color: "var(--text-primary)" }}
    >
      <span
        className="mt-0.5 w-[13px] h-[13px] rounded-[2px] border inline-flex items-center justify-center shrink-0 transition-colors"
        style={{
          borderColor: checked ? "var(--border-heavy)" : "var(--border-hairline)",
          backgroundColor: checked ? "var(--border-heavy)" : "var(--bg-canvas)",
          color: "var(--bg-canvas)",
        }}
      >
        {checked ? <Check size={9.5} strokeWidth={2.8} /> : null}
      </span>
      <span className="break-words min-w-0">{label}</span>
    </button>
  );
}
