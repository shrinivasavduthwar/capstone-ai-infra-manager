import { useMemo } from "react";
import { useShallow } from "zustand/react/shallow";
import { EChart, rgba, useTokens, type EOption } from "@/charts/EChart";
import { Card, EmptyState } from "@/components/ui";
import { curveCaption } from "@/data/forecast";
import { hhmm, hhmmss } from "@/data/format";
import { buildHero } from "@/data/hero";
import { useStore } from "@/data/store";
import { useMotion } from "@/motion/tokens";

const WINDOW = 15 * 60_000;

/** Forecast page only: the forecaster's FULL curve for the next 10 minutes (the Overview shows only its peak).
 *  Same series rules as the Overview (src/data/hero.ts): measured traffic only from measured data up to Now,
 *  forecast only right of Now, capacity across the chart, and a caption for what is missing. */
export function CurveCard() {
  const tk = useTokens();
  const { reduce } = useMotion();
  const s = useStore(useShallow((x) => ({ clock: x.clock, rps: x.rps, rpsLoop: x.rpsLoop, cap: x.capacity, f: x.forecast, source: x.source })));
  const bucket = Math.floor(s.clock / 2000);
  const horizon = (s.f?.horizonS ?? 600) * 1000;
  const v = useMemo(() => {
    const now = s.clock;
    const runStart = useStore.getState().replayMeta?.start;
    const x0 = Math.max(now - WINDOW, runStart ? Date.parse(runStart) : 0);
    return { ...buildHero({ now, x0, horizonMs: horizon, rps: s.rps, rpsLoop: s.rpsLoop, cap: s.cap, forecast: s.f, source: s.source, liveNoRequests: false }), now, x0, x1: now + horizon };
  }, [bucket, s.rps, s.rpsLoop, s.cap, s.f, s.source, horizon]); // eslint-disable-line react-hooks/exhaustive-deps

  const option: EOption = useMemo(() => {
    const fcColor = v.fc?.trusted === false ? rgba(tk.ai, 0.4) : tk.ai;
    return {
      grid: { left: 44, right: 150, top: 28, bottom: 28 },
      xAxis: { type: "time", min: v.x0, max: v.x1, axisLine: { lineStyle: { color: tk.border } }, axisTick: { show: false }, splitLine: { show: false },
               axisLabel: { color: tk.text3, fontSize: 12, formatter: (t: number) => hhmm(t) } },
      yAxis: { type: "value", min: 0, splitNumber: 4, name: "req/s", nameTextStyle: { color: tk.text3, fontSize: 12, align: "right" },
               axisLabel: { color: tk.text3, fontSize: 12 }, splitLine: { lineStyle: { color: tk.border, type: "dashed" } } },
      tooltip: { trigger: "axis", backgroundColor: tk.surface, borderColor: tk.border, textStyle: { color: tk.text1, fontSize: 12 },
                 valueFormatter: (x: number) => `${Math.round(x)} req/s` },
      series: [
        { name: "What we can handle (measured)", type: "line", step: "end", z: 2, data: v.capData, showSymbol: false,
          lineStyle: { width: 1.5, color: tk.capacity }, itemStyle: { color: tk.capacity }, tooltip: { show: false },
          endLabel: { show: true, formatter: "What we can handle\n(measured)", color: tk.text2, fontSize: 12 },
          markArea: { silent: true, data: [[{ xAxis: v.now, itemStyle: { color: rgba(tk.ai, 0.04) } }, { xAxis: v.x1 }]] } },
        ...(v.curvePts.length
          ? [{ name: "Forecast", type: "line", z: 3, data: v.curvePts, showSymbol: false, smooth: 0.3, smoothMonotone: "x",
               lineStyle: { width: 2, type: [6, 4], color: fcColor }, itemStyle: { color: fcColor },
               endLabel: { show: true, formatter: `Forecast\n(next ${Math.round(horizon / 60000)} min)`, color: fcColor, fontSize: 12 } }]
          : []),
        { name: "Traffic (measured)", type: "line", z: 5, data: v.actual, showSymbol: false, smooth: 0.3, smoothMonotone: "x", connectNulls: false,
          lineStyle: { width: 2.5, color: tk.system }, itemStyle: { color: tk.system },
          markLine: { silent: true, symbol: "none", data: [{ xAxis: v.now, label: { formatter: "Now", color: tk.text3, fontSize: 12, position: "end" }, lineStyle: { color: tk.text3, width: 1 } }] } },
      ],
    };
  }, [v, tk, horizon]);

  const why = !v.fc ? v.missing.find((m) => m.what === "forecast")?.text : !v.curvePts.length
    ? `This forecast's full curve was not recorded (only its peak: ~${v.peak !== null ? Math.round(v.peak) : "—"} req/s${v.peakAt ? ` at ${hhmmss(v.peakAt)} UTC` : ""}). The loop records the curve from 2026-11-24 on.`
    : null;
  return (
    <Card className="h-[340px]" title={`Forecast for the next ${Math.round(horizon / 60000)} minutes (requests/s)`}>
      {!v.actual.length && !v.curvePts.length && !v.capData.length
        ? <EmptyState>{why ?? "No traffic or forecast data at this moment."}</EmptyState>
        : <EChart option={option} className="min-h-0 flex-1" reduce={reduce} />}
      <p className="t-cap mt-1 text-text-3">
        {v.curvePts.length ? `${curveCaption(v.fc)} · one value per 15 s, no range` : why ?? ""}
        {v.missing.some((m) => m.what === "traffic") ? ` · ${v.missing.find((m) => m.what === "traffic")!.text}` : ""}
      </p>
    </Card>
  );
}
