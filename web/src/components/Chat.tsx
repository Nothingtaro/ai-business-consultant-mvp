import { AlertTriangle, Check, Copy, Download, FileText, Play } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { FINAL_EVENTS, api, type Meta, type Mode, type Report, type RunDetail, type ThreadDetail } from "../api";
import { usd } from "../format";
import { Markdown } from "./Markdown";
import { ModelMenu, rememberModel, rememberedModel } from "./ModelMenu";
import { Preflight, type PreflightAnswer } from "./Preflight";
import { PromptBox } from "./PromptBox";
import { Timeline } from "./Timeline";

const active = (run?: RunDetail) => !!run && (run.status === "running" || run.status === "queued");

/**
 * One conversation with the consultant. Each visitor message is a run; a
 * follow-up carries the conversation and the thread's analysis (api/main.py
 * `_as_follow_up`), so the answer builds on what was already worked out.
 * Answers stay document-shaped: answer first, reasons, then the way into the
 * full report.
 */
export function ChatView({ threadId, meta, apiKey, onChange, onNavigateThread }: {
  threadId: string;
  meta: Meta | null;
  apiKey: string;
  onChange: () => void;
  onNavigateThread: (id: string) => void;
}) {
  const [thread, setThread] = useState<ThreadDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const end = useRef<HTMLDivElement>(null);

  const load = useCallback(() => api.thread(threadId).then((t) => { setThread(t); setError(null); }).catch((e) => setError((e as Error).message)), [threadId]);
  useEffect(() => { setThread(null); load(); }, [load]);

  const runs = thread?.runs ?? [];
  const last = runs[runs.length - 1];
  const liveId = active(last) ? last.id : null;

  useEffect(() => {
    if (!liveId) return;
    return api.events(liveId, (event) => {
      load(); // every event is a row in the timeline
      if (FINAL_EVENTS.has(event.type)) onChange();
    });
  }, [liveId, load, onChange]);

  // Keep the newest turn in view as the conversation grows or a run finishes.
  useEffect(() => { end.current?.scrollIntoView({ block: "end", behavior: "smooth" }); }, [runs.length, last?.status, last?.completed.length]);

  const act = async (fn: () => Promise<unknown>) => {
    setError(null);
    try { await fn(); } catch (e) { setError((e as Error).message); }
  };
  const send = (body: { problem: string; mode: Mode; model: string; web: boolean }) => act(async () => {
    await api.startRun({ problem: body.problem, thread_id: threadId, mode: body.mode, model: body.model, web_research: body.web, api_key: apiKey || undefined });
    await load();
    onChange();
  });
  const stop = () => liveId && act(async () => { await api.cancel(liveId); await load(); });
  const waitingId = last?.status === "awaiting_input" ? last.id : null;
  const answer = (id: string, body: PreflightAnswer & { note?: string }) => act(async () => {
    await api.answer(id, { ...body, api_key: apiKey || undefined });
    await load();
    onChange();
  });
  // While a run works, a message is direction for the agents still to run;
  // while it waits at its pre-flight, a message is the answer.
  const steer = (message: string) => liveId && act(async () => { await api.steer(liveId, message); await load(); });
  const resume = (id: string) => act(async () => { await api.resume(id, { api_key: apiKey || undefined }); await load(); onChange(); });
  const rerun = (run: RunDetail, model: string) => act(async () => {
    const { run_id } = await api.rerun(run.id, { model, api_key: apiKey || undefined });
    const started = await api.run(run_id);
    onChange();
    if (started.thread_id !== threadId) onNavigateThread(started.thread_id);
    else await load();
  });

  return (
    <main className="main chat-main">
      <header className="chat-head">
        <span className="chat-title" title={thread?.title}>{thread?.title ?? "Loading…"}</span>
        {thread && <span className="status num">{thread.turns} {thread.turns === 1 ? "message" : "messages"} · {usd(thread.cost_usd)}</span>}
      </header>
      <div className="chat-scroll">
        <div className="chat-col">
          {!thread && !error && <div className="skel" style={{ height: 22, width: "60%", marginTop: 24 }} />}
          {runs.map((run, index) => (
            <Turn key={run.id} run={run} isLast={index === runs.length - 1} models={meta?.models ?? []}
              onStop={stop} onResume={() => resume(run.id)} onRerun={(model) => rerun(run, model)}
              onAnswer={(body) => answer(run.id, body)} />
          ))}
          {last?.report && !active(last) && (
            <Suggestions report={last.report} onPick={(problem, mode) => send({ problem, mode: mode ?? "auto", model: last.model, web: false })} />
          )}
          {error && <div className="notice error"><AlertTriangle />{error}</div>}
          <div ref={end} />
        </div>
      </div>
      <ChatComposer meta={meta} busy={!!liveId} waiting={!!waitingId} stopping={!!last?.stop_requested}
        onSend={(body) => (liveId ? steer(body.problem) : waitingId ? answer(waitingId, { answers: [], focused: false, note: body.problem }) : send(body))}
        onStop={stop} />
    </main>
  );
}

