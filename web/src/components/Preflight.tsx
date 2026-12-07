import { ArrowRight, Loader2 } from "lucide-react";
import { useState } from "react";
import type { ExecutionPlan, Pending } from "../api";
import { MODE_LABELS, label, usd } from "../format";

export interface PreflightAnswer { answers: { question: string; answer: string }[]; focused: boolean }

/**
 * Asked before an expensive run starts: the router's questions as one-click
 * choices (plus "Other"), and for a full engagement the plan and its estimate.
 * Nothing has run yet but routing; skipping a question leaves it to the
 * agents' stated assumptions.
 */
export function Preflight({ pending, plan, model, onAnswer }: {
  pending: Pending;
  plan: ExecutionPlan | null;
  model: string;
  onAnswer: (answer: PreflightAnswer) => Promise<void>;
}) {
  const [picked, setPicked] = useState<Record<number, string>>({});
  const [other, setOther] = useState<Record<number, string>>({});
  const [busy, setBusy] = useState<"start" | "focus" | null>(null);
  const questions = pending.questions;

  const answerOf = (i: number) => (picked[i] === OTHER ? (other[i] ?? "").trim() : picked[i] ?? "");
  const answered = questions.filter((_, i) => answerOf(i)).length;
  const submit = async (focused: boolean) => {
    setBusy(focused ? "focus" : "start");
    try {
      await onAnswer({ focused, answers: questions.map((q, i) => ({ question: q.question, answer: answerOf(i) })).filter((a) => a.answer) });
    } finally { setBusy(null); }
  };

  const steps = plan?.steps ?? [];
  const start = !questions.length ? "Start the analysis" : answered === questions.length ? "Start with these answers" : answered ? "Start; assume the rest" : "Skip and start with assumptions";

  return (
    <section className="pf" aria-label="Before the analysis starts">
      <header className="pf-head">
        <h3>{questions.length ? "A few details first" : "Ready to run the full analysis"}</h3>
        <p className="pf-plan num">
          {plan ? MODE_LABELS[plan.mode] ?? plan.mode : "Analysis"} · {steps.length} agents · about {usd(pending.estimate_usd)} on {model}
        </p>
      </header>

      {questions.map((q, i) => (
        <fieldset className="pf-q" key={q.question}>
          <legend>{q.question}</legend>
          {q.why && <p className="pf-why">{q.why}</p>}
          <div className="pf-opts" role="radiogroup" aria-label={q.question}>
            {[...q.options, OTHER].map((option) => (
              <button key={option} type="button" role="radio" aria-checked={picked[i] === option} className="pf-opt"
                onClick={() => setPicked((p) => ({ ...p, [i]: p[i] === option ? "" : option }))}>
                {option}
              </button>
            ))}
          </div>
          {picked[i] === OTHER && (
            <input className="pf-other" autoFocus placeholder="Type your answer" maxLength={300}
              value={other[i] ?? ""} onChange={(e) => setOther((o) => ({ ...o, [i]: e.target.value }))}
              onKeyDown={(e) => { if (e.key === "Enter") submit(false); }} />
          )}
        </fieldset>
      ))}

      {!questions.length && steps.length > 0 && (
        <p className="pf-steps">{steps.map(label).join(" → ")}</p>
      )}

      <div className="pf-actions">
        <button className="btn primary" onClick={() => submit(false)} disabled={busy !== null}>
          {busy === "start" ? <Loader2 className="spin" /> : <ArrowRight />}{start}
        </button>
        {pending.can_focus && (
          <button className="btn ghost" onClick={() => submit(true)} disabled={busy !== null} title="Framing, issue tree, hypotheses, options and a memo; no business case, capacity model or deck">
            {busy === "focus" && <Loader2 className="spin" />}Run a focused analysis instead
          </button>
        )}
      </div>
      <p className="pf-foot">Only the routing call has been paid for. You can also type an answer below.</p>
    </section>
  );
}

const OTHER = "Other…";
