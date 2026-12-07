import { ChevronDown, ChevronRight, Loader2, Square } from "lucide-react";
import { useEffect, useState } from "react";
import type { ExecutionPlan, RunDetail, RunEvent } from "../api";
import { MODE_LABELS, duration, label, usd } from "../format";

/**
 * The run as an activity log, in the manner of a coding agent's transcript:
 * one quiet row per thing that happened (the plan, each agent with what it
 * produced, the user's own direction), a rail of dots on the left, time and
 * cost on the right. Live while the run works; folded into one summary line
 * once it is done.
 */

type StepState = "running" | "done" | "failed";
export type Row =
  | { id: string; kind: "step"; key: string; title: string; state: StepState; desc: string; seconds?: number; cost?: number; startedTs?: number; steered: number }
  | { id: string; kind: "plan" | "user" | "note"; title: string; desc: string; detail?: string[] };

const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? "" : "s"}`;

export function buildRows(run: RunDetail): Row[] {
  const events = [...(run.events ?? [])].sort((a, b) => a.seq - b.seq);
  const rows: Row[] = [];
  const stepAt = new Map<string, number>();
  let lastPlan: ExecutionPlan | null = null;

  const step = (key: string, title: string) => {
    const at = stepAt.get(key);
    if (at !== undefined) return rows[at] as Extract<Row, { kind: "step" }>;
    const name = key.endsWith("_revision") ? title : label(key);
    const row: Row = { id: `s-${key}-${rows.length}`, kind: "step", key, title: name, state: "running", desc: "", steered: 0 };
    stepAt.set(key, rows.push(row) - 1);
    return row;
  };

  for (const e of events as RunEvent[]) {
    switch (e.type) {
      case "plan": {
        const same = lastPlan && lastPlan.steps.join() === e.plan.steps.join();
        if (!same) {
          const n = e.plan.steps.length;
          rows.push({
            id: `p-${e.seq}`, kind: "plan", title: lastPlan ? "Changed the plan" : "Planned the work",
            desc: `${MODE_LABELS[e.plan.mode] ?? e.plan.mode} · ${plural(n, "agent")}${e.plan.decision ? "" : e.plan.source === "user" ? " · your choice of depth" : ""}`,
            detail: [e.plan.decision?.rationale ?? "", ...e.plan.notes].filter(Boolean),
          });
        }
        lastPlan = e.plan;
        break;
      }
      case "step_started": {
        stepAt.delete(e.key); // a step started again (after a resume) gets its own row
        const row = step(e.key, e.title);
        row.startedTs = e.ts;
        row.steered = e.steered;
        break;
      }
      case "step_finished": {
        const row = step(e.key, e.title);
        Object.assign(row, { state: "done", desc: e.summary, seconds: e.seconds, cost: e.cost_usd });
        break;
      }
      case "step": { // runs recorded before step_started/step_finished existed
        const row = step(e.key, e.title);
        if (row.state === "running" && row.startedTs === undefined) row.state = "done";
        break;
      }
      case "step_failed":
        step(e.key, e.title).state = "failed";
        break;
      case "steer":
        rows.push({ id: `u-${e.seq}`, kind: "user", title: "You added direction", desc: e.message, detail: ["Applies to the agents that start after this. Finished agents are not redone."] });
        break;
      case "needs_input":
        if (run.status !== "awaiting_input") {
          const n = e.pending.questions.length;
          rows.push({ id: `n-${e.seq}`, kind: "note", title: "Asked before starting", desc: n ? plural(n, "question") : `A go-ahead for the full plan, about ${usd(e.pending.estimate_usd)}` });
        }
        break;
      case "answered": {
        const picked = e.answers.map((a) => a.answer);
        const desc = [...picked, e.note].filter(Boolean).join(" · ");
        rows.push({ id: `a-${e.seq}`, kind: "user", title: e.focused ? "You chose a focused analysis" : "You answered", desc: desc || "Started with stated assumptions" });
        break;
      }
      case "stopping":
        rows.push({ id: `x-${e.seq}`, kind: "note", title: "Stopping", desc: "after the agent that is working now" });
        break;
      case "resumed":
        rows.push({ id: `r-${e.seq}`, kind: "note", title: "Resumed", desc: "from the saved checkpoint; finished agents are kept" });
        stepAt.clear();
        break;
    }
  }

  // A run recorded before the activity events existed: rebuild what we can.
  if (!events.length && run.plan) {
    rows.push({ id: "p-0", kind: "plan", title: "Planned the work", desc: `${MODE_LABELS[run.plan.mode] ?? run.plan.mode} · ${plural(run.plan.steps.length, "agent")}`, detail: [run.plan.decision?.rationale ?? "", ...run.plan.notes].filter(Boolean) });
    for (const key of run.completed) rows.push({ id: `s-${key}`, kind: "step", key, title: label(key), state: "done", desc: "", steered: 0 });
  }
  if (run.status !== "running" && run.status !== "queued") {
    for (const row of rows) if (row.kind === "step" && row.state === "running") row.state = "failed";
  }
  return rows;
}

function useNow(active: boolean): number {
  const [now, setNow] = useState(() => Date.now() / 1000);
  useEffect(() => {
    if (!active) return;
    const timer = setInterval(() => setNow(Date.now() / 1000), 1000);
    return () => clearInterval(timer);
  }, [active]);
  return now;
}

const short = (seconds: number) => (seconds < 60 ? `${Math.max(0, Math.round(seconds))}s` : `${Math.floor(seconds / 60)}m ${Math.round(seconds % 60)}s`);

export function Timeline({ run, onStop }: { run: RunDetail; onStop?: () => void }) {
  const live = run.status === "running" || run.status === "queued";
  const waiting = run.status === "awaiting_input";
  const [open, setOpen] = useState(false);
  const now = useNow(live);
  const rows = buildRows(run);
  if (!rows.length && !live) return null;

  const steps = run.plan?.steps ?? [];
  const seen = new Set(rows.filter((r) => r.kind === "step").map((r) => (r as { key: string }).key));
  const doneCount = new Set(rows.filter((r) => r.kind === "step" && r.state === "done").map((r) => (r as { key: string }).key)).size;
  const upNext = steps.filter((k) => !seen.has(k));
  const firstTs = run.events?.find((e) => e.ts)?.ts;

  if (!live && !waiting) {
    const cost = run.report ? run.report.usage.steps.reduce((s, u) => s + u.cost_usd, 0) : run.cost_usd ?? 0;
    const head = run.report ? `Worked for ${duration(run.wall_seconds)}` : `Ran ${doneCount} of ${steps.length} agents`;
    return (
      <div className="tl-wrap">
        <button className="tl-toggle" aria-expanded={open} onClick={() => setOpen((v) => !v)}>
          {head} · {plural(steps.length || doneCount, "agent")} · {usd(cost)}{run.plan ? ` · ${MODE_LABELS[run.plan.mode] ?? run.plan.mode}` : ""}
          {open ? <ChevronDown size={14} aria-hidden /> : <ChevronRight size={14} aria-hidden />}
        </button>
        {open && <Rows rows={rows} now={now} />}
      </div>
    );
  }

  return (
    <div className="tl-wrap" role="status" aria-live="polite">
      {/* While waiting, the pre-flight card below says it; no second header. */}
      {live && (
        <div className="tl-head">
          <Loader2 className="spin" aria-hidden />
          <span className="tl-head-text">{run.stop_requested ? "Stopping after this agent…" : rows.length ? "Working" : "Reading the request…"}</span>
          {steps.length > 0 && <span className="tl-head-meta num">{doneCount} of {steps.length}{firstTs ? ` · ${short(now - firstTs)}` : ""}</span>}
          {onStop && !run.stop_requested && (
            <button className="btn ghost tl-stop" onClick={onStop} title="Stop after the agent that is working now; finished work is kept"><Square />Stop</button>
          )}
        </div>
      )}
      <Rows rows={rows} now={now} />
      {live && upNext.length > 0 && (
        <p className="tl-next">Up next: {upNext.slice(0, 3).map(label).join(", ")}{upNext.length > 3 ? ` +${upNext.length - 3}` : ""}</p>
      )}
    </div>
  );
}

function Rows({ rows, now }: { rows: Row[]; now: number }) {
  if (!rows.length) return null;
  return <ol className="tl">{rows.map((row) => <TimelineRow key={row.id} row={row} now={now} />)}</ol>;
}

function TimelineRow({ row, now }: { row: Row; now: number }) {
  const [open, setOpen] = useState(false);
  const state = row.kind === "step" ? row.state : row.kind;
  const detail = row.kind === "step" ? [] : row.detail ?? [];
  const expandable = detail.length > 0 || row.desc.length > 90;
  let meta = "";
  if (row.kind === "step") {
    if (row.state === "done" && row.seconds != null) meta = `${short(row.seconds)}${row.cost != null ? ` · ${usd(row.cost)}` : ""}`;
    else if (row.state === "running" && row.startedTs) meta = short(now - row.startedTs);
    else if (row.state === "failed") meta = "failed";
  }
  const desc = row.kind === "step" && row.state === "running" && !row.desc ? (row.steered ? "Working, with your direction…" : "Working…") : row.desc;

  return (
    <li className="tl-row" data-state={state} data-open={open || undefined}>
      <span className="tl-dot" aria-hidden />
      <button className="tl-body" onClick={() => expandable && setOpen((v) => !v)} aria-expanded={expandable ? open : undefined} disabled={!expandable}>
        <span className="tl-title">{row.title}</span>
        {desc && <span className="tl-desc">{desc}</span>}
      </button>
      {meta && <span className="tl-meta num">{meta}</span>}
      {open && detail.length > 0 && <div className="tl-detail">{detail.map((d) => <p key={d}>{d}</p>)}</div>}
    </li>
  );
}
