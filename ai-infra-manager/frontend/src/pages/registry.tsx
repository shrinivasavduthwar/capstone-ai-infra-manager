import { Activity, BookOpen, Bot, FlaskConical, History, LayoutDashboard, MessageSquare, ScrollText, Shield, SlidersHorizontal, Trophy, TrendingUp, type LucideIcon } from "lucide-react";
import type { ComponentType } from "react";

export interface PageDef {
  path: string;
  title: string;
  icon: LucideIcon;
  group: "Watch" | "Decide" | "Prove";
  Component: ComponentType;
}

import Overview from "./Overview";
import AiActivity from "./AiActivity";
import Forecast from "./Forecast";
import Security from "./Security";
import Decisions from "./Decisions";
import AskAi from "./AskAi";
import WhatIf from "./WhatIf";
import Results from "./Results";
import FaultLab from "./FaultLab";
import Replay from "./Replay";
import AuditLog from "./AuditLog";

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
