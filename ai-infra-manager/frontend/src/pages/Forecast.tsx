import { TrendingUp, TriangleAlert } from "lucide-react";
import { useMemo } from "react";
import { useShallow } from "zustand/react/shallow";
import { EChart, useTokens, type EOption } from "@/charts/EChart";
import { Answer, Card, EmptyState, Tooltip } from "@/components/ui";
import { COPY } from "@/copy/strings";
import { curveCaption, curvePoints, firstCrossing } from "@/data/forecast";
import { hhmm, hhmmss, mmss } from "@/data/format";
import { useStore, valueAt } from "@/data/store";
import { useMotion } from "@/motion/tokens";
import { TrustChip } from "./overview/HeroChart";
import { CurveCard } from "./forecast/CurveCard";

/** Each usable forecast (its peak within the horizon) vs the measured maximum over that same horizon. */
function score(forecasts: { t: number; usable: boolean; peak: number | null; horizonS: number | null; trusted: boolean | null; valMaeAtPeak: number | null }[], rps: { t: number; v: number }[], now: number) {
  const rows: { t: number; pred: number; actual: number; trusted: boolean | null; within: boolean | null }[] = [];
  for (const f of forecasts) {
    if (!f.usable || f.peak === null || !f.horizonS) continue;
    const end = f.t + f.horizonS * 1000;
    if (end > now) continue;
    const fut = rps.filter((p) => p.t > f.t && p.t <= end);
    if (!fut.length) continue;
    const actual = Math.max(...fut.map((p) => p.v));
    rows.push({ t: f.t, pred: f.peak, actual, trusted: f.trusted, within: f.valMaeAtPeak !== null ? Math.abs(f.peak - actual) <= f.valMaeAtPeak : null });
  }
  const errs = rows.filter((r) => r.actual > 0).map((r) => Math.abs(r.pred - r.actual) / r.actual).sort((a, b) => a - b);
  const w = rows.filter((r) => r.within !== null);
  return {
    rows,
    typical: errs.length ? Math.round(100 * errs[Math.floor(errs.length / 2)]) : null,
    within: w.length ? Math.round((100 * w.filter((r) => r.within).length) / w.length) : null,
  };
}

