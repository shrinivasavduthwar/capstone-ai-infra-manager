import {
  Activity,
  Bot,
  BrainCircuit,
  FlaskConical,
  Gauge,
  History,
  LineChart,
  ListChecks,
  ScrollText,
  ShieldAlert,
  Sparkles,
  type LucideIcon,
} from "lucide-react";
import type { ComponentType } from "react";
import AiAssistant from "./AiAssistant";
import AuditLog from "./AuditLog";
import CommandCenter from "./CommandCenter";
import Decisions from "./Decisions";
import Experiments from "./Experiments";
import FaultLab from "./FaultLab";
import ForecastPage from "./Forecast";
import LiveAgents from "./LiveAgents";
import ReplayMode from "./ReplayMode";
import Security from "./Security";
import WhatIf from "./WhatIf";

export interface PageDef {
  path: string;
  title: string;
  icon: LucideIcon;
  Component: ComponentType;
  blurb: string;
}

export const PAGES: PageDef[] = [
  { path: "/", title: "Command Center", icon: Gauge, Component: CommandCenter, blurb: "Load, latency, capacity and the latest decision" },
  { path: "/agents", title: "Live Agents", icon: Bot, Component: LiveAgents, blurb: "Every loop pass, agent by agent" },
  { path: "/forecast", title: "Forecast", icon: LineChart, Component: ForecastPage, blurb: "LSTM forecast vs measured demand" },
  { path: "/decisions", title: "Decisions", icon: BrainCircuit, Component: Decisions, blurb: "What the policy chose and why" },
  { path: "/whatif", title: "What-If Simulator", icon: Sparkles, Component: WhatIf, blurb: "Digital-twin what-ifs" },
  { path: "/security", title: "Security", icon: ShieldAlert, Component: Security, blurb: "Findings, vetoes and blocked IPs" },
  { path: "/assistant", title: "AI Assistant", icon: Activity, Component: AiAssistant, blurb: "Grounded answers about the records" },
  { path: "/experiments", title: "Experiments", icon: FlaskConical, Component: Experiments, blurb: "Measured runs and results" },
  { path: "/faults", title: "Fault Lab", icon: ListChecks, Component: FaultLab, blurb: "Failures, recovery and verification" },
  { path: "/audit", title: "Audit Log", icon: ScrollText, Component: AuditLog, blurb: "Every action request, including refusals" },
  { path: "/replay", title: "Replay Mode", icon: History, Component: ReplayMode, blurb: "Play back a recorded run" },
];
