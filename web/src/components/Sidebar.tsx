import { KeyRound, MoreHorizontal, PenSquare, Trash2 } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import type { DemoRunInfo, RunSummary, ThreadSummary } from "../api";
import { MODE_LABELS, usd } from "../format";

export type View = { kind: "new" } | { kind: "chat"; id: string } | { kind: "run"; id: string } | { kind: "demo"; slug: string };

export function statusLabel(r: Pick<RunSummary, "status" | "stop_requested">, done: string): string {
  if (r.status === "running" || r.status === "queued") return r.stop_requested ? "Stopping…" : "Working";
  if (r.status === "failed") return "Failed";
  if (r.status === "cancelled") return "Stopped";
  if (r.status === "interrupted") return "Interrupted";
  if (r.status === "awaiting_input") return "Needs your input";
  return done;
}

export function Sidebar({ view, threads, demos, onNavigate, onDelete, apiKey, setApiKey, serverHasKey }: {
  view: View;
  threads: ThreadSummary[];
  demos: DemoRunInfo[];
  onNavigate: (view: View) => void;
  onDelete: (id: string) => Promise<void>;
  apiKey: string;
  setApiKey: (key: string) => void;
  serverHasKey: boolean;
}) {
  const [settingsOpen, setSettingsOpen] = useState(false);
  const current = (v: View) =>
    (v.kind === "chat" && view.kind === "chat" && v.id === view.id) || (v.kind === "demo" && view.kind === "demo" && v.slug === view.slug);

  return (
    <nav className="rail" aria-label="Workspace">
      <div className="rail-head"><span className="mark" aria-hidden>M</span>AI Consulting OS</div>
      <button className="rail-new" onClick={() => onNavigate({ kind: "new" })}><PenSquare size={15} />New conversation</button>
      <div className="rail-scroll">
        <div className="rail-group">
          <h2>Conversations</h2>
          {threads.length === 0 && <p className="rail-empty">Conversations you start appear here and stay after you close the tab.</p>}
          {threads.map((t) => (
            <div key={t.id} className="rail-row" data-current={current({ kind: "chat", id: t.id }) || undefined}>
              <button className="rail-item" aria-current={current({ kind: "chat", id: t.id })} onClick={() => onNavigate({ kind: "chat", id: t.id })}>
                <span className="t">{t.title}</span>
                <span className="m">
                  <span className={`dot ${t.status === "queued" ? "" : t.status}`} />
                  {statusLabel(t, `${t.turns} ${t.turns === 1 ? "message" : "messages"}`)}
                  {t.cost_usd > 0 && <> · {usd(t.cost_usd)}</>}
                </span>
              </button>
              <RunMenu run={t} onDelete={onDelete} />
            </div>
          ))}
        </div>
        {demos.length > 0 && (
          <div className="rail-group">
            <h2>Recorded examples</h2>
            {demos.map((d) => (
              <button key={d.slug} className="rail-item" aria-current={current({ kind: "demo", slug: d.slug })} onClick={() => onNavigate({ kind: "demo", slug: d.slug })}>
                <span className="t">{d.name}</span>
                <span className="m">{MODE_LABELS[d.mode] ?? d.mode} · {d.steps} calls · {usd(d.cost_usd)}</span>
              </button>
            ))}
          </div>
        )}
      </div>
      <div className="rail-foot">
        <button onClick={() => setSettingsOpen((v) => !v)} aria-expanded={settingsOpen}>
          <KeyRound size={14} />{apiKey ? "Using your API key" : serverHasKey ? "Using the server's API key" : "Add an API key"}
        </button>
        {settingsOpen && (
          <div className="settings">
            <label htmlFor="api-key" className="small">Your Anthropic API key</label>
            <input id="api-key" type="password" autoComplete="off" placeholder="sk-ant-…" value={apiKey} onChange={(e) => setApiKey(e.target.value.trim())} />
            <p>Kept in this tab's memory only and sent with each run. It is never stored on the server.</p>
          </div>
        )}
      </div>
    </nav>
  );
}

/** Row actions for one run. Delete asks once, inline, and says what it removes. */
function RunMenu({ run, onDelete }: { run: ThreadSummary; onDelete: (id: string) => Promise<void> }) {
  const [open, setOpen] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const root = useRef<HTMLDivElement>(null);
  const running = run.status === "running" || run.status === "queued";

  useEffect(() => {
    if (!open) return;
    const close = () => { setOpen(false); setConfirming(false); setError(null); };
    const onDown = (e: MouseEvent) => { if (!root.current?.contains(e.target as Node)) close(); };
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") close(); };
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    root.current?.querySelector<HTMLButtonElement>(".rail-pop button")?.focus();
    return () => { document.removeEventListener("mousedown", onDown); document.removeEventListener("keydown", onKey); };
  }, [open, confirming]);

  const remove = async () => {
    setBusy(true);
    setError(null);
    try { await onDelete(run.id); } catch (e) { setError((e as Error).message); setBusy(false); }
  };

  return (
    <div className="rail-menu" ref={root}>
      <button className="rail-more" aria-label={`Actions for ${run.title}`} aria-haspopup="menu" aria-expanded={open} onClick={() => { setOpen((v) => !v); setConfirming(false); }}>
        <MoreHorizontal size={15} />
      </button>
      {open && (
        <div className="rail-pop" role="menu">
          {!confirming ? (
            <button role="menuitem" className="rail-pop-item danger" onClick={() => setConfirming(true)}><Trash2 size={14} />Delete…</button>
          ) : (
            <div className="rail-confirm" role="group" aria-label="Confirm delete">
              <p>{running
                ? "The consultant is still working here. Deleting stops it after the current step and removes the conversation."
                : "Delete this conversation? Its messages, reports and saved steps are removed. This cannot be undone."}</p>
              {error && <p className="rail-confirm-error">{error}</p>}
              <div className="rail-confirm-actions">
                <button className="btn" onClick={() => setConfirming(false)} disabled={busy}>Keep</button>
                <button className="btn danger" onClick={remove} disabled={busy}>{busy ? "Deleting…" : "Delete"}</button>
              </div>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
