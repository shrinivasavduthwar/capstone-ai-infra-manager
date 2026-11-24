import { CheckCircle2, TriangleAlert } from "lucide-react";
import { useMemo } from "react";
import { useShallow } from "zustand/react/shallow";
import { EChart, rgba, useTokens, type EOption } from "@/charts/EChart";
import { Card, Chip, Tooltip } from "@/components/ui";
import { COPY } from "@/copy/strings";
import { hhmm, hhmmss } from "@/data/format";
import { buildHero } from "@/data/hero";
import { missing, useStore } from "@/data/store";
import { useMotion } from "@/motion/tokens";

export { withGaps } from "@/data/hero";

const WINDOW = 30 * 60_000;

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

// Series names double as ECharts merge keys (replaceMerge by name): keep them unique and stable.
const S_TRAFFIC = "Traffic (measured)";
const S_FORECAST = "Forecast";
const S_CAP = "What the current machines can handle (measured)";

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
      source: x.source,
      // Live, Prometheus ticks arriving (ready/spec) but no request rate in any of them: nothing sends requests
      liveNoRequests: x.source === "live" && x.latest.t !== undefined && x.rps.length === 0,
      testTraffic: x.config?.test_traffic ?? null,
    })),
  );
  // the clock moves 4x per second in replay; the chart redraws on new data or every ~2 s of data time
  const bucket = Math.floor(s.clock / 2000);
  const horizon = (s.f?.horizonS ?? 600) * 1000;
  const view = useMemo(() => {
    const now = s.clock;
    const runStart = useStore.getState().replayMeta?.start;
    const x0 = Math.max(now - WINDOW, runStart ? Date.parse(runStart) : 0);
    const h = buildHero({ now, x0, horizonMs: horizon, rps: s.rps, rpsLoop: s.rpsLoop, cap: s.cap, forecast: s.f,
                          source: s.source, liveNoRequests: s.liveNoRequests });
    // pins: decisions that were executed or recommended (refused / failed attempts are in Decisions, not pinned)
    const pins = s.decisions.filter((d) => d.t >= x0 && d.t <= now && d.d.action !== "wait" && d.d.status !== "rejected" && d.d.status !== "failed");
    const attack = Object.values(s.blocks).map((b) => [Date.parse(b.blockedAt), Math.min(now, b.expiresAt ? Date.parse(b.expiresAt) : now)] as [number, number]).filter(([a, b]) => b > x0 && a <= now);
    return { ...h, now, x0, x1: now + horizon, trusted: h.fc?.trusted !== false, pins, attack };
  }, [bucket, s.rps, s.rpsLoop, s.cap, s.f, s.decisions, s.blocks, s.source, s.liveNoRequests, horizon]); // eslint-disable-line react-hooks/exhaustive-deps

  if (!view.actual.length) missing("traffic series");
  const nothing = !view.actual.length && !view.capData.length && !view.forecastKind;
  const option: EOption = useMemo(() => {
    const fcColor = view.trusted ? tk.ai : rgba(tk.ai, 0.3);
    const mins = Math.round(horizon / 60000);
    const firstT = view.actual.length ? view.actual[0][0] : view.now;
    const shortTraffic = view.now - Math.max(firstT, view.x0) < 0.25 * (view.x1 - view.x0);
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
          // measured first; to the right of Now only the forecast exists
          const p = ps.find((x) => x.seriesName === S_TRAFFIC && x.value[1] !== null) ?? ps.find((x) => x.seriesName === S_FORECAST);
          if (!p || p.value[1] === null) return "";
          const label = p.seriesName === S_TRAFFIC ? "Traffic (measured)" : "Forecast peak";
          return `<div style="font-size:12px;color:${tk.text3}">${label}</div><div style="font-size:20px;font-weight:600">${Math.round(p.value[1] as number)} req/s</div><div style="font-size:12px;color:${tk.text3}">${hhmmss(p.value[0])} UTC</div>`;
        },
      },
      series: [
        // 3. capacity: bottom layer, across the whole chart
        {
          name: S_CAP,
          type: "line",
          step: "end",
          z: 2,
          data: view.capData,
          showSymbol: false,
          lineStyle: { width: 1.5, color: tk.capacity },
          itemStyle: { color: tk.capacity },
          endLabel: { show: true, formatter: "What we can handle\n(measured)", color: tk.text2, fontSize: 12 },
          tooltip: { show: false },
          markArea: { silent: true, data: [[{ xAxis: view.now, itemStyle: { color: rgba(tk.ai, 0.04) } }, { xAxis: view.x1 }]] },
        },
        // 2. forecast: a FLAT dashed line at the peak, only right of Now; violet dot at the peak time; amber
        //    marker where the forecast first runs out of room (the full curve is on the Forecast page only)
        ...(view.forecastKind
          ? [
              {
                name: S_FORECAST,
                type: "line",
                z: 3,
                data: view.forecastPts,
                showSymbol: false,
                lineStyle: { width: 2, type: [6, 4], color: fcColor },
                itemStyle: { color: fcColor },
                endLabel: { show: true, formatter: `Forecast peak\n(next ${mins} min)`, color: fcColor, fontSize: 12 },
                markPoint: {
                  symbol: "circle",
                  data: [
                    ...(view.peakAt !== null && view.peak !== null
                      ? [{ coord: [view.peakAt, view.peak], symbolSize: 8, itemStyle: { color: fcColor }, label: { show: false } }]
                      : []),
                    ...(view.cross
                      ? [{
                          coord: view.cross,
                          symbolSize: 12,
                          itemStyle: { color: tk.warn },
                          label: { show: true, position: "top", formatter: `Would run out of room at ~${hhmm(view.cross[0])}`, color: tk.warnText, fontSize: 12, fontWeight: 600 },
                        }]
                      : []),
                  ],
                },
              },
            ]
          : []),
        // 1. measured traffic: top layer, measured request rate only, ends at Now
        {
          name: S_TRAFFIC,
          type: "line",
          z: 5,
          data: view.actual,
          showSymbol: false,
          smooth: 0.3,
          smoothMonotone: "x",
          connectNulls: false,
          lineStyle: { width: 2.5, color: tk.system },
          itemStyle: { color: tk.system },
          areaStyle: { color: { type: "linear", x: 0, y: 0, x2: 0, y2: 1, colorStops: [{ offset: 0, color: rgba(tk.system, 0.16) }, { offset: 1, color: rgba(tk.system, 0) }] } },
          // above-left of its last point, so it never sits on the forecast that starts at Now
          // short run so far (label would hang over the y axis): put it above-right of the line end instead
          endLabel: shortTraffic
            ? { show: true, formatter: "Traffic (measured)", color: tk.system, fontSize: 12, fontWeight: 600, align: "left", offset: [4, -16] }
            : { show: true, formatter: "Traffic (measured)", color: tk.system, fontSize: 12, fontWeight: 600, align: "right", offset: [-6, -16] },
          markLine: {
            silent: true,
            symbol: "none",
            data: [{ xAxis: view.now, label: { formatter: "Now", color: tk.text3, fontSize: 12, position: "end" }, lineStyle: { color: tk.text3, width: 1, type: "solid" } }],
          },
          markArea: {
            silent: true,
            data: view.attack.map(([a, b]) => [{ xAxis: a, itemStyle: { color: rgba(tk.bad, 0.12) } }, { xAxis: b }]),
          },
        },
        {
          name: "Decisions",
          type: "scatter",
          z: 10,
          data: view.pins.map((d) => ({ value: [d.t, 0], id: d.d.id, sentence: d.d.sentence })),
          symbolSize: 10,
          itemStyle: { color: tk.ai, borderColor: tk.surface, borderWidth: 2 },
          tooltip: { trigger: "item", formatter: (p: { data: { sentence: string; value: [number] } }) => `<div style="max-width:280px;white-space:normal;font-size:13px">${p.data.sentence}</div><div style="font-size:12px;color:${tk.text3}">${hhmmss(p.data.value[0])} UTC · click for details</div>` },
        },
      ],
    };
  }, [view, tk, horizon]);

  const caption = [
    view.actual.length ? (view.useProm ? "Traffic: Prometheus, 15 s" : "Traffic: loop passes, 30 s") : null,
    view.actual.length && s.testTraffic?.running ? `test traffic (Locust, ~${s.testTraffic.rps} req/s)` : null,
    view.forecastKind ? "forecast: highest expected traffic in the next 10 min (full curve on the Forecast page)" : null,
    view.capData.length ? `capacity = ready app copies × ${useStore.getState().config?.capacity?.per_pod_rps ?? "—"} req/s (load test), max ${useStore.getState().config?.capacity?.slots_per_machine ?? "—"} per machine` : null,
  ].filter(Boolean).join(" · ");

  return (
    <Card
      className="h-[316px]"
      title={`Traffic: now and the next ${Math.round(horizon / 60000)} minutes (requests/s)`}
      right={<TrustChip />}
    >
      {nothing ? (
        <div className="t-body grid flex-1 place-items-center px-6 text-center text-text-2">
          {s.liveNoRequests
            ? "No requests have reached the app in the last 30 minutes: Prometheus is answering and the app copies are up, but it has no request data (no test traffic is running). Open Replay to watch a recorded run."
            : "No traffic data yet."}
        </div>
      ) : (
        <EChart option={option} className="min-h-0 flex-1" reduce={reduce} onClick={(p) => {
          const d = (p as { data?: { id?: number } }).data;
          if (d?.id && onPin) onPin(d.id);
        }} />
      )}
      {!nothing && view.missing.length > 0 && (
        <div className="t-cap mt-1 text-warn" data-testid="hero-missing">
          {view.missing.map((m) => m.text).join(" · ")}
        </div>
      )}
      <div className="t-cap mt-1 flex justify-between gap-2 text-text-3">
        <span>{caption}</span>
        <span className="truncate">{view.gaps.length ? view.gaps.slice(-1).map(([a, b]) => `No data from ${hhmmss(a)} to ${hhmmss(b)}`)[0] : ""}</span>
      </div>
    </Card>
  );
}
