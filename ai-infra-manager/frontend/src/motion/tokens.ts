import { useReducedMotion } from "framer-motion";
import { create } from "zustand";
import { replay } from "@/data/sources";
import { useStore } from "@/data/store";

// Spec section E / G.6
export const dur = { instant: 0.1, fast: 0.16, base: 0.24, slow: 0.4, count: 0.6, draw: 0.7, stagger: 0.08, beat: 0.16 };
export const ease = {
  standard: [0.2, 0, 0, 1] as [number, number, number, number],
  exit: [0.4, 0, 1, 1] as [number, number, number, number],
  emphasized: [0.3, 0, 0, 1] as [number, number, number, number],
};
export const layoutSpring = { type: "spring" as const, stiffness: 420, damping: 38, mass: 1 };

function readLS(k: string): string | null {
  try {
    return localStorage.getItem(k);
  } catch {
    return null;
  }
}
function writeLS(k: string, v: string) {
  try {
    localStorage.setItem(k, v);
  } catch {
    /* storage blocked: the choice lasts for this page only */
  }
}

interface Prefs {
  theme: "light" | "dark";
  reduce: boolean;
  setTheme: (t: "light" | "dark") => void;
  setReduce: (r: boolean) => void;
}

const urlTheme = new URLSearchParams(location.search).get("theme");
const urlReduce = new URLSearchParams(location.search).get("reduce");
export const usePrefs = create<Prefs>((set) => ({
  theme: (urlTheme as "light" | "dark") || (readLS("stratus.theme") as "light" | "dark") || "light",
  reduce: urlReduce === "1" || readLS("stratus.reduce") === "1",
  setTheme: (theme) => {
    writeLS("stratus.theme", theme);
    set({ theme });
  },
  setReduce: (reduce) => {
    writeLS("stratus.reduce", reduce ? "1" : "0");
    set({ reduce });
  },
}));

/** Motion settings for a component: reduced motion (OS or in-app), replay speed scaling. */
export function useMotion() {
  const os = useReducedMotion();
  const app = usePrefs((s) => s.reduce);
  const source = useStore((s) => s.source);
  const reduce = !!os || app;
  const speed = source === "replay" ? Math.max(1, replay.speed) : 1;
  const d = (sec: number) => (reduce ? 0.12 : Math.max(0.1, sec / speed));
  return { reduce, speed, d, pulses: !reduce && speed < 5, stagger: !reduce && speed < 5 ? dur.stagger : 0 };
}
