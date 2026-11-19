// Shapes returned by backend/main.py (read-only API). Only fields the UI uses are typed strictly.

export type Role = "viewer" | "operator" | "admin";

export interface Me {
  username: string;
  role: Role;
}

export interface Forecast {
  model?: string;
  usable?: boolean;
  why?: string;
  made_at?: string;
  horizon_s?: number;
  rps?: number[];
  rps_now?: number;
  rps_peak?: number;
  peak_in_s?: number;
  val_mae_at_peak?: number;
  demand_peak_conservative?: number;
}

export interface PassSummary {
  time: string;
  demand?: {
    rps_1m?: number | null;
    rps_5m?: number | null;
    p95?: number | null;
    cpu_util?: number | null;
    replicas_available?: number | null;
    error_rate_5xx?: number | null;
  };
  state?: {
    replicas_spec?: number;
    replicas_available?: number;
    asg_desired?: number;
    workers_ready?: number;
    workers_joining?: number;
    web_node_selector?: unknown;
  };
  monitoring?: {
    status?: string;
    problems?: unknown[];
    forecast?: Forecast;
    anomaly?: { score?: number; threshold?: number; anomalous?: boolean; unusual_features?: Record<string, number> };
  };
  failures?: Array<Record<string, unknown>>;
  cost?: { status?: string; usd_per_hour?: number; proposals?: unknown[] };
  security?: { status?: string; counts?: Record<string, number>; proposals?: unknown[]; vetoes?: unknown[] };
  recovery?: unknown;
  decision?: {
    id?: number;
    action: string;
    params?: Record<string, unknown>;
    mode?: string;
    reasons?: string[];
    considered?: Array<{ source?: string; action: string; params?: Record<string, unknown>; confidence?: number; why_not?: string | null }>;
  };
  action?: { id?: number; status?: string; message?: string } | null;
  verification?: unknown[];
  errors?: Record<string, string>;
  policy?: string;
  scaling?: {
    action?: string;
    params?: Record<string, unknown>;
    kind?: string;
    trigger?: string;
    proactive?: boolean;
    policy_detail?: Record<string, unknown>;
    why_not?: string | null;
  } | null;
  timings?: Record<string, number>;
}

export interface Pass {
  id: number;
  ts: string;
  decision_id: number | null;
  policy: string;
  mode: string;
  pass_ms: number | null;
  decide_ms: number | null;
  summary?: PassSummary;
}

export interface ActionRow {
  id: number;
  ts: string;
  decision_id: number | null;
  action: string;
  params: Record<string, unknown>;
  requested_by: string;
  mode: string;
  dry_run: boolean;
  status: string;
  message: string;
  verified: boolean;
  before: Record<string, unknown>;
  after: Record<string, unknown>;
  s3_key: string | null;
}

export interface DecisionRow {
  id: number;
  ts: string;
  action: string;
  params: Record<string, unknown>;
  reasons: string[];
  simulated: Record<string, unknown> | null;
  policy: string;
  mode: string;
}

export interface AgentReport {
  id: number;
  ts: string;
  agent: string;
  status: string;
  findings: Record<string, unknown>;
  proposed_action: Record<string, unknown> | null;
  confidence: number;
}

export interface ReplaySession {
  start: string;
  end: string;
  passes: number;
  actions: number;
  policies: string[];
  modes: string[];
}

export interface Replay {
  start: string;
  end: string;
  passes: Pass[];
  actions: ActionRow[];
}

export type StreamEvent =
  | { type: "hello"; user: string }
  | { type: "pass"; id: number; data: Pass }
  | { type: "action" | "action_update"; id: number; data: ActionRow }
  | { type: "decision"; id: number; data: DecisionRow }
  | { type: "agent_report"; id: number; data: AgentReport }
  | { type: "metrics"; id: number; data: Record<string, unknown> };