function Turn({ run, isLast, models, onStop, onResume, onRerun, onAnswer }: {
  run: RunDetail; isLast: boolean; models: Meta["models"];
  onStop: () => void; onResume: () => void; onRerun: (model: string) => void; onAnswer: (body: PreflightAnswer) => Promise<void>;
}) {
  const live = active(run);
  // A plain chat reply (not a consulting request) reads like any chat: no
  // work summary, no report or export links.
  const chat = !!run.report?.conversation_reply;
  return (
    <>
      <div className="turn user"><p className="bubble">{run.message}</p></div>
      <section className="turn consultant" aria-label="Consultant's answer" aria-busy={live}>
        {!(chat && !live) && <Timeline run={run} onStop={isLast ? onStop : undefined} />}
        {run.status === "awaiting_input" && run.pending && isLast && (
          <Preflight pending={run.pending} plan={run.plan} model={models.find((m) => m.id === run.model)?.label ?? run.model} onAnswer={onAnswer} />
        )}
        {!live && !run.report && run.error && (
          <div className={`notice ${run.status === "failed" ? "error" : "warn"}`}>
            <AlertTriangle />
            <div className="notice-body">
              <strong>{run.status === "cancelled" ? "Stopped at your request." : run.status === "interrupted" ? "Interrupted: the server restarted while this ran." : run.error.message}</strong>
              {run.status !== "failed" && <div className="small">{run.error.message}</div>}
              {run.resumable && (
                <div className="notice-actions">
                  <button className="btn primary" onClick={onResume}><Play />Resume</button>
                  <span className="small">Finished agents are not run or paid for again.</span>
                </div>
              )}
            </div>
          </div>
        )}
        {run.report && <Answer report={run.report} />}
        {run.report?.conversation_reply && (
          <div className="turn-actions quiet">
            <CopyButton text={run.report.conversation_reply.reply} />
            {models.length > 0 && <ModelMenu variant="rerun" models={models} disabledId={run.model} onPick={onRerun} align="left" />}
          </div>
        )}
        {run.report && !chat && (
          <div className="turn-actions">
            <a className="btn ghost" href={`#/run/${encodeURIComponent(run.id)}`}><FileText />Full report</a>
            {run.report.deck_outline && <a className="btn ghost" href={api.exportUrl(run.id, "deck")} download title="The deck as PDF"><Download />Deck (PDF)</a>}
            <a className="btn ghost" href={api.exportUrl(run.id, "pdf")} download title="Decision memo as PDF"><Download />Memo (PDF)</a>
            {run.report.deck_outline && <a className="btn ghost" href={api.exportUrl(run.id, "pptx")} download title="The deck as an editable PowerPoint file"><Download />PowerPoint</a>}
            {models.length > 0 && <ModelMenu variant="rerun" models={models} disabledId={run.model} onPick={onRerun} align="left" />}
          </div>
        )}
      </section>
    </>
  );
}

