import type { ExecutionPlan, RunStatus, StepUsage } from "../api";
import { ALL_AGENTS, MODE_LABELS, duration, humanize, label, tokens, usd } from "../format";
import type { Section } from "./Report";

export interface PlanState {
  plan: ExecutionPlan | null;
  completed: Set<string>;
  finishedAt: Record<string, number>;
  status: RunStatus;
  usage: StepUsage[];
  wallSeconds: number | null;
  model: string | null;
}

type AgentStatus = "done" | "running" | "queued" | "failed";

export function PlanPanel({ state, sections }: { state: PlanState; sections: Section[] }) {
  const { plan } = state;
  const usageByKey = Object.fromEntries(state.usage.map((u) => [u.step_key, u]));
  const activeLayer = plan?.layers.findIndex((layer) => layer.some((k) => !state.completed.has(k))) ?? -1;

  const statusOf = (key: string, layerIndex: number): AgentStatus => {
    if (state.completed.has(key)) return "done";
    if (layerIndex === activeLayer) return state.status === "failed" ? "failed" : state.status === "running" ? "running" : "queued";
    return "queued";
  };

  const totalCost = state.usage.reduce((sum, u) => sum + u.cost_usd, 0);
  const totalIn = state.usage.reduce((sum, u) => sum + u.input_tokens + u.cache_creation_input_tokens + u.cache_read_input_tokens, 0);
  const totalOut = state.usage.reduce((sum, u) => sum + u.output_tokens, 0);
  // Web research is opt-in, not a routing choice, so it is never listed as "not needed".
  const skipped = plan ? ALL_AGENTS.filter((k) => k !== "web_research" && !plan.steps.includes(k)) : [];
  const revisions = state.usage.filter((u) => u.step_key.endsWith("_revision"));

  return (
    <>
      <div className="panel-section">
        <h2>How this was handled {plan && <span>{MODE_LABELS[plan.mode]}</span>}</h2>
        {!plan && <><div className="skel" style={{ width: "90%" }} /><div className="skel" style={{ width: "70%" }} /></>}
        {plan?.decision && <p className="route-why">{plan.decision.rationale}</p>}
        {plan && !plan.decision && <p className="route-why">{plan.source === "user" ? "You chose the mode, so the router was skipped." : plan.source === "resume" ? "Resumed from a saved checkpoint." : "Ran the full workflow."}</p>}
        {plan?.decision && (
          <div className="route-meta">
            <span className="tag">{humanize(plan.decision.intent)}</span>
            {plan.decision.archetype !== "other" && <span className="tag">{humanize(plan.decision.archetype)}</span>}
            <span className="tag">{plan.decision.complexity} complexity</span>
            {plan.decision.confidence !== "high" && <span className="tag medium">{plan.decision.confidence} confidence</span>}
          </div>
        )}
        {plan?.notes.map((note, i) => <p key={i} className="route-why small" style={{ marginTop: 8 }}>{note}</p>)}
      </div>

      {plan && (
        <div className="panel-section">
          <h2>Agents <span>{plan.steps.filter((k) => state.completed.has(k)).length} of {plan.steps.length}</span></h2>
          <div className="agents">
            {plan.layers.map((layer, li) => {
              const rows = layer.map((key) => {
                const st = statusOf(key, li);
                const u = usageByKey[key];
                return (
                  <div className={`agent ${st}`} key={key}>
                    <span className={`dot ${st === "queued" ? "" : st}`} aria-label={st} />
                    <span className="name">{label(key)}</span>
                    <span className="meta">
                      {u ? `${duration(u.latency_seconds)} · ${usd(u.cost_usd)}` : st === "done" && state.finishedAt[key] != null ? `at ${duration(state.finishedAt[key])}` : st === "running" ? "running" : st === "failed" ? "failed" : ""}
                    </span>
                  </div>
                );
              });
              return layer.length > 1 ? (
                <div className="parallel" key={li}><p className="parallel-label">{layer.length} in parallel</p>{rows}</div>
              ) : rows;
            })}
            {revisions.map((u) => (
              <div className="agent done" key={u.step_key}><span className="dot done" /><span className="name">{label(u.step_key)}</span><span className="meta">{duration(u.latency_seconds)} · {usd(u.cost_usd)}</span></div>
            ))}
          </div>
          {skipped.length > 0 && <p className="skipped" style={{ marginTop: 10 }}>Not needed: {skipped.map(label).join(", ")}.</p>}
        </div>
      )}

      {(state.status === "done" || state.usage.length > 0) && (
        <div className="panel-section">
          <h2>Run</h2>
          <div className="totals">
            <div><b>{duration(state.wallSeconds)}</b>Wall time</div>
            <div><b>{usd(totalCost)}</b>Cost</div>
            <div><b>{state.usage.length}</b>Model calls</div>
            <div><b>{tokens(totalIn)} / {tokens(totalOut)}</b>Tokens in / out</div>
          </div>
          {state.model && <p className="skipped" style={{ marginTop: 10 }}>{state.model}</p>}
        </div>
      )}

      {sections.length > 1 && (
        <nav className="panel-section toc" aria-label="On this page">
          <h2>On this page</h2>
          {sections.map((s) => <a key={s.id} href={`#${s.id}`}>{s.title}</a>)}
        </nav>
      )}
    </>
  );
}
