// All user-facing copy (spec section F). Calm, plain, specific. "requests", never "users" or "visitors".
export const COPY = {
  product: "Stratus",
  productSub: "Cloud Infrastructure Manager",
  banner: {
    healthy: "Everything is running normally",
    acting: "The AI is handling something",
    attention: "Something needs attention",
    critical: "Service is affected",
    offline: "Not receiving live data",
    connecting: "Connecting to live data…",
  },
  empty: {
    noDecisions: "No decisions yet. The AI is watching and will act when something needs it.",
    noAttacks: "No attacks detected in the last hour.",
    forecastWarming: "The AI needs one compressed day of traffic history before it can forecast.",
    noRuns: "No recorded runs yet. Runs are saved automatically when you start a test scenario.",
    viewer: "You need the Operator role to do this.",
    noMachines: "Machine details are not available from this source.",
  },
  trust: {
    reliable: "Forecast reliable",
    untrusted: "Forecast not trusted right now — reacting to live traffic",
    learning: "Learning — not enough history yet to forecast",
    noGate: "No trust check recorded",
    noGateWhy: "This run predates the forecast trust gate (added 2026-11-20), so no trust result was recorded; the forecast was used as it was.",
  },
  mode: { autonomous: "Acting automatically", recommend: "Recommending only", manual: "Manual mode" },
  sim: "Simulation by the digital twin — an estimate. Nothing is changed.",
};

export const STEP_LABEL: Record<string, string> = {
  watch: "Watch",
  predict: "Predict",
  decide: "Decide",
  act: "Act",
  check: "Check",
  explain: "Explain",
};

export const ACTION_LABEL: Record<string, string> = {
  scale_pods: "App copies",
  scale_nodes: "Machines",
  rollback: "Roll back",
  restart_pod: "Restart",
  replace_node: "Replace machine",
  block_ip: "Block address",
  wait: "No change",
};
