// Thin client for api/main.py. Types cover only what the UI renders; the
// report payload is the Python FinalConsultingReport serialised as JSON.

export type Mode = "auto" | "quick" | "focused" | "full";

export interface ModelInfo { id: string; label: string; input_per_mtok: number; output_per_mtok: number; context_window: number; family: string; summary: string; current: boolean; est_full_run_usd: number }
export interface Meta { models: ModelInfo[]; default_model: string; server_has_key: boolean; modes: Mode[]; max_run_cost_usd: number | null; demo_available: boolean }
export interface SampleCase { name: string; problem: string; budget: string; geography: string; target_customers: string; constraints: string; expected_output: string; economics: unknown }
export interface DemoRunInfo { slug: string; name: string; steps: number; cost_usd: number; mode: string }

export interface RoutingDecision { intent: string; archetype: string; complexity: string; expected_output: string; is_diagnostic: boolean; needs_economics: boolean; wants_slides?: boolean; capabilities: string[]; confidence: string; rationale: string }
export interface ExecutionPlan { mode: "single" | "selective" | "full"; steps: string[]; layers: string[][]; source: string; decision: RoutingDecision | null; notes: string[] }
export interface StepUsage { step_key: string; step_title: string; model: string; input_tokens: number; output_tokens: number; cache_creation_input_tokens: number; cache_read_input_tokens: number; latency_seconds: number; cost_usd: number }

/* eslint-disable @typescript-eslint/no-explicit-any */
export interface Report {
  business_input: { problem: string; budget: string; geography: string; target_customers: string; constraints: string; expected_output: string };
  execution_plan: ExecutionPlan | null;
  conversation_reply: { reply: string } | null;
  advisor_answer: { answer: string; key_points: string[]; assumptions: string[]; caveats: string[]; recommended_next_step: string; deeper_analysis_recommended: boolean; deeper_analysis_reason: string } | null;
  data_insight: { headline: string; findings: string[]; business_implications: string[]; data_limitations: string[]; recommended_next_analyses: string[] } | null;
  root_cause: { symptom: string; driver_tree: { driver: string; sub_drivers: string[]; likelihood: string; evidence_for: string; evidence_needed: string; test: string }[]; most_likely_root_causes: string[]; ruled_out_or_unlikely: string[]; validation_plan: string[] } | null;
  web_research: { summary: string; facts: { claim: string; source_ids: number[]; as_of: string; confidence: string }[]; gaps: string[]; sources: { id: number; url: string; title: string; page_age: string; cited: boolean }[]; searches: number; fetches: number; dropped_claims: number } | null;
  options_evaluation: { criteria: { name: string; weight_pct: number; rationale: string }[]; options: { option: string; description: string; is_do_nothing: boolean; scores: { criterion: string; score: number; rationale: string }[]; weighted_score: number; rank: number; key_risk: string }[]; leading_option: string; margin_over_next: number; decisive_tradeoff: string; warnings: string[] } | null;
  problem_framing: { decision_question: string; scq: { situation: string; complication: string; question: string }; context_summary: string[]; success_criteria: string[]; key_unknowns: string[]; scope?: { decision_owner: string; in_scope: string[]; out_of_scope: string[] } } | null;
  issue_tree: { branches: { name: string; questions: string[]; sub_branches: string[] }[]; branch_logic: string; highest_leverage_branches: string[]; mece_check?: string } | null;
  hypotheses: { hypotheses: { hypothesis: string; why_it_matters: string; evidence_needed: string; potential_decision_impact: string; disconfirming_evidence?: string }[]; initial_lean: string } | null;
  insight_synthesis: { key_insights: string[]; observations: string[]; business_implications: string[]; confidence_level: string; limitations: string[]; recommended_actions: string[] } | null;
  executive_memo: { recommendation: string; rationale: string[]; financial_implications: string; risks_and_mitigations: { risk: string; why_it_matters?: string; mitigation: string }[]; priority_actions?: PriorityAction[] } | null;
  action_plan: { next_30_days: string[]; next_60_days: string[]; next_90_days: string[]; priority_actions?: PriorityAction[] };
  financial_model: { base: FinancialScenario; low: FinancialScenario; high: FinancialScenario } | null;
  capacity_model: { max_supportable_customers_steady_state: number | null; max_supportable_customers_during_onboarding: number | null; warnings: string[] } | null;
  experiment_design: { smoke_test: Experiment; beta_test: Experiment } | null;
  deck_outline: { governing_thought: string; slides: { slide_id: string; action_title: string; core_message: string }[] } | null;
  critic: { overall_score: number; strengths: string[]; weaknesses: string[]; critical_gaps: string[]; red_team_challenges: string[]; final_verdict: string; most_important_fix?: string } | null;
  data_analysis_results: { title: string; summary: string }[];
  unsupported_figures?: Record<string, number[]>;
  usage: { steps: StepUsage[] };
  [key: string]: any;
}
export interface PriorityAction { action: string; priority: "P1" | "P2" | "P3"; impact: string; effort: string; owner: string; timing: string; success_metric: string; addresses: string }
export interface FinancialScenario { display_figures: Record<string, string>; canonical_figures: Record<string, number | null>; payback_month: number | null; currency: string; horizon_months: number; warnings: string[] }
export interface Experiment { purpose: string; feasible: boolean; infeasibility_reasons: string[]; n_per_arm_required: number; n_per_arm_planned: number; achieved_power: number | null }

