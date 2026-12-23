import { useCallback, useRef, type CompositionEvent } from "react";

type KeyLikeEvent = {
  isComposing?: boolean;
  keyCode?: number;
  key?: string;
  nativeEvent?: {
    isComposing?: boolean;
    keyCode?: number;
    key?: string;
  };
};

/**
 * Guards Escape / Enter handlers against IME composition across macOS Chrome/Safari/Firefox.
 * `keyCode === 229` and `key === "Process"` cover legacy & WebKit quirks, and the 80ms window
 * after `compositionend` catches browsers that fire `compositionend` right before `keydown(Escape)`.
 */
export function isImeEvent(e: KeyLikeEvent, lastCompositionEndMs = 0): boolean {
  const native = e.nativeEvent;
  if (e.isComposing || native?.isComposing) return true;
  if (e.keyCode === 229 || native?.keyCode === 229) return true;
  if (e.key === "Process" || native?.key === "Process") return true;
  if (lastCompositionEndMs > 0 && performance.now() - lastCompositionEndMs < 80) {
    return true;
  }
  return false;
}

export function useImeCompositionGuard() {
  const composingRef = useRef(false);
  const lastEndMsRef = useRef(0);

  const onCompositionStart = useCallback((_e?: CompositionEvent) => {
    composingRef.current = true;
  }, []);

  const onCompositionEnd = useCallback((_e?: CompositionEvent) => {
    composingRef.current = false;
    lastEndMsRef.current = performance.now();
  }, []);

  const isComposingOrRecent = useCallback((e: KeyLikeEvent) => {
    if (composingRef.current) return true;
    return isImeEvent(e, lastEndMsRef.current);
  }, []);

  return {
    onCompositionStart,
    onCompositionEnd,
    isComposingOrRecent,
  };
}
