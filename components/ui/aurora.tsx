"use client";

import { useCallback, type CSSProperties, type HTMLAttributes, type Ref } from "react";
import { cn } from "@/lib/utils";
import { useInView } from "./aurora-utils/use-in-view";
import "./aurora.css";

export interface AuroraProps extends HTMLAttributes<HTMLDivElement> {
  /** Three CSS colors. All assets and effects stay local. */
  colors?: readonly [string, string, string];
  /** Seconds per movement cycle. */
  duration?: number;
  /** Decorative layer opacity from 0 to 1. */
  intensity?: number;
  /** React 19 ref prop; callback-ref cleanup is preserved. */
  ref?: Ref<HTMLDivElement>;
}

type AuroraStyle = CSSProperties & {
  "--aurora-color-1": string;
  "--aurora-color-2": string;
  "--aurora-color-3": string;
  "--aurora-duration": string;
  "--aurora-opacity": number;
};

/** Optional React 19 counterpart to Haskap's shipped vanilla background. */
export function Aurora({
  colors = ["#6f8f82", "#72709c", "#8296b5"],
  duration = 24,
  intensity = 0.25,
  className,
  style,
  children,
  ref,
  ...props
}: AuroraProps) {
  const { ref: observe, inView } = useInView<HTMLDivElement>();
  const mergedRef = useCallback((node: HTMLDivElement | null) => {
    observe(node);
    const cleanup = typeof ref === "function" ? ref(node) : undefined;
    if (ref && typeof ref !== "function") ref.current = node;
    if (!node) return;
    return () => {
      observe(null);
      if (typeof cleanup === "function") cleanup();
      else if (typeof ref === "function") ref(null);
      else if (ref) ref.current = null;
    };
  }, [observe, ref]);

  const css: AuroraStyle = {
    "--aurora-color-1": colors[0],
    "--aurora-color-2": colors[1],
    "--aurora-color-3": colors[2],
    "--aurora-duration": `${Number.isFinite(duration) ? Math.min(300, Math.max(1, duration)) : 24}s`,
    "--aurora-opacity": Number.isFinite(intensity) ? Math.min(1, Math.max(0, intensity)) : 0.25,
    ...style,
  };

  return (
    <div {...props} ref={mergedRef} className={cn("haskap-aurora", className)}
      style={css} data-in-view={inView ? "true" : "false"}>
      <div className="haskap-aurora__lights" aria-hidden="true">
        <div className="haskap-aurora__light haskap-aurora__light--one" />
        <div className="haskap-aurora__light haskap-aurora__light--two" />
        <div className="haskap-aurora__light haskap-aurora__light--three" />
      </div>
      <div className="haskap-aurora__content">{children}</div>
    </div>
  );
}
