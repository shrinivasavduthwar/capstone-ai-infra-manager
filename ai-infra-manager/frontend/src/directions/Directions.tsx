import { Link, useParams } from "react-router-dom";
import { SourceBar } from "@/components/AppShell";
import FlightDeck from "./FlightDeck";
import Ledger from "./Ledger";
import Signal from "./Signal";

export const DIRECTIONS = [
  { id: "a", name: "Flight Deck", note: "dark mission-control ops console", C: FlightDeck },
  { id: "b", name: "Ledger", note: "light editorial analytics", C: Ledger },
  { id: "c", name: "Signal", note: "bold, high-contrast, kinetic", C: Signal },
];

/** Three candidate Command Center directions on the same recorded data (/directions/a|b|c). */
export default function Directions() {
  const { id } = useParams();
  const d = DIRECTIONS.find((x) => x.id === id) ?? DIRECTIONS[0];
  return (
    <div className="flex h-full flex-col">
      <div className="flex flex-wrap items-center gap-3 border-b border-[var(--line)] bg-[var(--panel)] px-3 py-1.5 text-xs">
        {DIRECTIONS.map((x) => (
          <Link key={x.id} to={`/directions/${x.id}`} className={x.id === d.id ? "font-semibold" : "text-[var(--muted)]"}>
            {x.id.toUpperCase()} · {x.name}
          </Link>
        ))}
        <div className="ml-auto">
          <SourceBar />
        </div>
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto">
        <d.C />
      </div>
    </div>
  );
}
