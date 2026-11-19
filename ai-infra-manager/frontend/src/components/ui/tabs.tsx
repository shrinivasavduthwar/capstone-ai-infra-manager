import * as TabsPrimitive from "@radix-ui/react-tabs";
import * as React from "react";
import { cn } from "@/lib/utils";

export const Tabs = TabsPrimitive.Root;
export const TabsList = ({ className, ...p }: React.ComponentProps<typeof TabsPrimitive.List>) => (
  <TabsPrimitive.List className={cn("inline-flex gap-1 rounded-md border border-[var(--line)] p-1", className)} {...p} />
);
export const TabsTrigger = ({ className, ...p }: React.ComponentProps<typeof TabsPrimitive.Trigger>) => (
  <TabsPrimitive.Trigger
    className={cn(
      "rounded px-3 py-1 text-xs font-medium text-[var(--muted)] data-[state=active]:bg-[var(--panel-2)] data-[state=active]:text-[var(--fg)]",
      className,
    )}
    {...p}
  />
);
export const TabsContent = TabsPrimitive.Content;
