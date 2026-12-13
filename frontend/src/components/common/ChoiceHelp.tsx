import { useRef, useState, type ReactNode } from "react";
import { CircleHelp, X } from "lucide-react";

// Render the guide on demand so it doesn't push the reading column or composer.
export function ChoiceHelp({ title, children }: {
  title: string;
  children: (close: () => void) => ReactNode;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [open, setOpen] = useState(false);
  return <>
    <button type="button" aria-haspopup="dialog" aria-label={title} title={title}
      className="inline-flex gap-1 items-center shrink-0 text-xs cursor-pointer text-[var(--accent-gold)] hover:underline"
      onClick={() => { setOpen(true); dialog.current?.showModal(); }}>
      <CircleHelp size={14} aria-hidden/>{title}
    </button>
    <dialog ref={dialog} aria-label={title} onClose={() => setOpen(false)}
      className="m-auto w-[min(480px,94vw)] max-h-[86vh] overflow-auto rounded-md border border-[var(--border-hairline)] bg-[var(--bg-elevated)] text-[var(--text-primary)] text-sm leading-relaxed text-left shadow-xl backdrop:bg-black/30">
      <div className="sticky top-0 z-10 flex justify-between items-center px-5 py-3 bg-[var(--bg-elevated)] border-b border-[var(--border-hairline)]">
        <h2 className="font-editorial text-lg font-semibold">{title}</h2>
        <button type="button" aria-label={"关闭"+title} onClick={() => dialog.current?.close()} className="p-1 cursor-pointer"><X size={16}/></button>
      </div>
      {open && <div className="p-5 space-y-4 break-words">{children(() => dialog.current?.close())}</div>}
    </dialog>
  </>;
}
