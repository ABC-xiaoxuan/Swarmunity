import { useCallback, useRef } from "react";

/**
 * Prevent accidental modal/drawer dismissal when dragging text selection from inside
 * an input/textarea out onto the backdrop. Requires pointerdown, pointerup, and click
 * to all target the backdrop itself.
 */
export function useBackdropClose(onClose) {
  const downOnSelfRef = useRef(false);
  const upOnSelfRef = useRef(false);

  const onPointerDown = useCallback((e) => {
    downOnSelfRef.current = e.target === e.currentTarget;
    upOnSelfRef.current = false;
  }, []);

  const onPointerUp = useCallback((e) => {
    upOnSelfRef.current = downOnSelfRef.current && e.target === e.currentTarget;
  }, []);

  const onClick = useCallback(
    (e) => {
      const shouldClose =
        downOnSelfRef.current && upOnSelfRef.current && e.target === e.currentTarget;
      downOnSelfRef.current = false;
      upOnSelfRef.current = false;
      if (shouldClose) onClose?.();
    },
    [onClose]
  );

  return { onPointerDown, onPointerUp, onClick };
}
