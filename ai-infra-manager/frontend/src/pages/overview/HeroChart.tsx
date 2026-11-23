import { CheckCircle2, TriangleAlert } from "lucide-react";
import { useMemo } from "react";
import { useShallow } from "zustand/react/shallow";
import { EChart, rgba, useTokens, type EOption } from "@/charts/EChart";
import { Card, Chip, Tooltip } from "@/components/ui";
import { COPY } from "@/copy/strings";
import { curveCaption, curvePoints, firstCrossing } from "@/data/forecast";
import { hhmm, hhmmss } from "@/data/format";
import { missing, useStore, type Point } from "@/data/store";
import { useMotion } from "@/motion/tokens";

const WINDOW = 30 * 60_000;

/** Insert null where samples are missing (never interpolate) and report the gaps. */
export function withGaps(pts: Point[], maxGap: number) {
  const out: [number, number | null][] = [];
  const gaps: [number, number][] = [];
  for (let i = 0; i < pts.length; i++) {
    if (i > 0 && pts[i].t - pts[i - 1].t > maxGap) {
      out.push([pts[i - 1].t + 1, null]);
      gaps.push([pts[i - 1].t, pts[i].t]);
    }
    out.push([pts[i].t, pts[i].v]);
  }
  return { data: out, gaps };
}

export function TrustChip() {
  const f = useStore((s) => s.forecast);
  if (!f) return null;
  if (!f.usable)
    return (
      <Tooltip content={f.why ?? "no forecast"}>
        <span><Chip tone="neutral">{COPY.trust.learning}</Chip></span>
      </Tooltip>
    );
  if (f.trusted === null || f.trusted === undefined)
    return (
      <Tooltip content={COPY.trust.noGateWhy}>
        <span><Chip tone="neutral">{COPY.trust.noGate}</Chip></span>
      </Tooltip>
    );
  if (f.trusted === false)
    return (
      <Tooltip content={`Trust gate: ${f.why ?? ""}`}>
        <span><Chip tone="warn" outline><TriangleAlert size={14} strokeWidth={1.5} />{COPY.trust.untrusted}</Chip></span>
      </Tooltip>
    );
  return (
    <Tooltip content={`Trust gate passed: recent error ${f.errorRatio !== null ? `${f.errorRatio.toFixed(2)}× its validation error` : "not recorded"} (${f.model}).`}>
      <span><Chip tone="ai" outline><CheckCircle2 size={14} strokeWidth={1.5} />{COPY.trust.reliable}</Chip></span>
    </Tooltip>
  );
}

