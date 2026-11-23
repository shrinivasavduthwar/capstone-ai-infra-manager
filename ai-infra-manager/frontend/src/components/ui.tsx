import * as Dialog from "@radix-ui/react-dialog";
import * as Tip from "@radix-ui/react-tooltip";
import { animate, motion, useMotionValue, useTransform } from "framer-motion";
import { AlertTriangle, CheckCircle2, CircleDashed, HelpCircle, Loader2, X, XOctagon } from "lucide-react";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { glossaryFor } from "@/copy/glossary";
import { COPY } from "@/copy/strings";
import { useAuth } from "@/lib/auth";
import { cn } from "@/lib/utils";
import { dur, ease, useMotion } from "@/motion/tokens";
import type { Outcome } from "@/data/types";

export function Logo({ size = 24 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" aria-hidden>
      <rect width="24" height="24" rx="6" fill="var(--system)" />
      <rect x="5" y="8.5" width="9" height="2.5" rx="1.25" fill="var(--surface)" />
      <rect x="7" y="13" width="12" height="2.5" rx="1.25" fill="var(--surface)" opacity=".75" />
      <circle cx="17.5" cy="9.75" r="1.9" fill="var(--logo-dot)" />
    </svg>
  );
}

export function Card({ title, right, children, className, icon, tint }: { title?: ReactNode; right?: ReactNode; children: ReactNode; className?: string; icon?: ReactNode; tint?: "ai" }) {
  return (
    <section className={cn("card flex min-h-0 flex-col p-5", tint === "ai" && "bg-ai-soft", className)}>
      {(title || right) && (
        <header className="mb-3 flex items-center justify-between gap-3">
          <h2 className="t-card flex min-w-0 items-center gap-2 truncate text-text-1">
            {icon}
            {title}
          </h2>
          {right}
        </header>
      )}
      {children}
    </section>
  );
}

export function Answer({ children }: { children: ReactNode }) {
  return <p className="t-card mb-4 text-text-1">{children}</p>;
}

type Tone = "neutral" | "system" | "ai" | "ok" | "warn" | "bad";
const TONE: Record<Tone, string> = {
  neutral: "bg-surface-2 text-text-2 border-border",
  system: "bg-system-soft text-system border-transparent",
  ai: "bg-ai-soft text-ai border-transparent",
  ok: "bg-ok-soft text-ok border-transparent",
  warn: "bg-warn-soft text-warn border-transparent",
  bad: "bg-bad-soft text-bad border-transparent",
};
export function Chip({ tone = "neutral", children, className, outline, title }: { tone?: Tone; children: ReactNode; className?: string; outline?: boolean; title?: string }) {
  return (
    <span
      title={title}
      className={cn(
        "t-cap inline-flex shrink-0 items-center gap-1 whitespace-nowrap rounded-full border px-2 py-0.5",
        TONE[tone],
        outline && "bg-transparent border-current",
        className,
      )}
    >
      {children}
    </span>
  );
}

export function OutcomeChip({ o, mode }: { o: Outcome | null | undefined; mode?: string }) {
  if (!o || o.state === "not_executed") return <Chip tone="neutral">{mode === "recommend" ? "Recommended only" : "Not executed"}</Chip>;
  if (o.state === "worked") return <Chip tone="ok"><CheckCircle2 size={14} strokeWidth={1.5} />Worked</Chip>;
  if (o.state === "partly") return <Chip tone="warn"><AlertTriangle size={14} strokeWidth={1.5} />Partly</Chip>;
  if (o.state === "didnt") return <Chip tone="bad"><XOctagon size={14} strokeWidth={1.5} />Didn't help</Chip>;
  if (o.state === "checking") return <Chip tone="ai"><Loader2 size={14} strokeWidth={1.5} className="animate-spin" />Checking…</Chip>;
  return <Chip tone="neutral" title={o.text ?? undefined}><HelpCircle size={14} strokeWidth={1.5} />Not judged</Chip>;
}

