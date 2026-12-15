import { useEffect, useState } from "react";
import { api } from "../../api/client";
import type { PageOcr } from "../../types/bookpack";

// Only mounted pages share records. A delayed GET cannot overwrite a new scan.
type Snapshot = { key: string; record?: PageOcr | null; failed?: boolean };
type Watcher = (state: Snapshot) => void;
const pages = new Map<string, { state: Snapshot; watchers: Set<Watcher> }>();

type RevisionWatcher = (book: string, page: number) => void;
const revisionWatchers = new Set<RevisionWatcher>();

export function watchOcrRevisions(watcher: RevisionWatcher) {
  revisionWatchers.add(watcher);
  return () => { revisionWatchers.delete(watcher); };
}

export function publishOcr(book: string, record: PageOcr) {
  revisionWatchers.forEach(update => update(book, record.page_num));
  const key = book + "/" + record.page_num;
  const entry = pages.get(key);
  if (!entry) return;
  entry.state = { key, record };
  entry.watchers.forEach(update => update(entry.state));
}

export function usePageOcr(book: string | null, page: number) {
  const key = book ? book + "/" + page : "";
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
      api.cachedOcr(book, page).then(record => finish({ key, record }))
        .catch(() => finish({ key, record: null, failed: true }));
    }
    entry.watchers.add(setState);
    setState(entry.state);
    return () => {
      entry.watchers.delete(setState);
      if (!entry.watchers.size) pages.delete(key);
    };
  }, [book, key, page]);
  return state.key === key ? state : { key };
}

// Background jobs only fill gaps. Refresh visible empty layers without
// invalidating selections or loading every page of a long book.
export function refreshMissing(book: string) {
  for (const [key, entry] of pages) {
    if (!key.startsWith(book + "/") || entry.state.record) continue;
    api.cachedOcr(book, Number(key.split("/").at(-1))).then(record => {
      if (record && pages.get(key) === entry && !entry.state.record) publishOcr(book, record);
    }).catch(() => {});
  }
}