export function HeroChart({ onPin }: { onPin?: (id: number) => void }) {
  const tk = useTokens();
  const { reduce } = useMotion();
  const s = useStore(
    useShallow((x) => ({
      clock: x.clock,
      rps: x.rps,
      rpsLoop: x.rpsLoop,
      cap: x.capacity,
      f: x.forecast,
      decisions: x.decisions,
      blocks: x.blocks,
      faults: x.faults,
    })),
  );
  // the clock moves 4x per second in replay; the chart redraws on new data or every ~2 s of data time
  const bucket = Math.floor(s.clock / 2000);
  const horizon = (s.f?.horizonS ?? 600) * 1000;
  const view = useMemo(() => {
    const now = s.clock;
    const runStart = useStore.getState().replayMeta?.start;
    const x0 = Math.max(now - WINDOW, runStart ? Date.parse(runStart) : 0);
    const useProm = s.rps.length > 0;
    const src = (useProm ? s.rps : s.rpsLoop).filter((p) => p.t >= x0 - 60_000 && p.t <= now);
    const { data: actual, gaps } = withGaps(src, useProm ? 45_000 : 75_000);
    const capPts = s.cap.filter((p) => p.t <= now);
    const capData: [number, number][] = [];
    const before = [...capPts].reverse().find((p) => p.t < x0);
    if (before) capData.push([x0, before.v]);
    for (const p of capPts) if (p.t >= x0) capData.push([p.t, p.v]);
    if (capData.length) capData.push([now, capData[capData.length - 1][1]]);
    const capNow = capData.length ? capData[capData.length - 1][1] : null;
    const f = s.f && s.f.t <= now && now - s.f.t < 120_000 ? s.f : null;
    const peak = f?.usable ? f.peakConservative ?? f.peak : null;
    const peakAt = f?.usable && f.peakInS !== null && f.madeAt ? Date.parse(f.madeAt) + f.peakInS * 1000 : null;
    const trusted = f?.trusted !== false;
    // full curve when recorded (or recomputed offline): drawn as it is, and the crossing is its FIRST point above
    // capacity. Without a curve only the peak is known: a flat dashed level and the peak time as the marker.
    const allPts = curvePoints(f);
    const curve = allPts ? allPts.filter(([t]) => t > now) : null;
    const curveCross = curve ? firstCrossing(curve, capNow) : null;
    const cross = curve ? curveCross !== null : peak !== null && capNow !== null && peak > capNow && peakAt !== null;
    // pins: decisions that were executed or recommended (refused / failed attempts are in Decisions, not pinned)
    const pins = s.decisions.filter((d) => d.t >= x0 && d.t <= now && d.d.action !== "wait" && d.d.status !== "rejected" && d.d.status !== "failed");
    const attack = Object.values(s.blocks).map((b) => [Date.parse(b.blockedAt), Math.min(now, b.expiresAt ? Date.parse(b.expiresAt) : now)] as [number, number]).filter(([a, b]) => b > x0 && a <= now);
    return { now, x0, x1: now + horizon, actual, gaps, capData, capNow, peak, peakAt, trusted, cross, curve, curveCross, pins, attack, useProm, f };
  }, [bucket, s.rps, s.rpsLoop, s.cap, s.f, s.decisions, s.blocks, horizon]); // eslint-disable-line react-hooks/exhaustive-deps

  if (!view.actual.length) missing("traffic series");
  // Live, Prometheus ticks arriving (ready/spec) but no request rate in any of them: nothing is sending requests
  const liveNoRequests = useStore((x) => x.source === "live" && x.latest.t !== undefined && x.rps.length === 0);
  const option: EOption = useMemo(() => {
    const fcColor = view.trusted ? tk.ai : rgba(tk.ai, 0.3);
    return {
      grid: { left: 44, right: 150, top: 28, bottom: 28 },
      xAxis: {
        type: "time",
        min: view.x0,
        max: view.x1,
        axisLine: { lineStyle: { color: tk.border } },
        axisTick: { show: false },
        splitLine: { show: false },
        axisLabel: { color: tk.text3, fontSize: 12, formatter: (v: number) => hhmm(v) },
      },
      yAxis: {
        type: "value",
        min: 0,
        splitNumber: 4,
        name: "req/s",
        nameTextStyle: { color: tk.text3, fontSize: 12, align: "right" },
        axisLabel: { color: tk.text3, fontSize: 12 },
        splitLine: { lineStyle: { color: tk.border, type: "dashed" } },
      },
      tooltip: {
        trigger: "axis",
        backgroundColor: tk.surface,
        borderColor: tk.border,
        padding: [8, 12],
        textStyle: { color: tk.text1 },
        axisPointer: { type: "line", lineStyle: { color: tk.text3, type: "dashed" } },
        formatter: (ps: { seriesName: string; value: [number, number | null] }[]) => {
          const p = ps.find((x) => x.seriesName === "Traffic" && x.value[1] !== null) ?? ps[0];
          if (!p || p.value[1] === null) return "";
          const label = p.seriesName === "Forecast peak" ? "Expected peak" : p.seriesName;
          return `<div style="font-size:12px;color:${tk.text3}">${label}</div><div style="font-size:20px;font-weight:600">${Math.round(p.value[1] as number)} req/s</div><div style="font-size:12px;color:${tk.text3}">${hhmmss(p.value[0])} UTC</div>`;
        },
      },
      series: [
        {
          name: "Traffic",
          type: "line",
          data: view.actual,
          showSymbol: false,
          smooth: 0.3,
          smoothMonotone: "x",
          connectNulls: false,
          lineStyle: { width: 2, color: tk.system },
          itemStyle: { color: tk.system },
          areaStyle: { color: { type: "linear", x: 0, y: 0, x2: 0, y2: 1, colorStops: [{ offset: 0, color: rgba(tk.system, 0.16) }, { offset: 1, color: rgba(tk.system, 0) }] } },
          endLabel: { show: true, formatter: "Traffic", color: tk.system, fontSize: 12, fontWeight: 600 },
          markLine: {
            silent: true,
            symbol: "none",
            data: [{ xAxis: view.now, label: { formatter: "Now", color: tk.text3, fontSize: 12, position: "end" }, lineStyle: { color: tk.text3, width: 1, type: "solid" } }],
          },
          markArea: {
            silent: true,
            data: [
              [{ xAxis: view.now, itemStyle: { color: rgba(tk.ai, 0.04) } }, { xAxis: view.x1 }],
              ...view.attack.map(([a, b]) => [{ xAxis: a, itemStyle: { color: rgba(tk.bad, 0.12) } }, { xAxis: b }]),
            ],
          },
        },
        {
          name: "What the current machines can handle (measured)",
          type: "line",
          step: "end",
          data: view.capData,
          showSymbol: false,
          lineStyle: { width: 1.5, color: tk.capacity },
          itemStyle: { color: tk.capacity },
          endLabel: { show: true, formatter: "What we can handle\n(measured)", color: tk.text2, fontSize: 12 },
          tooltip: { show: false },
        },
        ...(view.curve && view.curve.length
          ? [
              {
                name: "Forecast",
                type: "line",
                data: view.curve,
                showSymbol: false,
                smooth: 0.3,
                smoothMonotone: "x",
                lineStyle: { width: 2, type: [6, 4], color: fcColor },
                itemStyle: { color: fcColor },
                endLabel: { show: true, formatter: `Forecast\n(next ${Math.round(horizon / 60000)} min)`, color: fcColor, fontSize: 12 },
                markPoint: view.curveCross
                  ? {
                      symbol: "circle",
                      symbolSize: 12,
                      data: [
                        {
                          coord: view.curveCross,
                          itemStyle: { color: tk.warn },
                          label: { show: true, position: "top", formatter: `Would run out of room at ~${hhmm(view.curveCross[0])}`, color: tk.warnText, fontSize: 12, fontWeight: 600 },
                        },
                      ],
                    }
                  : undefined,
              },
            ]
          : view.peak !== null
          ? [
              {
                name: "Forecast peak",
                type: "line",
                data: [[view.now, view.peak], [view.x1, view.peak]],
                showSymbol: false,
                lineStyle: { width: 2, type: [6, 4], color: fcColor },
                endLabel: { show: true, formatter: `Forecast peak\n(next ${Math.round(horizon / 60000)} min)`, color: fcColor, fontSize: 12 },
                markPoint: view.peakAt
                  ? {
                      symbol: "circle",
                      symbolSize: view.cross ? 12 : 8,
                      data: [
                        {
                          coord: [view.peakAt, view.peak],
                          itemStyle: { color: view.cross ? tk.warn : fcColor },
                          label: view.cross
                            ? { show: true, position: "top", formatter: `Would run out of room by ~${hhmm(view.peakAt)}`, color: tk.warnText, fontSize: 12, fontWeight: 600 }
                            : { show: false },
                        },
                      ],
                    }
                  : undefined,
              },
            ]
          : []),
        {
          name: "Decisions",
          type: "scatter",
          data: view.pins.map((d) => ({ value: [d.t, 0], id: d.d.id, sentence: d.d.sentence })),
          symbolSize: 10,
          itemStyle: { color: tk.ai, borderColor: tk.surface, borderWidth: 2 },
          tooltip: { trigger: "item", formatter: (p: { data: { sentence: string; value: [number] } }) => `<div style="max-width:280px;white-space:normal;font-size:13px">${p.data.sentence}</div><div style="font-size:12px;color:${tk.text3}">${hhmmss(p.data.value[0])} UTC · click for details</div>` },
          z: 10,
        },
      ],
    };
  }, [view, tk, horizon]);

  return (
    <Card
      className="h-[316px]"
      title={`Traffic: now and the next ${Math.round(horizon / 60000)} minutes (requests/s)`}
      right={<TrustChip />}
    >
      {view.actual.length === 0 ? (
        <div className="t-body grid flex-1 place-items-center px-6 text-center text-text-2">
          {liveNoRequests
            ? "No requests have reached the app in the last 30 minutes: Prometheus is answering and the app copies are up, but it has no request data (no test traffic is running). Open Replay to watch a recorded run."
            : "No traffic data yet."}
        </div>
      ) : (
        <EChart option={option} className="min-h-0 flex-1" reduce={reduce} onClick={(p) => {
          const d = (p as { data?: { id?: number } }).data;
          if (d?.id && onPin) onPin(d.id);
        }} />
      )}
      <div className="t-cap mt-1 flex justify-between gap-2 text-text-3">
        <span>
          {view.useProm ? "Prometheus, 15 s" : "loop passes, 30 s"}
          {view.curve && curveCaption(view.f) ? ` · ${curveCaption(view.f)}` : view.peak !== null ? " · forecast: peak only" : ""} · capacity = ready app copies × {useStore.getState().config?.capacity?.per_pod_rps ?? "—"} req/s (load test), max {useStore.getState().config?.capacity?.slots_per_machine ?? "—"} per machine
        </span>
        <span className="truncate">{view.gaps.length ? view.gaps.slice(-1).map(([a, b]) => `No data from ${hhmmss(a)} to ${hhmmss(b)}`)[0] : ""}</span>
      </div>
    </Card>
  );
}
