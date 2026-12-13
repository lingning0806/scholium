import { lazy, Suspense, useEffect } from "react";
import { LibraryView } from "./components/library/LibraryView";

import { flushReadingState, useReaderStore } from "./store/readerStore";

function unavailable() {
  return { default: () => <main role="alert" className="p-8 text-sm">
    无法载入阅读组件。请确认星注仍在运行，保存草稿后
    <button className="underline cursor-pointer" onClick={()=>location.reload()}>刷新回书架</button>。
  </main> };
}

const PreludeView = lazy(() => import("./components/prelude/PreludeView")
  .then(m => ({ default: m.PreludeView })).catch(unavailable));
const ReaderWorkbench = lazy(() => import("./components/reader/ReaderWorkbench")
  .then(m => ({ default: m.ReaderWorkbench })).catch(unavailable));

export function App() {
  const viewMode = useReaderStore(s => s.viewMode);
  const loadModels = useReaderStore(s => s.loadModels);

  useEffect(() => {
    void loadModels();
    const onVisibility = () => {
      if (document.visibilityState === "hidden") flushReadingState();
    };
    document.addEventListener("visibilitychange", onVisibility);
    window.addEventListener("pagehide", flushReadingState);
    return () => {
      document.removeEventListener("visibilitychange", onVisibility);
      window.removeEventListener("pagehide", flushReadingState);
    };
  }, [loadModels]);

  if (viewMode === "library") return <LibraryView />;
  return <Suspense fallback={<p role="status" className="p-8 text-sm">正在打开书页…</p>}>
    {viewMode === "prelude" ? <PreludeView /> : <ReaderWorkbench />}
  </Suspense>;
}

export default App;
