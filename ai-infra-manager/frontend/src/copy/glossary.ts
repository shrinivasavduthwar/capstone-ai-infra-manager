// Glossary (spec section F, adapted: traffic in requests per SECOND, forecast horizon and SLA from config).
export interface Term {
  term: string;
  tech: string;
  def: string;
}

export const GLOSSARY: Term[] = [
  { term: "App copies", tech: "pods", def: "Identical running copies of the web app. More copies = more requests handled at once." },
  { term: "Machines", tech: "nodes (EC2 instances)", def: "The cloud computers the app copies run on. Machine 1 is the main server; it also runs the control plane and monitoring. Workers are added and removed by the AI." },
  { term: "Response time", tech: "p95 latency", def: "How long 95 out of 100 requests take to get an answer." },
  { term: "Traffic", tech: "requests per second (req/s)", def: "How many requests the app receives each second (1-minute average)." },
  { term: "Error rate", tech: "5xx rate", def: "The share of requests that failed." },
  { term: "What we can handle", tech: "capacity", def: "The most traffic the current machines and app copies can serve within the response-time target, from our measured load test (about 52.7 req/s per app copy, at most 4 per machine)." },
  { term: "Forecast", tech: "prediction", def: "The AI's estimate of the highest traffic in the next few minutes. Our forecaster gives one value, so no range is drawn." },
  { term: "Forecast trust", tech: "trust gate", def: "The forecast is only used when its recent error and the traffic pattern are within limits chosen on validation data; otherwise the AI reacts to live traffic." },
  { term: "Roll back", tech: "rollback", def: "Switch back to the last app version that passed its checks." },
  { term: "Blocked address", tech: "IP block (block_ip)", def: "An internet address refused (403) for a set time; the block expires by itself." },
  { term: "Industry tools", tech: "Kubernetes HPA + AWS Auto Scaling", def: "The standard automatic scaling we compare against." },
  { term: "Cost per hour", tech: "on-demand EC2 list price", def: "What the running machines cost per hour at AWS list prices (estimate; real billing lags hours)." },
  { term: "Moving app copies", tech: "draining", def: "Safely shifting copies off a machine before removing it." },
  { term: "Recommend mode", tech: "mode=recommend", def: "The AI decides and records what it would do, but nothing is executed." },
  { term: "Decided by", tech: "hybrid_p1", def: "Which part of our live policy (hybrid_p1) or which agent chose an action. The labels below are the component names in the code." },
  { term: "Rules v2", tech: "trigger rules_v2", def: "Fixed rules on measured traffic (agents/rules_v2.py, settings chosen on validation): fill every ready machine with its 4 app copies; ask for a worker when the planned traffic is above 60% of the server's planned 208 req/s (4 × 52), i.e. above about 125 req/s." },
  { term: "Rules v2 + forecast", tech: "trigger forecast", def: "A Rules v2 scale-up that the same rules would not have taken without the forecast: the forecast's 10-minute peak minus its validation error raised the planned traffic above the 60% limit." },
  { term: "Rules v2 (SLA rule)", tech: "trigger sla", def: "Response time (p95) is above the 300 ms target and the ready machines have room: app copies go straight to what those machines can run." },
  { term: "Twin safety override", tech: "trigger twin_safety", def: "No rule acted, but the digital twin predicted response time above the target at the planned traffic: app copies go to full, otherwise a worker is added." },
  { term: "RL policy (PPO)", tech: "trigger ppo", def: "A reinforcement-learning policy that only decides whether to remove the worker, and only when allowed: a worker exists, none is joining, no cooldown, and the twin predicts the server alone stays under the target." },
  { term: "Day 4 rules", tech: "policy rules", def: "The earlier decision agent (Day 4 tests): needed app copies = traffic / 36.4 req/s (70% of the measured 52 per copy); a worker when that is more than the machines can run." },
  { term: "Security agent", tech: "security", def: "Blocks an address after a brute-force pattern in the app's login logs (at least 30 failed logins in 10 minutes and at least 50% of its attempts failing)." },
  { term: "Recovery agent", tech: "recovery", def: "Proposes the fix for a fault the failure agent found: roll back a bad version, restart an app copy or replace a dead machine." },
  { term: "Operator", tech: "requested_by human", def: "A person with the Operator role confirmed the action in the dashboard; the same guardrails and audit apply." },
  { term: "Verifier (undo)", tech: "verifier", def: "Checks every action after 60 s and undoes a scale-down that clearly made things worse." },
  { term: "Digital twin", tech: "twin v1 (queueing model)", def: "A simulation of the app fitted on our measurements. Accurate at steady load, optimistic during fast ramps." },
  { term: "Audit log", tech: "actions table + S3", def: "Every requested change, including refused ones, written before it runs (write-ahead) to Postgres and S3." },
];

export const glossaryFor = (tech: string) => GLOSSARY.find((g) => g.tech.startsWith(tech) || g.term.toLowerCase() === tech.toLowerCase());
