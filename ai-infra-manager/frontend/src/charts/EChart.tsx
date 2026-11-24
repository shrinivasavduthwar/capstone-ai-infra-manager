import { LineChart, ScatterChart } from "echarts/charts";
import { GridComponent, LegendComponent, MarkAreaComponent, MarkLineComponent, MarkPointComponent, TooltipComponent } from "echarts/components";
import * as echarts from "echarts/core";
import { SVGRenderer } from "echarts/renderers";
import { useEffect, useLayoutEffect, useRef } from "react";
import { usePrefs } from "@/motion/tokens";

echarts.use([LineChart, ScatterChart, GridComponent, LegendComponent, TooltipComponent, MarkLineComponent, MarkPointComponent, MarkAreaComponent, SVGRenderer]);

// Loose on purpose: series objects are built from tokens at run time.
export type EOption = Record<string, unknown>;

/** Colours for charts, read from the CSS tokens (no raw hex outside tokens.css). */
export function tokens() {
  const cs = getComputedStyle(document.documentElement);
  const g = (n: string) => cs.getPropertyValue(n).trim();
  return {
    system: g("--system"),
    systemSoft: g("--system-soft"),
    ai: g("--ai"),
    aiSoft: g("--ai-soft"),
    warn: g("--warn-fill"),
    warnText: g("--warn"),
    bad: g("--bad-fill"),
    badSoft: g("--bad-soft"),
    ok: g("--ok-fill"),
    capacity: g("--capacity"),
    border: g("--border"),
    text1: g("--text-1"),
    text2: g("--text-2"),
    text3: g("--text-3"),
    surface: g("--surface"),
    surface2: g("--surface-2"),
  };
}
export type Tokens = ReturnType<typeof tokens>;

export function useTokens(): Tokens {
  const theme = usePrefs((s) => s.theme);
  const ref = useRef<{ theme: string; t: Tokens } | null>(null);
  if (!ref.current || ref.current.theme !== theme) ref.current = { theme, t: tokens() };
  return ref.current.t;
}

export function rgba(hex: string, a: number) {
  const h = hex.replace("#", "");
  const n = parseInt(h.length === 3 ? h.split("").map((c) => c + c).join("") : h, 16);
  return `rgba(${(n >> 16) & 255},${(n >> 8) & 255},${n & 255},${a})`;
}

export function EChart({ option, className, onClick, drawOnce = true, reduce }: { option: EOption; className?: string; onClick?: (p: unknown) => void; drawOnce?: boolean; reduce?: boolean }) {
  const el = useRef<HTMLDivElement>(null);
  const chart = useRef<echarts.ECharts | null>(null);
  const first = useRef(true);
  const click = useRef(onClick);
  click.current = onClick;
  useLayoutEffect(() => {
    if (!el.current) return;
    const c = echarts.init(el.current, undefined, { renderer: "svg" });
    chart.current = c;
    c.on("click", (p) => click.current?.(p));
    const ro = new ResizeObserver(() => c.resize());
    ro.observe(el.current);
    return () => {
      ro.disconnect();
      c.dispose();
      chart.current = null;
    };
  }, []);
  useEffect(() => {
    const c = chart.current;
    if (!c) return;
    const anim = reduce
      ? { animation: false }
      : first.current && drawOnce
        ? { animation: true, animationDuration: 700, animationEasing: "cubicOut", animationDurationUpdate: 300, animationEasingUpdate: "linear" }
        : { animation: true, animationDuration: 0, animationDurationUpdate: 300, animationEasingUpdate: "linear" };
    c.setOption({ ...anim, ...option } as echarts.EChartsCoreOption, { notMerge: false, replaceMerge: ["series"] });
    first.current = false;
  }, [option, reduce, drawOnce]);
  return <div ref={el} className={className} />;
}
