import { Check, ChevronDown } from "lucide-react";
import { useEffect, useId, useRef, useState } from "react";
import type { ModelInfo } from "../api";

const STORAGE_KEY = "aco.model";

/** The model the visitor last chose, if the browser kept it and the server still offers it. */
export function rememberedModel(models: ModelInfo[]): string | null {
  try {
    const id = localStorage.getItem(STORAGE_KEY);
    return id && models.some((m) => m.id === id) ? id : null;
  } catch {
    return null;
  }
}

export function rememberModel(id: string) {
  try { localStorage.setItem(STORAGE_KEY, id); } catch { /* private window: the choice lasts this session only */ }
}

export function shortName(m: ModelInfo | undefined): string {
  return m ? m.label.replace(/^Claude /, "") : "Model";
}

/**
 * Model picker in the style of a menu button. The three current models come
 * first with what each is for and an estimated cost of a full engagement;
 * older models stay available underneath. `variant="rerun"` turns it into
 * "Run again on…" for a finished run: picking starts a new run.
 */
export function ModelMenu({ models, value, onPick, variant = "pick", disabledId, align = "right" }: {
  models: ModelInfo[];
  value?: string;
  onPick: (id: string) => void;
  variant?: "pick" | "rerun";
  disabledId?: string;
  align?: "left" | "right";
}) {
  const [open, setOpen] = useState(false);
  const root = useRef<HTMLDivElement>(null);
  const menuId = useId();
  const current = models.find((m) => m.id === value);
  const primary = models.filter((m) => m.current);
  const older = models.filter((m) => !m.current);

  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => { if (!root.current?.contains(e.target as Node)) setOpen(false); };
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") setOpen(false); };
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    root.current?.querySelector<HTMLButtonElement>('[role="menuitemradio"]:not(:disabled)')?.focus();
    return () => { document.removeEventListener("mousedown", onDown); document.removeEventListener("keydown", onKey); };
  }, [open]);

  const pick = (id: string) => { setOpen(false); onPick(id); };

  const onMenuKey = (e: React.KeyboardEvent) => {
    if (e.key !== "ArrowDown" && e.key !== "ArrowUp") return;
    e.preventDefault();
    const items = [...(root.current?.querySelectorAll<HTMLButtonElement>('[role="menuitemradio"]:not(:disabled)') ?? [])];
    const at = items.indexOf(document.activeElement as HTMLButtonElement);
    items[(at + (e.key === "ArrowDown" ? 1 : -1) + items.length) % items.length]?.focus();
  };

  const item = (m: ModelInfo) => (
    <button
      key={m.id}
      role="menuitemradio"
      aria-checked={m.id === value}
      disabled={m.id === disabledId}
      className="model-item"
      onClick={() => pick(m.id)}
    >
      <span className="model-item-head">
        <span className="model-item-name">{shortName(m)}</span>
        {m.id === disabledId && <span className="model-item-tag">this run</span>}
        <span className="model-item-cost num">about ${m.est_full_run_usd.toFixed(2)} / full run</span>
        {m.id === value && <Check size={14} aria-hidden />}
      </span>
      {m.summary && <span className="model-item-sub">{m.summary}</span>}
    </button>
  );

  return (
    <div className="model-menu" ref={root}>
      <button
        className={variant === "rerun" ? "btn ghost" : "model-trigger"}
        aria-haspopup="menu"
        aria-expanded={open}
        aria-controls={menuId}
        onClick={() => setOpen((v) => !v)}
        title={variant === "pick" ? "Model for this run" : "Run the same request on another model"}
      >
        {variant === "rerun" ? "Run on another model" : shortName(current)}
        <ChevronDown size={14} aria-hidden />
      </button>
      {open && (
        <div className={`model-pop ${align}`} role="menu" id={menuId} aria-label="Model" onKeyDown={onMenuKey}>
          {variant === "rerun" && <p className="model-pop-note">Starts a new run on the chosen model. This one stays as it is.</p>}
          {primary.map(item)}
          {older.length > 0 && (
            <>
              <div className="model-pop-group">Older models</div>
              {older.map(item)}
            </>
          )}
          <p className="model-pop-note">Costs assume a full engagement measured on Haiku 5.5; larger models usually write more, so treat them as a floor. Quick and focused runs cost a fraction.</p>
        </div>
      )}
    </div>
  );
}
