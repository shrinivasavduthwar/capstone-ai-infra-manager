import { LogOut, Pause, Play, Radio, SkipBack, SkipForward } from "lucide-react";
import { NavLink, Outlet, useLocation } from "react-router-dom";
import { useAuth } from "@/lib/auth";
import { useData } from "@/lib/data";
import { fmtTime } from "@/lib/series";
import { cn } from "@/lib/utils";
import { PAGES } from "@/pages/registry";
import { Badge } from "./ui/badge";
import { Button } from "./ui/button";

export default function AppShell() {
  const { me, logout } = useAuth();
  const loc = useLocation();
  const page = PAGES.find((p) => p.path === loc.pathname) ?? PAGES[0];
  return (
    <div className="flex h-full min-h-0">
      <aside className="hidden w-56 shrink-0 flex-col border-r border-[var(--line)] bg-[var(--panel)] md:flex">
        <div className="px-4 py-4">
          <div className="text-[11px] uppercase tracking-[0.2em] text-[var(--muted)]">capstone</div>
          <div className="font-semibold">Infra Manager</div>
        </div>
        <nav className="flex-1 space-y-0.5 overflow-y-auto px-2">
          {PAGES.map((p) => (
            <NavLink
              key={p.path}
              to={p.path}
              end
              className={({ isActive }) =>
                cn(
                  "flex items-center gap-2.5 rounded-md px-2.5 py-1.5 text-sm text-[var(--muted)] hover:bg-[var(--panel-2)] hover:text-[var(--fg)]",
                  isActive && "bg-[var(--panel-2)] font-medium text-[var(--fg)]",
                )
              }
            >
              <p.icon className="size-4" />
              {p.title}
            </NavLink>
          ))}
        </nav>
        <div className="border-t border-[var(--line)] p-3 text-xs">
          <div className="flex items-center justify-between">
            <span className="truncate">{me?.username}</span>
            <Badge tone={me?.role === "viewer" ? "neutral" : "accent"}>{me?.role}</Badge>
          </div>
          <Button variant="ghost" size="sm" className="mt-2 w-full justify-start" onClick={logout}>
            <LogOut /> Sign out
          </Button>
        </div>
      </aside>
      <div className="flex min-w-0 flex-1 flex-col">
        <header className="flex flex-wrap items-center gap-3 border-b border-[var(--line)] px-4 py-2.5">
          <div className="min-w-0 flex-1">
            <h1 className="truncate text-base font-semibold">{page.title}</h1>
            <p className="truncate text-xs text-[var(--muted)]">{page.blurb}</p>
          </div>
          <SourceBar />
        </header>
        <main className="min-h-0 flex-1 overflow-y-auto p-4">
          <Outlet />
        </main>
      </div>
    </div>
  );
}

export function SourceBar() {
  const d = useData();
  return (
    <div className="flex flex-wrap items-center gap-2 text-xs">
      <div className="inline-flex rounded-md border border-[var(--line)] p-0.5">
        {(["live", "replay"] as const).map((s) => (
          <button
            key={s}
            onClick={() => d.setSource(s)}
            className={cn("rounded px-2.5 py-1 capitalize", d.source === s ? "bg-[var(--panel-2)] font-medium" : "text-[var(--muted)]")}
          >
            {s}
          </button>
        ))}
      </div>
      {d.source === "live" ? (
        <span className="inline-flex items-center gap-1.5 text-[var(--muted)]">
          <Radio className={cn("size-3.5", d.ws === "open" ? "live-dot text-[var(--good)]" : "text-[var(--warn)]")} />
          stream {d.ws}
        </span>
      ) : (
        <ReplayTransport compact />
      )}
      {d.latest && <span className="mono text-[var(--muted)]">{fmtTime(d.latest.ts)} UTC</span>}
      {d.error && <Badge tone="bad">{d.error}</Badge>}
    </div>
  );
}

export function ReplayTransport({ compact = false }: { compact?: boolean }) {
  const { replay: r } = useData();
  if (!r.total) return <span className="text-[var(--muted)]">no recorded run</span>;
  return (
    <div className={cn("flex items-center gap-2", !compact && "w-full")}>
      <select
        className="max-w-48 rounded border border-[var(--line)] bg-[var(--panel)] px-1.5 py-1"
        value={r.session?.start}
        onChange={(e) => {
          const s = r.sessions.find((x) => x.start === e.target.value);
          if (s) r.choose(s);
        }}
        aria-label="Recorded run"
      >
        {r.sessions.map((s) => (
          <option key={s.start} value={s.start}>
            {s.start.slice(0, 16).replace("T", " ")} · {s.passes} passes
          </option>
        ))}
      </select>
      <Button size="icon" variant="ghost" className="h-7 w-7" onClick={() => r.setCursor(0)} aria-label="To start">
        <SkipBack />
      </Button>
      <Button size="icon" variant="outline" className="h-7 w-7" onClick={() => r.setPlaying(!r.playing)} aria-label="Play or pause">
        {r.playing ? <Pause /> : <Play />}
      </Button>
      <Button size="icon" variant="ghost" className="h-7 w-7" onClick={() => r.setCursor(r.total - 1)} aria-label="To end">
        <SkipForward />
      </Button>
      <input
        type="range"
        min={0}
        max={r.total - 1}
        value={r.cursor}
        onChange={(e) => r.setCursor(Number(e.target.value))}
        className={cn("accent-[var(--accent)]", compact ? "w-32" : "flex-1")}
        aria-label="Replay position"
      />
      <select
        className="rounded border border-[var(--line)] bg-[var(--panel)] px-1 py-1"
        value={r.speed}
        onChange={(e) => r.setSpeed(Number(e.target.value))}
        aria-label="Speed"
      >
        {[10, 30, 60, 120, 300].map((s) => (
          <option key={s} value={s}>
            {s}×
          </option>
        ))}
      </select>
      <span className="mono text-[var(--muted)]">
        {r.cursor + 1}/{r.total}
      </span>
    </div>
  );
}
