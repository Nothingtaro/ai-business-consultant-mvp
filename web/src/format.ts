export const AGENT_LABELS: Record<string, string> = {
  router: "Routing",
  conversation: "Reply",
  advisor: "Direct answer",
  data_analyst: "Data analysis",
  web_research: "Web research",
  problem_framing: "Problem framing",
  root_cause: "Root cause",
  issue_tree: "Issue tree",
  hypotheses: "Hypotheses",
  analytics_plan: "Analytics plan",
  analysis_plan: "Analysis plan",
  financial_assumptions: "Business case",
  capacity_model: "Capacity model",
  experiment_design: "Pilot design",
  insight_synthesis: "Insight synthesis",
  options_evaluation: "Options evaluation",
  executive_memo: "Executive memo",
  deck_outline: "Deck storyline",
  critic: "Red-team review",
  executive_memo_revision: "Memo revision",
  deck_outline_revision: "Deck revision",
};

export const ALL_AGENTS = [
  "advisor", "data_analyst", "web_research", "problem_framing", "root_cause", "issue_tree", "hypotheses", "analytics_plan",
  "analysis_plan", "financial_assumptions", "capacity_model", "experiment_design", "insight_synthesis",
  "options_evaluation", "executive_memo", "deck_outline", "critic",
];

export const MODE_LABELS: Record<string, string> = {
  auto: "Auto", quick: "Quick", focused: "Focused", full: "Full",
  single: "Quick answer", selective: "Focused analysis",
};

export const MODE_HINTS: Record<string, string> = {
  auto: "The router reads the request and runs only the agents it needs.",
  quick: "One agent answers directly, or analyses the uploaded file.",
  focused: "Framing, issue tree, hypotheses, options and a memo, plus root cause or a business case when needed.",
  full: "The full engagement: business case, capacity, pilot design, deck and a red-team review.",
};

export const label = (key: string) => AGENT_LABELS[key] ?? key.replace(/_/g, " ");
export const humanize = (value: string) => value.replace(/_/g, " ");

export function usd(value: number | null | undefined): string {
  if (value == null) return "—";
  if (value < 0.01) return `$${value.toFixed(4)}`;
  return `$${value.toFixed(value < 1 ? 3 : 2)}`;
}

export function duration(seconds: number | null | undefined): string {
  if (seconds == null) return "—";
  if (seconds < 60) return `${Math.round(seconds)} s`;
  const m = Math.floor(seconds / 60);
  const s = Math.round(seconds % 60);
  return `${m} min ${s.toString().padStart(2, "0")} s`;
}

export function tokens(value: number): string {
  return value >= 1000 ? `${(value / 1000).toFixed(value >= 10000 ? 0 : 1)}K` : `${value}`;
}

/** Engine display figures carry "(illustrative)" when they rest on assumptions. */
export function provenanceOf(display: string): "assumption" | "computed" {
  return /illustrative/i.test(display) ? "assumption" : "computed";
}

export function stripIllustrative(display: string): string {
  return display.replace(/\s*\(illustrative\)\s*/i, "").replace(/\.00\b/, "").replace(/^≈\s*/, "≈ ");
}
