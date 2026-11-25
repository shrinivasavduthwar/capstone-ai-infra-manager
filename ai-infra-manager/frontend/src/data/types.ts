// Event messages from the backend (backend/stratus/events.py). The live WebSocket (?stratus=1) and the replay
// files (experiments/replays/*.json) carry exactly these shapes. Every message has serverTs.

export interface Ev<T = Record<string, unknown>> {
  type: string;
  ts: string;
  serverTs: string;
  data: T;
}

export interface Outcome {
  state: "worked" | "partly" | "didnt" | "checking" | "not_judged" | "not_executed";
  label: string | null;
  text: string | null;
  window?: { from_s: number; to_s: number };
  before_ms?: number | null;
  after_ms?: number;
  max_ms?: number;
}

export interface DecidedBy {
  key: string;
  label: string;
  detail: string;
}

export interface Decision {
  id: number;
  ts: string;
  action: string;
  params: Record<string, unknown>;
  kind: string;
  mode: string;
  policy?: string;
  sentence: string;
  decided_by: DecidedBy;
  status: string | null;
  action_id: number | null;
  saw: { text: string | null; failures: string[]; facts: Record<string, unknown>; series?: { ts: string; rps: number | null; p95: number | null }[] };
  predicted: { text: string; capacity_rps: number | null; twin: string | null; trusted: boolean | null; forecast_usable: boolean };
  did: { text: string; technical: string; execution: string };
  expected: { text: string | null };
  result: Outcome | null;
  reasons: string[];
  pass_id?: number | null;
  actions?: ActionRow[];
}

export interface ActionRow {
  id: number;
  ts: string;
  decision_id: number | null;
  action: string;
  params: Record<string, unknown>;
  requested_by: string;
  /** logged-in username / role for dashboard requests (since 2026-11-24); null otherwise */
  actor?: string | null;
  actor_role?: string | null;
  mode: string;
  dry_run: boolean;
  status: string;
  message: string;
  verified: boolean;
  before: Record<string, unknown>;
  after: Record<string, unknown>;
  s3_key: string | null;
}

export interface Tick {
  source: "prometheus" | "loop pass";
  rps?: number | null;
  rps5?: number | null;
  p95_ms?: number | null;
  ready?: number | null;
  spec?: number | null;
  machines?: number | null;
  workers_ready?: number | null;
  joining?: number | null;
  error_pct?: number | null;
  passId?: number;
}

export interface ForecastEv {
  usable: boolean;
  trusted: boolean | null;
  model: string | null;
  horizonS: number | null;
  madeAt: string | null;
  peak: number | null;
  peakConservative: number | null;
  peakInS: number | null;
  why: string | null;
  errorRatio: number | null;
  rpsNow: number | null;
  valMaeAtPeak: number | null;
  /** full 10-min curve (req/s per step after madeAt); absent when only the peak was recorded */
  curve?: number[];
  curveStepS?: number;
  curveSource?: "recorded" | "recomputed_offline";
  /** offline recomputes only: the model re-run and the run's largest |recomputed − recorded| peak (req/s) */
  curveModel?: string;
  curveMaxDiffRps?: number;
}

export interface MachineNode {
  name: string;
  role: "server" | "worker" | "loadgen";
  instanceType?: string | null;
  instanceTypeSource?: string;
  state: "provisioning" | "ready" | "notready" | "draining" | "removed";
  since: number;
  decisionId?: number | null;
  reconstructed?: boolean;
  usage?: { cpu?: number; mem?: number } | null;
}

export interface Pod {
  name: string;
  node: string | null;
  state: "pending" | "ready" | "terminating" | "failed" | "removed";
  since: number;
  decisionId?: number | null;
}

export interface Block {
  ip: string;
  ttlMinutes: number | null;
  blockedAt: string;
  expiresAt: string | null;
  actionId: number;
  reason: string | null;
  decisionId: number | null;
  expired?: boolean;
}

export interface PassSummary {
  passId: number;
  mode: string;
  policy: string;
  passMs: number | null;
  timings: Record<string, number>;
  collectDetail?: Record<string, number> | null;
  agents: {
    monitoring?: string;
    problems?: unknown[];
    failure: string[];
    cost?: string;
    costProposals?: unknown[];
    security?: string;
    posture?: string | null; // configuration / account findings (separate from active threats since 2026-11-25)
    securityProposals?: unknown[];
    vetoes?: string[];
    recovery?: { action?: string; params?: Record<string, unknown> } | null;
    anomaly?: { score?: number | null; threshold?: number | null; anomalous?: boolean | null } | null;
    // the recorded reason behind each status, in plain words (backend events.agent_reasons; absent in older replays)
    reasons?: { monitoring?: string | null; cost?: string | null; security?: string | null; posture?: string | null };
  };
  decision: { id?: number; action?: string; params?: Record<string, unknown> };
  considered: { source?: string; action: string; params?: Record<string, unknown>; why_not?: string | null }[];
  decidedBy: DecidedBy | null;
  errors: Record<string, string>;
  overrun?: unknown;
  ts?: string;
}

export interface Config {
  sla_ms: number;
  max_pods: number;
  min_pods: number;
  max_worker_nodes: number;
  max_machines: number;
  mode: string;
  policy: string;
  forecaster: string;
  loop_interval_s: number;
  verify_after_s: number;
  outcome_window_s: [number, number];
  capacity: {
    per_pod_rps: number;
    slots_per_machine: number;
    server_saturated_rps: number | null;
    source: string;
    steps: { pods: number; max_rps_within_sla: number; rps_per_pod: number; saturated: boolean }[];
    assumptions: string[];
    label: string;
  } | null;
  prices: { worker_usd_per_hour: number; server_usd_per_hour: number; label: string; source: string; region: string };
  forecast_band: null | unknown;
  forecast_band_reason: string;
  /** scripts/demo_traffic.sh: the backend reads the loadgen/demo-traffic Deployment (read-only) */
  test_traffic?: { running: boolean; rps: number | null; source: string } | null;
  live_mode?: string;
  live_policy?: string;
  last_pass?: string | null;
  loop_active?: boolean;
  fault_lab_live?: boolean;
  infra_watch?: { enabled: boolean; error: string | null };
}

export interface ReplayMeta {
  file: string;
  run: string;
  title: string;
  scenario: string;
  start: string;
  end: string;
  duration_s: number;
  mode_note: string;
  source: string;
  passes: number;
  decisions: number;
  fault_at: string | null;
  infra: string;
  traffic: string;
  exported_at: string;
  events: number;
}
