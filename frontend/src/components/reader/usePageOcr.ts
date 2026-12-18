import { useEffect, useState } from "react";
import { api } from "../../api/client";
import type { PageOcr } from "../../types/bookpack";

// Only mounted pages share records. A delayed GET cannot overwrite a new scan.
type Snapshot = { key: string; record?: PageOcr | null; failed?: boolean };
type Watcher = (state: Snapshot) => void;
const pages = new Map<string, { state: Snapshot; watchers: Set<Watcher> }>();

type RevisionWatcher = (book: string, page: number, edition?: string) => void;
const revisionWatchers = new Set<RevisionWatcher>();

function makeKey(book: string, page: number, edition = "primary"): string {
  const prefix = !edition || edition === "primary" ? book : `${book}::${edition}`;
  return `${prefix}/${page}`;
}

export function watchOcrRevisions(watcher: RevisionWatcher) {
  revisionWatchers.add(watcher);
  return () => { revisionWatchers.delete(watcher); };
}

export function publishOcr(book: string, record: PageOcr, edition = "primary") {
  revisionWatchers.forEach(update => update(book, record.page_num, edition));
  const key = makeKey(book, record.page_num, edition);
  const entry = pages.get(key);
  if (!entry) return;
  entry.state = { key, record };
  entry.watchers.forEach(update => update(entry.state));
}

export function usePageOcr(book: string | null, page: number, edition = "primary") {
  const key = book ? makeKey(book, page, edition) : "";
  const [state, setState] = useState<Snapshot>({ key: "" });
  useEffect(() => {
    if (!book) return;
    let entry = pages.get(key);
    if (!entry) {
      const fresh = { state: { key } as Snapshot, watchers: new Set<Watcher>() };
      pages.set(key, fresh);
      entry = fresh;
      const finish = (state: Snapshot) => {
        if (pages.get(key) !== fresh || fresh.state.record) return;
        fresh.state = state;
        fresh.watchers.forEach(update => update(state));
      };
      api.cachedOcr(book, page, edition).then(record => finish({ key, record }))
        .catch(() => finish({ key, record: null, failed: true }));
    }
    entry.watchers.add(setState);
    setState(entry.state);
    return () => {
      entry.watchers.delete(setState);
      if (!entry.watchers.size) pages.delete(key);
    };
  }, [book, edition, key, page]);
  return state.key === key ? state : { key };
}

// Background jobs only fill gaps. Refresh visible empty layers without
// invalidating selections or loading every page of a long book.
export function refreshMissing(book: string, edition = "primary") {
  const prefix = (!edition || edition === "primary" ? book : `${book}::${edition}`) + "/";
  for (const [key, entry] of pages) {
    if (!key.startsWith(prefix) || entry.state.record) continue;
    api.cachedOcr(book, Number(key.split("/").at(-1)), edition).then(record => {
      if (record && pages.get(key) === entry && !entry.state.record) publishOcr(book, record, edition);
    }).catch(() => {});
  }
}