/** Numbers count (0.6 s, standard), at most one display update per second, <1% changes swap instantly. */
export function AnimatedNumber({ value, digits = 0, className, prefix = "", suffix = "" }: { value: number | null | undefined; digits?: number; className?: string; prefix?: string; suffix?: string }) {
  const { reduce, d } = useMotion();
  const mv = useMotionValue(value ?? 0);
  const fmt = useRef(new Intl.NumberFormat("en-US", { maximumFractionDigits: digits, minimumFractionDigits: digits }));
  const text = useTransform(mv, (v) => `${prefix}${fmt.current.format(v)}${suffix}`);
  const last = useRef(0);
  const pending = useRef<number | null>(null);
  useEffect(() => {
    if (value === null || value === undefined) return;
    const go = (v: number) => {
      last.current = Date.now();
      const cur = mv.get();
      if (reduce || cur === 0 || Math.abs(v - cur) / Math.max(1e-9, Math.abs(cur)) < 0.01) mv.set(v);
      else animate(mv, v, { duration: d(dur.count), ease: ease.standard });
    };
    const wait = 1000 - (Date.now() - last.current);
    if (wait <= 0) go(value);
    else {
      pending.current = value;
      const id = setTimeout(() => pending.current !== null && go(pending.current), wait);
      return () => clearTimeout(id);
    }
  }, [value, reduce]); // eslint-disable-line react-hooks/exhaustive-deps
  if (value === null || value === undefined) return <span className={cn("num", className)}>—</span>;
  return <motion.span className={cn("num", className)}>{text}</motion.span>;
}

export function Ring({ value, label, center, sub }: { value: number | null; label: string; center: string; sub?: string }) {
  const r = 26;
  const c = 2 * Math.PI * r;
  const v = value === null ? 0 : Math.max(0, Math.min(1, value));
  const color = value === null ? "var(--border)" : v > 0.9 ? "var(--bad-fill)" : v > 0.75 ? "var(--warn-fill)" : "var(--system)";
  return (
    <div className="flex flex-col items-center gap-1" title={sub}>
      <div className="relative size-16">
        <svg viewBox="0 0 64 64" className="size-16 -rotate-90">
          <circle cx="32" cy="32" r={r} fill="none" stroke="var(--border)" strokeWidth="6" />
          <motion.circle cx="32" cy="32" r={r} fill="none" stroke={color} strokeWidth="6" strokeLinecap="round" strokeDasharray={c} animate={{ strokeDashoffset: c * (1 - v) }} transition={{ duration: dur.count, ease: ease.standard }} />
        </svg>
        <div className="num absolute inset-0 grid place-items-center text-[15px] font-semibold text-text-1">{center}</div>
      </div>
      <div className="t-cap text-center text-text-2">{label}</div>
    </div>
  );
}

export function EmptyState({ icon, children, className }: { icon?: ReactNode; children: ReactNode; className?: string }) {
  return (
    <div className={cn("flex flex-1 flex-col items-center justify-center gap-2 rounded-[12px] border border-dashed border-border p-6 text-center text-text-2", className)}>
      {icon ?? <CircleDashed size={20} strokeWidth={1.5} className="text-text-3" />}
      <div className="t-body max-w-md">{children}</div>
    </div>
  );
}

export function Skeleton({ className }: { className?: string }) {
  return <div className={cn("skeleton", className)} />;
}

export function Tooltip({ content, children }: { content: ReactNode; children: ReactNode }) {
  return (
    <Tip.Root delayDuration={200}>
      <Tip.Trigger asChild>{children}</Tip.Trigger>
      <Tip.Portal>
        <Tip.Content sideOffset={6} className="t-cap z-50 max-w-xs rounded-[8px] border border-border bg-surface px-3 py-2 text-text-1" style={{ boxShadow: "var(--shadow-pop)" }}>
          {content}
        </Tip.Content>
      </Tip.Portal>
    </Tip.Root>
  );
}

/** Technical term with a dotted underline + glossary tooltip (deeper pages only). */
export function Gloss({ tech, children }: { tech: string; children?: ReactNode }) {
  const g = glossaryFor(tech);
  if (!g) return <>{children ?? tech}</>;
  return (
    <Tooltip content={<><b>{g.term}</b> ({g.tech}): {g.def}</>}>
      <span className="gloss" tabIndex={0}>{children ?? tech}</span>
    </Tooltip>
  );
}

export function Button({ children, onClick, variant = "primary", disabled, className, type = "button", title }: { children: ReactNode; onClick?: () => void; variant?: "primary" | "ghost" | "danger" | "outline"; disabled?: boolean; className?: string; type?: "button" | "submit"; title?: string }) {
  const v = {
    primary: "bg-system text-on-accent hover:opacity-90",
    ghost: "text-text-2 hover:bg-surface-2",
    danger: "bg-bad-fill text-on-accent hover:opacity-90",
    outline: "border border-border-strong text-text-1 hover:bg-surface-2",
  }[variant];
  return (
    <button type={type} title={title} disabled={disabled} onClick={onClick} className={cn("t-label inline-flex h-9 items-center justify-center gap-2 rounded-[8px] px-3 transition-colors disabled:cursor-not-allowed disabled:opacity-50", v, className)}>
      {children}
    </button>
  );
}

