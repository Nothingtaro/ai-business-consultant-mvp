import { ArrowUp, Check, ChevronDown, FileSpreadsheet, Globe, Loader2, Plus, Square, X } from "lucide-react";
import { useEffect, useId, useRef, useState } from "react";
import type { Meta, Mode } from "../api";
import { MODE_HINTS, MODE_LABELS } from "../format";
import { ModelMenu } from "./ModelMenu";

const MODES: Mode[] = ["auto", "quick", "focused", "full"];

export interface Attachment { name: string; rows: number }

/**
 * The message box, in the convention of the leading AI chat apps: one rounded
 * field that grows with the text, quiet tools along the bottom (attach, depth,
 * web), the model as plain text, and one round send button that becomes Stop
 * while the consultant works. Used for a new conversation (`size="hero"`) and
 * docked under a thread (`size="dock"`).
 */
export function PromptBox({
  value, onChange, onSubmit, placeholder, size, meta, mode, setMode, model, setModel, web, setWeb,
  busy = false, canSteer = false, stopping = false, onStop, sending = false, canSend = true, attachment, onAttach, onRemoveAttachment, uploading = false, autoFocus = false,
}: {
  value: string;
  onChange: (value: string) => void;
  onSubmit: () => void;
  placeholder: string;
  size: "hero" | "dock";
  meta: Meta | null;
  mode: Mode; setMode: (mode: Mode) => void;
  model: string; setModel: (id: string) => void;
  web: boolean; setWeb: (on: boolean) => void;
  busy?: boolean; stopping?: boolean; onStop?: () => void;
  /** While busy, a typed message is sent as steering instead of waiting; Stop shows when the box is empty. */
  canSteer?: boolean;
  sending?: boolean; canSend?: boolean;
  attachment?: Attachment | null; onAttach?: (file: File) => void; onRemoveAttachment?: () => void; uploading?: boolean;
  autoFocus?: boolean;
}) {
  const box = useRef<HTMLTextAreaElement>(null);
  const file = useRef<HTMLInputElement>(null);
  const ready = canSend && !sending && value.trim().length >= 3;

  useEffect(() => {
    const el = box.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, size === "hero" ? 280 : 200)}px`;
  }, [value, size]);
  useEffect(() => { if (autoFocus) box.current?.focus(); }, [autoFocus]);

  return (
    <div className={`prompt ${size}`} onClick={(e) => { if (e.target === e.currentTarget) box.current?.focus(); }}>
      {attachment && (
        <div className="prompt-files">
          <span className="file-chip"><FileSpreadsheet size={15} aria-hidden /><span>{attachment.name}</span><span className="muted">{attachment.rows.toLocaleString()} rows</span>
            {onRemoveAttachment && <button aria-label={`Remove ${attachment.name}`} onClick={onRemoveAttachment}><X size={13} /></button>}
          </span>
        </div>
      )}
      <label htmlFor={`prompt-${size}`} className="sr-only">Message</label>
      <textarea
        id={`prompt-${size}`} ref={box} rows={1} value={value} placeholder={placeholder}
        onChange={(e) => onChange(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
            e.preventDefault();
            if (ready && (!busy || canSteer)) onSubmit();
          }
        }}
      />
      <div className="prompt-bar">
        {onAttach && (
          <>
            <input ref={file} type="file" accept=".csv,.xlsx,.xls" hidden onChange={(e) => { const f = e.target.files?.[0]; if (f) onAttach(f); e.target.value = ""; }} />
            <button className="icon-btn" aria-label="Attach a CSV or Excel file" title="Attach a CSV or Excel file" onClick={() => file.current?.click()} disabled={uploading}>
              {uploading ? <Loader2 className="spin" /> : <Plus />}
            </button>
          </>
        )}
        <DepthMenu mode={mode} setMode={setMode} />
        <button className="pill toggle" aria-pressed={web} onClick={() => setWeb(!web)} title="Search the public web for market facts, prices and benchmarks first. Up to 5 searches, about $0.05 extra.">
          <Globe aria-hidden /><span>Web</span>
        </button>
        <span className="spacer" />
        {meta && <ModelMenu models={meta.models} value={model || meta.default_model} onPick={setModel} />}
        {busy && !(canSteer && value.trim()) ? (
          <button className="send stop" onClick={onStop} disabled={stopping || !onStop} aria-label={stopping ? "Stopping after this step" : "Stop the consultant"} title={stopping ? "Stopping after this step…" : "Stop after the agent that is working now"}>
            {stopping ? <Loader2 className="spin" /> : <Square />}
          </button>
        ) : (
          <button className="send" onClick={onSubmit} disabled={!ready} aria-label={busy ? "Send direction to the running analysis" : "Send"}>
            {sending ? <Loader2 className="spin" /> : <ArrowUp />}
          </button>
        )}
      </div>
    </div>
  );
}

/** Depth of analysis as one pill with a menu, instead of a row of four buttons. */
function DepthMenu({ mode, setMode }: { mode: Mode; setMode: (mode: Mode) => void }) {
  const [open, setOpen] = useState(false);
  const root = useRef<HTMLDivElement>(null);
  const menuId = useId();

  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => { if (!root.current?.contains(e.target as Node)) setOpen(false); };
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") setOpen(false); };
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    root.current?.querySelector<HTMLButtonElement>('[aria-checked="true"]')?.focus();
    return () => { document.removeEventListener("mousedown", onDown); document.removeEventListener("keydown", onKey); };
  }, [open]);

  const onMenuKey = (e: React.KeyboardEvent) => {
    if (e.key !== "ArrowDown" && e.key !== "ArrowUp") return;
    e.preventDefault();
    const items = [...(root.current?.querySelectorAll<HTMLButtonElement>('[role="menuitemradio"]') ?? [])];
    const at = items.indexOf(document.activeElement as HTMLButtonElement);
    items[(at + (e.key === "ArrowDown" ? 1 : -1) + items.length) % items.length]?.focus();
  };

  return (
    <div className="model-menu" ref={root}>
      <button className="pill" aria-haspopup="menu" aria-expanded={open} aria-controls={menuId} onClick={() => setOpen((v) => !v)} title="How much analysis to run">
        <span>{MODE_LABELS[mode]}</span><ChevronDown size={14} aria-hidden />
      </button>
      {open && (
        <div className="model-pop left" role="menu" id={menuId} aria-label="Depth of analysis" onKeyDown={onMenuKey}>
          {MODES.map((m) => (
            <button key={m} role="menuitemradio" aria-checked={m === mode} className="model-item" onClick={() => { setMode(m); setOpen(false); }}>
              <span className="model-item-head"><span className="model-item-name">{MODE_LABELS[m]}</span>{m === mode && <Check size={14} aria-hidden />}</span>
              <span className="model-item-sub">{MODE_HINTS[m]}</span>
            </button>
          ))}
        </div>
      )}
    </div>
  );
}