export default function Forecast() {
  const tk = useTokens();
  const { reduce } = useMotion();
  const s = useStore(useShallow((x) => ({ forecasts: x.forecasts, rps: x.rpsLoop, clock: x.clock, f: x.forecast, cap: x.capacity })));
  const res = useMemo(() => score(s.forecasts.filter((f) => f.t <= s.clock), s.rps, s.clock), [s.forecasts, s.rps, s.clock]);
  const f = s.f;
  const capNow = valueAt(s.cap, s.clock);
  const peak = f?.usable ? f.peakConservative ?? f.peak : null;
  const peakAt = f?.usable && f.madeAt && f.peakInS !== null ? Date.parse(f.madeAt) + f.peakInS * 1000 : null;
  const option: EOption = useMemo(
    () => ({
      grid: { left: 44, right: 170, top: 28, bottom: 28 },
      tooltip: { trigger: "axis", backgroundColor: tk.surface, borderColor: tk.border, textStyle: { color: tk.text1, fontSize: 12 } },
      xAxis: { type: "time", axisLabel: { color: tk.text3, fontSize: 12, formatter: (v: number) => hhmm(v) }, axisLine: { lineStyle: { color: tk.border } }, splitLine: { show: false } },
      yAxis: { type: "value", min: 0, splitNumber: 4, name: "req/s", nameTextStyle: { color: tk.text3, fontSize: 12 }, axisLabel: { color: tk.text3, fontSize: 12 }, splitLine: { lineStyle: { color: tk.border, type: "dashed" } } },
      series: [
        { name: "Measured peak in the next 10 min", type: "line", data: res.rows.map((r) => [r.t, Math.round(r.actual * 10) / 10]), showSymbol: false, smooth: 0.3, smoothMonotone: "x", lineStyle: { color: tk.system, width: 2 }, itemStyle: { color: tk.system }, endLabel: { show: true, formatter: "Measured peak", color: tk.system, fontSize: 12, offset: [4, 10] } },
        { name: "Predicted peak (made at this time)", type: "line", data: res.rows.map((r) => [r.t, Math.round(r.pred * 10) / 10]), showSymbol: false, smooth: 0.3, smoothMonotone: "x", lineStyle: { color: tk.ai, width: 2, type: [6, 4] }, itemStyle: { color: tk.ai }, endLabel: { show: true, formatter: "Predicted peak", color: tk.ai, fontSize: 12, offset: [4, -10] } },
      ],
    }),
    [res.rows, tk],
  );
  // with a full curve: its first point above capacity (the true crossing); without one: the peak and its time
  const pts = curvePoints(f);
  const cr = pts ? firstCrossing(pts, capNow, s.clock) : null;
  const coming = pts ? cr !== null : peak !== null && capNow !== null && peak > capNow && peakAt !== null && peakAt > s.clock;
  const crossAt = cr ? cr[0] : peakAt;
  const crossVal = cr ? Math.max(...pts!.map(([, v]) => v)) : peak;
  return (
    <div className="space-y-4">
      <Answer>
        {res.rows.length
          ? `Over the ${res.rows.length} forecasts that can be checked here, the predicted peak was typically ${res.typical}% off the measured one.`
          : "No forecast here can be checked yet: each one needs its full 10 minutes to pass, and the forecaster needs one compressed day of history first."}
      </Answer>
      <div className="grid grid-cols-3 gap-4">
        <Card title="Typical error">
          <div className="t-hero text-text-1">{res.typical !== null ? `${res.typical}%` : "—"}</div>
          <div className="t-cap mt-1 text-text-3">median |predicted − measured peak| / measured, over {res.rows.length} forecasts</div>
        </Card>
        <Card title="Within its validation error">
          <div className="t-hero text-text-1">{res.within !== null ? `${res.within}%` : "—"}</div>
          <div className="t-cap mt-1 text-text-3">share of forecasts within ± the model's validation MAE at that step (no prediction interval is produced)</div>
        </Card>
        <Card title="Trust right now" right={<TrustChip />}>
          <div className="t-body text-text-1">{!f ? "—" : !f.usable ? COPY.trust.learning : f.trusted === false ? "Not trusted — the AI reacts to live traffic" : f.trusted ? "Reliable — the trust gate passed" : COPY.trust.noGateWhy}</div>
          <div className="t-cap mt-1 text-text-3">
            model {f?.model ?? "—"} · recent error {f?.errorRatio != null ? `${f.errorRatio.toFixed(2)}×` : "—"} its validation error
          </div>
        </Card>
      </div>
      {f?.usable && f.trusted === false && (
        <div className="t-body flex items-start gap-2 rounded-[12px] bg-warn-soft p-4 text-text-1">
          <TriangleAlert size={18} strokeWidth={1.5} className="mt-0.5 shrink-0 text-warn" />
          <span>The forecast is not trusted right now: {f.why ?? "the trust gate failed"}. So the AI is reacting to live traffic instead of predicting.</span>
        </div>
      )}
      <CurveCard />
      <div className="grid grid-cols-12 gap-4">
        <Card className="col-span-8 h-[360px]" title="Predicted vs measured peak (requests/s)">
          {res.rows.length === 0 ? <EmptyState>{COPY.empty.forecastWarming}</EmptyState> : <EChart option={option} className="min-h-0 flex-1" reduce={reduce} />}
        </Card>
        <Card className="col-span-4 h-[360px]" title="Coming up" icon={<TrendingUp size={16} strokeWidth={1.5} className="text-ai" />}>
          {coming ? (
            <div className="t-body rounded-[12px] bg-warn-soft p-3 text-text-1">
              {cr
                ? `Traffic expected to pass the ${Math.round(capNow!)} req/s the current machines can handle at ~${hhmm(crossAt!)} (in ${mmss(crossAt! - s.clock)}), peaking near ${Math.round(crossVal!)} req/s.`
                : `Traffic expected to reach about ${Math.round(peak!)} req/s, more than the ${Math.round(capNow!)} req/s the current machines can handle, by ~${hhmm(peakAt!)} (in ${mmss(peakAt! - s.clock)}).`}
              <div className="t-cap mt-1 text-text-3">
                forecast made {hhmmss(f!.t)} UTC · {f!.trusted === false ? "not trusted" : f!.trusted ? "trusted" : "no trust check recorded"}
                {pts && curveCaption(f) ? ` · ${curveCaption(f)}` : " · peak only (curve not recorded), so this is the peak time, not the first crossing"}
              </div>
            </div>
          ) : (
            <EmptyState>{peak !== null ? `No crossing expected: the forecast peak (~${Math.round(peak)} req/s) is within what the current machines can handle${capNow !== null ? ` (${Math.round(capNow)} req/s)` : ""}.` : "No forecast right now, so no warnings."}</EmptyState>
          )}
          <Tooltip content={s.f?.why ?? ""}>
            <p className="t-cap mt-2 text-text-3">Forecast = the highest traffic expected in the next {Math.round((f?.horizonS ?? 600) / 60)} minutes ({pts ? "the full curve is drawn on Overview" : "one value"}, no range).</p>
          </Tooltip>
        </Card>
      </div>
    </div>
  );
}
