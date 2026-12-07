import { AlertTriangle, ArrowLeft, Download, Menu, Play, Presentation, RotateCcw, Square, X } from "lucide-react";
import { useCallback, useEffect, useMemo, useState } from "react";
import { FINAL_EVENTS, api, type DemoRunInfo, type Meta, type ModelInfo, type Report as ReportData, type RunDetail, type SampleCase, type ThreadSummary } from "./api";
import { ChatView } from "./components/Chat";
import { Composer } from "./components/Composer";
import { ModelMenu } from "./components/ModelMenu";
import { PlanPanel, type PlanState } from "./components/PlanPanel";
import { Report, sectionsOf } from "./components/Report";
import { Sidebar, type View } from "./components/Sidebar";
import { MODE_LABELS, duration, usd } from "./format";

function viewFromHash(hash: string): View {
  const [, kind, id] = hash.replace(/^#/, "").split("/");
  if (kind === "chat" && id) return { kind: "chat", id: decodeURIComponent(id) };
  if (kind === "run" && id) return { kind: "run", id: decodeURIComponent(id) };
  if (kind === "demo" && id) return { kind: "demo", slug: decodeURIComponent(id) };
  return { kind: "new" };
}

function hashFor(view: View): string {
  if (view.kind === "chat") return `#/chat/${encodeURIComponent(view.id)}`;
  return view.kind === "run" ? `#/run/${encodeURIComponent(view.id)}` : view.kind === "demo" ? `#/demo/${encodeURIComponent(view.slug)}` : "#/";
}

export default function App() {
  const [view, setViewState] = useState<View>(() => viewFromHash(window.location.hash));
  const setView = useCallback((next: View) => {
    if (window.location.hash !== hashFor(next)) window.location.hash = hashFor(next);
    setViewState(next);
  }, []);
  useEffect(() => {
    const onHash = () => setViewState(viewFromHash(window.location.hash));
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);
  const [meta, setMeta] = useState<Meta | null>(null);
  const [cases, setCases] = useState<SampleCase[]>([]);
  const [demos, setDemos] = useState<DemoRunInfo[]>([]);
  const [threads, setThreads] = useState<ThreadSummary[]>([]);
  const [apiKey, setApiKey] = useState("");
  const [loadError, setLoadError] = useState<string | null>(null);

  useEffect(() => {
    Promise.all([api.meta(), api.sampleCases(), api.demoRuns(), api.threads()])
      .then(([m, c, d, t]) => { setMeta(m); setCases(c); setDemos(d); setThreads(t); })
      .catch(() => setLoadError("The API is not reachable. Start it with: uvicorn api.main:app --port 8000"));
  }, []);

  const refreshThreads = useCallback(() => api.threads().then(setThreads).catch(() => undefined), []);

  // Every request is a turn in a conversation: a new one opens a thread
  // (its id is the first run's), a message with `thread_id` continues one.
  const start = async (body: Record<string, unknown>) => {
    const { run_id } = await api.startRun({ ...body, api_key: apiKey || undefined });
    const started = await api.run(run_id);
    await refreshThreads();
    setView({ kind: "chat", id: started.thread_id });
  };

  const rerun = async (id: string, model: string) => {
    const { run_id } = await api.rerun(id, { model, api_key: apiKey || undefined });
    const started = await api.run(run_id);
    await refreshThreads();
    setView({ kind: "chat", id: started.thread_id });
  };

  const remove = useCallback(async (id: string) => {
    await api.removeThread(id);
    await refreshThreads();
    if (view.kind === "chat" && view.id === id) setView({ kind: "new" });
  }, [refreshThreads, setView, view]);

  const [menuOpen, setMenuOpen] = useState(false);
  const navigate = useCallback((next: View) => { setMenuOpen(false); setView(next); }, [setView]);
  const showPanel = view.kind === "run" || view.kind === "demo";
  return (
    <div className={`shell ${showPanel ? "with-panel" : ""} ${menuOpen ? "menu-open" : ""}`}>
      <div className="mobile-bar">
        <span className="rail-head" style={{ padding: 0 }}><span className="mark" aria-hidden>M</span>AI Consulting OS</span>
        <button className="btn ghost" onClick={() => setMenuOpen((v) => !v)} aria-expanded={menuOpen} aria-label="Menu">{menuOpen ? <X /> : <Menu />}</button>
      </div>
      {/* Recorded examples are a fallback for a keyless demo deployment only;
          with a key, the rail holds the visitor's own work and nothing else. */}
      <Sidebar view={view} threads={threads} demos={meta && !meta.server_has_key && !apiKey ? demos : []} onNavigate={navigate} onDelete={remove} apiKey={apiKey} setApiKey={setApiKey} serverHasKey={!!meta?.server_has_key} />
      {view.kind === "new" && (
        <main className="main">
          {loadError && <div className="compose-wrap" style={{ paddingBottom: 0 }}><div className="notice error"><AlertTriangle />{loadError}</div></div>}
          <Composer meta={meta} cases={cases} onStart={start} canRun={!!apiKey || !!meta?.server_has_key} />
        </main>
      )}
      {view.kind === "chat" && <ChatView key={view.id} threadId={view.id} meta={meta} apiKey={apiKey} onChange={refreshThreads} onNavigateThread={(id) => setView({ kind: "chat", id })} />}
      {view.kind === "run" && <RunView key={view.id} runId={view.id} apiKey={apiKey} onChange={refreshThreads} onFollowUp={start} models={meta?.models ?? []} onRerun={rerun} />}
      {view.kind === "demo" && <DemoView key={view.slug} slug={view.slug} />}
    </div>
  );
}

const STOP_COPY: Record<string, string> = {
  cancelled: "Stopped at your request.",
  interrupted: "Interrupted: the server restarted while this ran.",
};

function RunView({ runId, apiKey, onChange, onFollowUp, models, onRerun }: { runId: string; apiKey: string; onChange: () => void; onFollowUp: (body: Record<string, unknown>) => Promise<void>; models: ModelInfo[]; onRerun: (id: string, model: string) => Promise<void> }) {
  const [detail, setDetail] = useState<RunDetail | null>(null);
  const [plan, setPlan] = useState<PlanState>({ plan: null, completed: new Set(), finishedAt: {}, status: "running", usage: [], wallSeconds: null, model: null });
  const [actionError, setActionError] = useState<string | null>(null);
  const [stopping, setStopping] = useState(false);
  const [resuming, setResuming] = useState(false);
  // Bumped after a resume, so the run is reloaded and its event stream reopened.
  const [generation, setGeneration] = useState(0);

  useEffect(() => {
    let stop: (() => void) | undefined;
    let alive = true;
    const settle = () => api.run(runId).then((final) => {
      if (!alive) return;
      setDetail(final);
      setStopping(false);
      setPlan((p) => ({ ...p, status: final.status, completed: new Set(final.completed), usage: final.report?.usage.steps ?? p.usage, wallSeconds: final.wall_seconds }));
      onChange();
    });
    api.run(runId).then((d) => {
      if (!alive) return;
      setDetail(d);
      setStopping(d.stop_requested);
      setPlan({
        plan: d.plan, completed: new Set(d.completed), finishedAt: {}, status: d.status,
        usage: d.report?.usage.steps ?? [], wallSeconds: d.wall_seconds, model: d.model,
      });
      if (d.status !== "running" && d.status !== "queued") return;
      stop = api.events(runId, (event) => {
        if (event.type === "plan") setPlan((p) => ({ ...p, plan: event.plan }));
        if (event.type === "step") setPlan((p) => ({ ...p, completed: new Set([...p.completed, event.key]), finishedAt: { ...p.finishedAt, [event.key]: event.at } }));
        if (event.type === "stopping") setStopping(true);
        if (FINAL_EVENTS.has(event.type)) settle();
      });
    }).catch((e) => alive && setActionError((e as Error).message));
    return () => { alive = false; stop?.(); };
  }, [runId, onChange, generation]);

  const report = detail?.report ?? null;
  const sections = useMemo(() => (report ? sectionsOf(report) : []), [report]);
  const status = plan.status;
  const running = status === "running" || status === "queued";

  const act = async (fn: () => Promise<unknown>) => {
    setActionError(null);
    try { await fn(); } catch (e) { setActionError((e as Error).message); }
  };
  const followUp = () => act(() => onFollowUp({ problem: "Turn this into a board deck for the leadership team.", thread_id: detail?.thread_id, mode: "auto", model: detail?.model }));
  const runAgainOn = (model: string) => act(() => onRerun(runId, model));
  const stopRun = () => act(async () => { setStopping(true); await api.cancel(runId); onChange(); });
  const resume = () => act(async () => {
    setResuming(true);
    try {
      await api.resume(runId, { api_key: apiKey || undefined });
      onChange();
      setGeneration((g) => g + 1);
    } finally { setResuming(false); }
  });

  const total = plan.plan?.steps.length;
  const progress = total ? `${plan.completed.size} of ${total} agents` : "Routing the request";
  return (
    <>
      <main className="main">
        <RunHeader
          title={detail?.request?.problem ?? "Loading…"}
          status={status}
          meta={report ? `${MODE_LABELS[report.execution_plan?.mode ?? "full"]} · ${duration(detail?.wall_seconds)} · ${usd(report.usage.steps.reduce((s, u) => s + u.cost_usd, 0))}` : progress}
          exportId={report ? runId : null} hasDeck={Boolean(report?.deck_outline)} hasReport={Boolean(report && !report.conversation_reply)}
          extra={<>
            {detail && <a className="btn ghost" href={`#/chat/${encodeURIComponent(detail.thread_id)}`}><ArrowLeft />Conversation</a>}
            {running && (
              <button className="btn" onClick={stopRun} disabled={stopping} title="Stop after the agent that is working now; finished agents are kept">
                <Square />{stopping ? "Stopping after this step…" : "Stop"}
              </button>
            )}
            {!running && detail && models.length > 0 && <ModelMenu variant="rerun" models={models} disabledId={detail.model} onPick={runAgainOn} />}
            {report && !report.deck_outline && <button className="btn ghost" onClick={followUp}><Presentation />Make a deck</button>}
          </>}
        />
        {actionError && <div className="doc" style={{ paddingBottom: 0 }}><div className="notice error"><AlertTriangle />{actionError}</div></div>}
        {detail && !running && !report && detail.error && (
          <div className="doc">
            <p className="request">{detail.request.problem}</p>
            <div className={`notice ${status === "failed" ? "error" : "warn"}`}>
              <AlertTriangle />
              <div className="notice-body">
                <strong>{STOP_COPY[status] ?? detail.error.message}</strong>
                {STOP_COPY[status] && <div className="small">{detail.error.message}</div>}
                {status === "failed" && detail.error.detail && <div className="small">{detail.error.detail}</div>}
                {detail.resumable ? (
                  <div className="notice-actions">
                    <button className="btn primary" onClick={resume} disabled={resuming}><Play />{resuming ? "Resuming…" : `Resume from step ${plan.completed.size + 1}`}</button>
                    <span className="small">Finished agents are not run or paid for again.</span>
                  </div>
                ) : status === "failed" && detail.error.retryable && (
                  <div className="small"><RotateCcw size={12} style={{ verticalAlign: -2 }} /> Running the same request again usually works.</div>
                )}
              </div>
            </div>
          </div>
        )}
        {report && <Report report={report} />}
        {!report && running && <PendingDoc problem={detail?.request?.problem} />}
        <div className="panel-inline"><PlanPanel state={plan} sections={sections} /></div>
      </main>
      <aside className="panel" aria-label="Run plan"><PlanPanel state={plan} sections={sections} /></aside>
    </>
  );
}

function DemoView({ slug }: { slug: string }) {
  const [report, setReport] = useState<ReportData | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => { api.demoRun(slug).then((d) => setReport(d.report)).catch((e) => setError(e.message)); }, [slug]);
  const sections = useMemo(() => (report ? sectionsOf(report) : []), [report]);
  const usage = report?.usage.steps ?? [];
  const plan: PlanState = {
    plan: report?.execution_plan ?? (report ? { mode: "full", steps: usage.map((u) => u.step_key).filter((k) => !k.endsWith("_revision")), layers: usage.filter((u) => !u.step_key.endsWith("_revision")).map((u) => [u.step_key]), source: "fallback", decision: null, notes: ["Recorded with the v1 fixed chain: every agent runs in sequence."] } : null),
    completed: new Set(usage.map((u) => u.step_key)), finishedAt: {}, status: report ? "done" : "running", usage,
    wallSeconds: usage.reduce((s, u) => s + u.latency_seconds, 0), model: usage[0]?.model ?? null,
  };
  return (
    <>
      <main className="main">
        <RunHeader title={report?.business_input.problem ?? "Loading…"} status={report ? "done" : "running"} meta="Recorded example · replayed, no cost" exportId={report ? `demo:${slug}` : null} hasDeck={Boolean(report?.deck_outline)} hasReport={Boolean(report && !report.conversation_reply)} />
        {error && <div className="doc"><div className="notice error"><AlertTriangle />{error}</div></div>}
        {report ? <Report report={report} /> : !error && <PendingDoc />}
        <div className="panel-inline"><PlanPanel state={plan} sections={sections} /></div>
      </main>
      <aside className="panel" aria-label="Run plan"><PlanPanel state={plan} sections={sections} /></aside>
    </>
  );
}

function RunHeader({ title, status, meta, exportId, hasDeck, hasReport, extra }: { title: string; status: string; meta: string; exportId: string | null; hasDeck?: boolean; hasReport?: boolean; extra?: React.ReactNode }) {
  return (
    <header className="run-head">
      <div className="run-head-inner">
        <div className="crumbs">
          <span className={`dot ${status === "queued" ? "" : status}`} aria-hidden />
          <span title={title}>{title}</span>
        </div>
        <span className="status num">{meta}</span>
        {extra}
        {exportId && (
          <>
            {hasDeck && <a className="btn" href={api.exportUrl(exportId, "deck")} download title="The deck as PDF: one claim and one exhibit per page, appendix at the back"><Download />Deck (PDF)</a>}
            {hasReport && <a className="btn" href={api.exportUrl(exportId, "pdf")} download title="Decision memo: summary, six-page argument, appendix"><Download />Memo (PDF)</a>}
            {hasDeck && <a className="btn ghost" href={api.exportUrl(exportId, "pptx")} download title="The deck as an editable PowerPoint file"><Download />PowerPoint</a>}
            <a className="btn ghost" href={api.exportUrl(exportId, "md")} download title="Every section of the analysis as Markdown, the analyst's working papers included"><Download />Working papers</a>
          </>
        )}
      </div>
    </header>
  );
}

function PendingDoc({ problem }: { problem?: string }) {
  return (
    <div className="doc" aria-busy="true">
      {problem && <p className="request">{problem}</p>}
      <div className="skel" style={{ height: 22, width: "80%" }} />
      <div className="skel" style={{ height: 22, width: "55%", marginBottom: 22 }} />
      <div className="skel" style={{ width: "96%" }} /><div className="skel" style={{ width: "92%" }} /><div className="skel" style={{ width: "70%" }} />
      <p className="muted small" style={{ marginTop: 18 }}>The report appears here when the last agent finishes. Agent progress is listed alongside.</p>
    </div>
  );
}
