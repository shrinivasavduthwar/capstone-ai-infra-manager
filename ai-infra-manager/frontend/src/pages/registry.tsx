import { Activity, BookOpen, Bot, FlaskConical, History, LayoutDashboard, MessageSquare, ScrollText, Shield, SlidersHorizontal, Trophy, TrendingUp, type LucideIcon } from "lucide-react";
import { lazy, type ComponentType, type LazyExoticComponent } from "react";

export interface PageDef {
  path: string;
  title: string;
  icon: LucideIcon;
  group: "Watch" | "Decide" | "Prove";
  Component: LazyExoticComponent<ComponentType> | ComponentType;
}

const Overview = lazy(() => import("./Overview"));
const AiActivity = lazy(() => import("./AiActivity"));
const Forecast = lazy(() => import("./Forecast"));
const Security = lazy(() => import("./Security"));
const Decisions = lazy(() => import("./Decisions"));
const AskAi = lazy(() => import("./AskAi"));
const WhatIf = lazy(() => import("./WhatIf"));
const Results = lazy(() => import("./Results"));
const FaultLab = lazy(() => import("./FaultLab"));
const Replay = lazy(() => import("./Replay"));
const AuditLog = lazy(() => import("./AuditLog"));

export const PAGES: PageDef[] = [
  { path: "/", title: "Overview", icon: LayoutDashboard, group: "Watch", Component: Overview },
  { path: "/ai-activity", title: "AI Activity", icon: Bot, group: "Watch", Component: AiActivity },
  { path: "/forecast", title: "Forecast", icon: TrendingUp, group: "Watch", Component: Forecast },
  { path: "/security", title: "Security", icon: Shield, group: "Watch", Component: Security },
  { path: "/decisions", title: "Decisions", icon: Activity, group: "Decide", Component: Decisions },
  { path: "/ask", title: "Ask the AI", icon: MessageSquare, group: "Decide", Component: AskAi },
  { path: "/what-if", title: "What-If", icon: SlidersHorizontal, group: "Decide", Component: WhatIf },
  { path: "/results", title: "Results", icon: Trophy, group: "Prove", Component: Results },
  { path: "/fault-lab", title: "Fault Lab", icon: FlaskConical, group: "Prove", Component: FaultLab },
  { path: "/replay", title: "Replay", icon: History, group: "Prove", Component: Replay },
  { path: "/audit", title: "Audit Log", icon: ScrollText, group: "Prove", Component: AuditLog },
];

export const GlossaryIcon = BookOpen;
