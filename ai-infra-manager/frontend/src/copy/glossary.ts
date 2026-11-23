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
  { term: "Decided by", tech: "hybrid_p1", def: "Our live policy: rules v2 (safety and capacity), the forecast rule for early scale-up, a digital-twin safety override, and a PPO reinforcement-learning policy that may remove a worker. Faults are handled by the failure, recovery and security agents." },
  { term: "Digital twin", tech: "twin v1 (queueing model)", def: "A simulation of the app fitted on our measurements. Accurate at steady load, optimistic during fast ramps." },
  { term: "Audit log", tech: "actions table + S3", def: "Every requested change, including refused ones, written before it runs (write-ahead) to Postgres and S3." },
];

export const glossaryFor = (tech: string) => GLOSSARY.find((g) => g.tech.startsWith(tech) || g.term.toLowerCase() === tech.toLowerCase());
