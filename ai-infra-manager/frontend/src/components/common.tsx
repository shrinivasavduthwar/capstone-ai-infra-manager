import type { ReactNode } from "react";
import { cn } from "@/lib/utils";

export function Stat({ label, value, sub, className }: { label: string; value: ReactNode; sub?: ReactNode; className?: string }) {
  return (
    <div className={cn("rounded-[var(--radius)] border border-[var(--line)] bg-[var(--panel)] px-4 py-3", className)}>
      <div className="text-[11px] font-medium uppercase tracking-wider text-[var(--muted)]">{label}</div>
      <div className="mono mt-1 text-2xl font-semibold">{value}</div>
      {sub && <div className="mt-0.5 text-xs text-[var(--muted)]">{sub}</div>}
    </div>
  );
}

export function Empty({ children }: { children: ReactNode }) {
  return <div className="rounded-[var(--radius)] border border-dashed border-[var(--line)] p-8 text-center text-sm text-[var(--muted)]">{children}</div>;
}

export function Table({ head, rows, className }: { head: ReactNode[]; rows: ReactNode[][]; className?: string }) {
  return (
    <div className={cn("overflow-x-auto rounded-[var(--radius)] border border-[var(--line)] bg-[var(--panel)]", className)}>
      <table className="w-full text-left text-sm">
        <thead className="text-[11px] uppercase tracking-wider text-[var(--muted)]">
          <tr>
            {head.map((h, i) => (
              <th key={i} className="border-b border-[var(--line)] px-3 py-2 font-medium">
                {h}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((r, i) => (
            <tr key={i} className="border-b border-[var(--line)] last:border-0 hover:bg-[var(--panel-2)]">
              {r.map((c, j) => (
                <td key={j} className="px-3 py-2 align-top">
                  {c}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