export interface RunError { kind: string; message: string; detail?: string; retryable: boolean }
export type RunStatus = "queued" | "running" | "done" | "failed" | "cancelled" | "interrupted" | "awaiting_input";
export interface RunSummary { id: string; thread_id: string; title: string; mode: string; status: RunStatus; stop_requested: boolean; resumable: boolean; created_at: string; steps: number | null; steps_done: number; cost_usd: number | null }
export interface RunDetail extends RunSummary {
  message: string; request: Record<string, any>; model: string; plan: ExecutionPlan | null; completed: string[];
  report: Report | null; error: RunError | null; wall_seconds: number | null;
  events?: RunEvent[]; pending?: Pending | null; steering?: { message: string; at: number }[];
}
export interface ClarifyingQuestion { question: string; options: string[]; why: string }
/** A run paused before any agent ran: the router's questions and, for a full engagement, a go-ahead. */
export interface Pending { questions: ClarifyingQuestion[]; needs_approval: boolean; estimate_usd: number; can_focus: boolean }
export interface ThreadSummary { id: string; title: string; status: RunStatus; stop_requested: boolean; updated_at: string; turns: number; cost_usd: number }
export interface ThreadDetail extends ThreadSummary { runs: RunDetail[] }
type Stamp = { seq: number; at: number; ts?: number };
export type RunEvent = Stamp & (
  | { type: "started" }
  | { type: "plan"; plan: ExecutionPlan }
  | { type: "step"; key: string; title: string; done: number; total: number }
  | { type: "step_started"; key: string; title: string; steered: number }
  | { type: "step_finished"; key: string; title: string; seconds: number; cost_usd: number; summary: string }
  | { type: "step_failed"; key: string; title: string; error: string }
  | { type: "steer"; message: string }
  | { type: "needs_input"; pending: Pending }
  | { type: "answered"; answers: { question: string; answer: string }[]; note: string; focused: boolean }
  | { type: "done"; wall_seconds: number; cost_usd: number }
  | { type: "failed"; error: RunError }
  | { type: "stopping" }
  | { type: "resumed" }
  | { type: "cancelled"; error: RunError }
);

/** Events after which a run's stream ends. */
export const FINAL_EVENTS = new Set(["done", "failed", "cancelled", "needs_input"]);

async function json<T>(response: Response): Promise<T> {
  if (!response.ok) {
    let message = `Request failed (${response.status}).`;
    try { const body = await response.json(); if (body?.detail) message = typeof body.detail === "string" ? body.detail : message; } catch { /* keep default */ }
    throw new Error(message);
  }
  return response.json() as Promise<T>;
}

export const api = {
  meta: () => fetch("/api/meta").then(json<Meta>),
  sampleCases: () => fetch("/api/sample-cases").then(json<SampleCase[]>),
  demoRuns: () => fetch("/api/demo-runs").then(json<DemoRunInfo[]>),
  demoRun: (slug: string) => fetch(`/api/demo-runs/${slug}`).then(json<{ name: string; report: Report }>),
  runs: () => fetch("/api/runs").then(json<RunSummary[]>),
  run: (id: string) => fetch(`/api/runs/${id}`).then(json<RunDetail>),
  startRun: (body: Record<string, unknown>) =>
    fetch("/api/runs", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }).then(json<{ run_id: string }>),
  rerun: (id: string, body: { model: string; api_key?: string }) =>
    fetch(`/api/runs/${encodeURIComponent(id)}/rerun`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }).then(json<{ run_id: string }>),
  cancel: (id: string) =>
    fetch(`/api/runs/${encodeURIComponent(id)}/cancel`, { method: "POST" }).then(json<RunSummary>),
  answer: (id: string, body: { answers: { question: string; answer: string }[]; note?: string; focused?: boolean; api_key?: string }) =>
    fetch(`/api/runs/${encodeURIComponent(id)}/answer`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }).then(json<RunSummary>),
  steer: (id: string, message: string) =>
    fetch(`/api/runs/${encodeURIComponent(id)}/steer`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ message }) }).then(json<RunSummary>),
  resume: (id: string, body: { api_key?: string }) =>
    fetch(`/api/runs/${encodeURIComponent(id)}/resume`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }).then(json<RunSummary>),
  remove: async (id: string) => {
    const response = await fetch(`/api/runs/${encodeURIComponent(id)}`, { method: "DELETE" });
    if (!response.ok && response.status !== 404) await json(response);
  },
  threads: () => fetch("/api/threads").then(json<ThreadSummary[]>),
  thread: (id: string) => fetch(`/api/threads/${encodeURIComponent(id)}`).then(json<ThreadDetail>),
  removeThread: async (id: string) => {
    const response = await fetch(`/api/threads/${encodeURIComponent(id)}`, { method: "DELETE" });
    if (!response.ok && response.status !== 404) await json(response);
  },
  upload: (file: File) => {
    const form = new FormData();
    form.append("file", file);
    return fetch("/api/datasets", { method: "POST", body: form }).then(json<{ dataset_id: string; profile: { file_name: string; row_count: number; column_count: number } }>);
  },
  events: (id: string, onEvent: (event: RunEvent) => void): (() => void) => {
    const source = new EventSource(`/api/runs/${id}/events`);
    source.onmessage = (message) => {
      const event = JSON.parse(message.data) as RunEvent;
      onEvent(event);
      if (FINAL_EVENTS.has(event.type)) source.close();
    };
    source.onerror = () => source.close();
    return () => source.close();
  },
  exportUrl: (id: string, kind: "deck" | "pdf" | "pptx" | "md") =>
    kind === "deck" ? `/api/runs/${encodeURIComponent(id)}/deck.pdf` : `/api/runs/${encodeURIComponent(id)}/export.${kind}`,
};
