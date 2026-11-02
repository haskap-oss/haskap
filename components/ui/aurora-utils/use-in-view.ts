"use client";

import { useCallback, useEffect, useState } from "react";

export interface InViewOptions extends IntersectionObserverInit {
  once?: boolean;
}

/** Observes a mounted element and releases the observer on replacement/unmount. */
export function useInView<T extends Element>({
  root = null,
  rootMargin = "0px",
  threshold = 0.01,
  once = false,
}: InViewOptions = {}) {
  const [node, setNode] = useState<T | null>(null);
  const [inView, setInView] = useState(false);
  const ref = useCallback((element: T | null) => setNode(element), []);

  useEffect(() => {
    if (!node) return;
    if (typeof IntersectionObserver === "undefined") {
      setInView(true);
      return;
    }
    const observer = new IntersectionObserver(([entry]) => {
      if (!entry) return;
      setInView(entry.isIntersecting);
      if (once && entry.isIntersecting) observer.disconnect();
    }, { root, rootMargin, threshold });
    observer.observe(node);
    return () => observer.disconnect();
  }, [node, root, rootMargin, threshold, once]);

  return { ref, inView };
}
