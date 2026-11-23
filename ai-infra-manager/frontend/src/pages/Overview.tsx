import { useState } from "react";
import { DecisionDrawer } from "@/components/DecisionDrawer";
import { StatusBanner } from "./overview/Banner";
import { DecisionPanel } from "./overview/DecisionPanel";
import { HeroChart } from "./overview/HeroChart";
import { KpiRow } from "./overview/Kpis";
import { CapacityRings, MachineStrip } from "./overview/Machines";

/** Is everything OK? → How much traffic, and what's coming? → What did the AI just do, and why? → What is it costing? */
export default function Overview() {
  const [open, setOpen] = useState<number | null>(null);
  return (
    <div className="flex flex-col gap-4">
      <StatusBanner />
      <KpiRow />
      <div className="grid grid-cols-12 gap-4">
        <div className="col-span-8">
          <HeroChart onPin={setOpen} />
        </div>
        <div className="col-span-4">
          <DecisionPanel onOpen={setOpen} />
        </div>
      </div>
      <div className="grid grid-cols-12 gap-4">
        <div className="col-span-8">
          <MachineStrip />
        </div>
        <div className="col-span-4">
          <CapacityRings />
        </div>
      </div>
      <DecisionDrawer id={open} onClose={() => setOpen(null)} />
    </div>
  );
}