/** A button that only an Operator can use. Viewers see it disabled with the spec's tooltip; the server checks too. */
export function OperatorButton(props: Parameters<typeof Button>[0]) {
  const { can } = useAuth();
  if (can("operator")) return <Button {...props} />;
  return (
    <Tooltip content={COPY.empty.viewer}>
      <span tabIndex={0}>
        <Button {...props} disabled onClick={undefined} />
      </span>
    </Tooltip>
  );
}

export function ConfirmDialog({ open, onOpenChange, title, body, verb, onConfirm, danger, busy }: { open: boolean; onOpenChange: (o: boolean) => void; title: string; body: ReactNode; verb: string; onConfirm: () => void; danger?: boolean; busy?: boolean }) {
  return (
    <Dialog.Root open={open} onOpenChange={onOpenChange}>
      <Dialog.Portal>
        <Dialog.Overlay className="fixed inset-0 z-40" style={{ background: "var(--scrim)" }} />
        <Dialog.Content
          className="fixed left-1/2 top-1/2 z-50 w-[440px] max-w-[92vw] -translate-x-1/2 -translate-y-1/2 rounded-[16px] border border-border bg-surface p-6"
          style={{ boxShadow: "var(--shadow-dialog)" }}
          onOpenAutoFocus={(e) => e.preventDefault()}
        >
          <Dialog.Title className="t-card text-text-1">{title}</Dialog.Title>
          <Dialog.Description asChild>
            <div className="t-body mt-2 text-text-2">{body}</div>
          </Dialog.Description>
          <div className="mt-6 flex justify-end gap-2">
            <Dialog.Close asChild>
              <Button variant="outline">Cancel</Button>
            </Dialog.Close>
            <Button variant={danger ? "danger" : "primary"} onClick={onConfirm} disabled={busy}>
              {busy && <Loader2 size={16} className="animate-spin" />}
              {verb}
            </Button>
          </div>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}

export function Drawer({ open, onOpenChange, title, children, width = 480 }: { open: boolean; onOpenChange: (o: boolean) => void; title: ReactNode; children: ReactNode; width?: number }) {
  return (
    <Dialog.Root open={open} onOpenChange={onOpenChange}>
      <Dialog.Portal>
        <Dialog.Overlay className="fixed inset-0 z-40" style={{ background: "var(--scrim)" }} />
        <Dialog.Content
          className="fixed right-0 top-0 z-50 flex h-full max-w-[100vw] flex-col border-l border-border bg-surface"
          style={{ width, boxShadow: "var(--shadow-dialog)" }}
        >
          <div className="flex items-center justify-between border-b border-border px-5 py-4">
            <Dialog.Title className="t-card text-text-1">{title}</Dialog.Title>
            <Dialog.Close asChild>
              <button className="rounded-[8px] p-1 text-text-2 hover:bg-surface-2" aria-label="Close">
                <X size={18} strokeWidth={1.5} />
              </button>
            </Dialog.Close>
          </div>
          <div className="min-h-0 flex-1 overflow-y-auto p-5">{children}</div>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}

export function Segmented<T extends string>({ value, options, onChange, size = "md" }: { value: T; options: { value: T; label: ReactNode }[]; onChange: (v: T) => void; size?: "sm" | "md" }) {
  return (
    <div className="inline-flex rounded-[8px] border border-border bg-surface-2 p-0.5">
      {options.map((o) => (
        <button
          key={o.value}
          onClick={() => onChange(o.value)}
          className={cn("t-label rounded-[8px] px-2.5", size === "sm" ? "py-0.5" : "py-1", value === o.value ? "bg-surface text-text-1 shadow-[var(--shadow-card)]" : "text-text-2")}
        >
          {o.label}
        </button>
      ))}
    </div>
  );
}

export function useDebounced<T>(v: T, ms: number): T {
  const [x, setX] = useState(v);
  useEffect(() => {
    const id = setTimeout(() => setX(v), ms);
    return () => clearTimeout(id);
  }, [v, ms]);
  return x;
}
