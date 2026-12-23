/**
 * Lightweight registry so active inline note / scholia editors can flush
 * unsaved edits right before a contextual QA request is sent.
 */
export type NoteFlusher = () => Promise<boolean | void>;

export interface FlushResult {
  flushed: number;
  failed: number;
  errors: string[];
}

const flushers = new Set<NoteFlusher>();

export function registerNoteFlusher(flusher: NoteFlusher): () => void {
  flushers.add(flusher);
  return () => {
    flushers.delete(flusher);
  };
}

export async function flushRegisteredNoteEditors(): Promise<FlushResult> {
  const snapshot = Array.from(flushers);
  let flushed = 0;
  let failed = 0;
  const errors: string[] = [];

  for (const fn of snapshot) {
    try {
      const didFlush = await fn();
      if (didFlush) flushed += 1;
    } catch (err) {
      failed += 1;
      errors.push(err instanceof Error ? err.message : "自动保存批注失败");
    }
  }

  return { flushed, failed, errors };
}

export async function flushAllPendingNotes(
  extraFlush?: () => Promise<boolean | void>
): Promise<FlushResult> {
  const result = await flushRegisteredNoteEditors();
  if (extraFlush) {
    try {
      const didFlush = await extraFlush();
      if (didFlush) result.flushed += 1;
    } catch (err) {
      result.failed += 1;
      result.errors.push(err instanceof Error ? err.message : "自动保存页批注失败");
    }
  }
  return result;
}