/** The answer in the shape the work produced: a direct answer, a recommendation, a data finding, a diagnosis or a storyline. */
function Answer({ report }: { report: Report }) {
  if (report.conversation_reply) return <div className="answer chat-reply"><Markdown text={report.conversation_reply.reply} /></div>;
  const a = report.advisor_answer;
  if (a) {
    return (
      <div className="answer">
        <p className="answer-lead">{a.answer}</p>
        {a.key_points.length > 0 && <ul>{a.key_points.map((p) => <li key={p}>{p}</li>)}</ul>}
        {a.recommended_next_step && <p className="answer-next"><strong>Next step.</strong> {a.recommended_next_step}</p>}
        {a.deeper_analysis_recommended && a.deeper_analysis_reason && <p className="answer-note">{a.deeper_analysis_reason}</p>}
      </div>
    );
  }
  const memo = report.executive_memo;
  if (memo?.recommendation) {
    const options = report.options_evaluation;
    return (
      <div className="answer">
        <p className="answer-lead">{memo.recommendation}</p>
        {memo.rationale.length > 0 && <ul>{memo.rationale.slice(0, 3).map((r) => <li key={r}>{r}</li>)}</ul>}
        {options?.leading_option && (
          <p className="answer-next"><strong>Options.</strong> {options.leading_option} leads on weighted score{options.margin_over_next ? `, ahead of the next by ${options.margin_over_next.toFixed(2)}` : ""}. {options.decisive_tradeoff}</p>
        )}
      </div>
    );
  }
  if (report.data_insight) {
    return (
      <div className="answer">
        <p className="answer-lead">{report.data_insight.headline}</p>
        <ul>{report.data_insight.findings.slice(0, 4).map((f) => <li key={f}>{f}</li>)}</ul>
      </div>
    );
  }
  if (report.root_cause) {
    return (
      <div className="answer">
        <p className="answer-lead">{report.root_cause.symptom}</p>
        <ul>{report.root_cause.most_likely_root_causes.slice(0, 4).map((c) => <li key={c}>{c}</li>)}</ul>
      </div>
    );
  }
  if (report.deck_outline) {
    return (
      <div className="answer">
        <p className="answer-lead">{report.deck_outline.governing_thought}</p>
        <ol>{report.deck_outline.slides.slice(0, 8).map((s) => <li key={s.slide_id}>{s.action_title}</li>)}</ol>
      </div>
    );
  }
  return <p className="muted">The analysis finished. Open the full report to read it.</p>;
}

function CopyButton({ text }: { text: string }) {
  const [copied, setCopied] = useState(false);
  const copy = async () => {
    try { await navigator.clipboard.writeText(text); setCopied(true); setTimeout(() => setCopied(false), 1500); } catch { /* clipboard blocked: nothing to do */ }
  };
  return <button className="btn ghost" onClick={copy} aria-label="Copy reply">{copied ? <Check /> : <Copy />}{copied ? "Copied" : "Copy"}</button>;
}

/** Next questions a client would ask about this kind of answer. */
function Suggestions({ report, onPick }: { report: Report; onPick: (problem: string, mode?: Mode) => void }) {
  const items: { text: string; mode?: Mode }[] = [];
  if (report.advisor_answer) {
    if (report.advisor_answer.deeper_analysis_recommended) items.push({ text: "Run a structured analysis of this decision", mode: "full" });
    items.push({ text: "What should we do first?" }, { text: "What could make this wrong?" });
  } else if (report.executive_memo) {
    items.push({ text: "Why this option over the others?" }, { text: "What would change the recommendation?" }, { text: "What are the biggest risks?" });
    if (!report.deck_outline) items.push({ text: "Turn this into a board deck" });
  } else if (report.data_insight || report.root_cause) {
    items.push({ text: "What should we do about it first?" }, { text: "How confident are we in this?" });
  }
  if (!items.length) return null;
  return (
    <div className="suggestions" aria-label="Suggested follow-ups">
      {items.slice(0, 4).map((item) => <button key={item.text} className="suggestion" onClick={() => onPick(item.text, item.mode)}>{item.text}</button>)}
    </div>
  );
}

function ChatComposer({ meta, busy, waiting, stopping, onSend, onStop }: {
  meta: Meta | null; busy: boolean; waiting: boolean; stopping: boolean;
  onSend: (body: { problem: string; mode: Mode; model: string; web: boolean }) => Promise<unknown> | unknown;
  onStop: () => void;
}) {
  const [text, setText] = useState("");
  const [mode, setMode] = useState<Mode>("auto");
  const [model, setModel] = useState("");
  const [web, setWeb] = useState(false);
  const [sending, setSending] = useState(false);

  useEffect(() => { if (meta && !model) setModel(rememberedModel(meta.models) ?? meta.default_model); }, [meta, model]);

  const submit = async () => {
    const problem = text.trim();
    if (problem.length < 3 || sending || (busy && stopping)) return;
    setSending(true);
    try { await onSend({ problem, mode, model: model || meta?.default_model || "", web }); setText(""); } finally { setSending(false); }
  };

  return (
    <div className="chat-dock">
      <PromptBox
        size="dock" value={text} onChange={setText} onSubmit={submit}
        placeholder={busy ? "Steer the run: add direction for the agents still to run…" : waiting ? "Or answer in your own words…" : "Ask a follow-up: why, what if, what next…"}
        meta={meta} mode={mode} setMode={setMode} model={model} setModel={(id) => { setModel(id); rememberModel(id); }} web={web} setWeb={setWeb}
        busy={busy} canSteer={busy && !stopping} stopping={stopping} onStop={onStop} sending={sending}
      />
      <p className="chat-foot">Answers are first drafts from your brief and stated assumptions. Check figures before relying on them.</p>
    </div>
  );
}
