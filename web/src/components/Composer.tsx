import { ChevronDown, ChevronRight } from "lucide-react";
import { useEffect, useState } from "react";
import { api, type Meta, type Mode, type SampleCase } from "../api";
import { MODE_HINTS } from "../format";
import { rememberModel, rememberedModel } from "./ModelMenu";
import { PromptBox, type Attachment } from "./PromptBox";

export interface Brief { problem: string; budget: string; geography: string; target_customers: string; constraints: string; expected_output: string; economics?: unknown }
interface Dataset extends Attachment { id: string }

const EMPTY: Brief = { problem: "", budget: "", geography: "", target_customers: "", constraints: "", expected_output: "" };

/** The start of a new conversation: a greeting, the message box, optional brief fields and examples. */
export function Composer({ meta, cases, onStart, canRun }: {
  meta: Meta | null;
  cases: SampleCase[];
  canRun: boolean;
  onStart: (body: Record<string, unknown>) => Promise<void>;
}) {
  const [brief, setBrief] = useState<Brief>(EMPTY);
  const [mode, setMode] = useState<Mode>("auto");
  const [model, setModel] = useState<string>("");
  const [showContext, setShowContext] = useState(false);
  const [web, setWeb] = useState(false);
  const [dataset, setDataset] = useState<Dataset | null>(null);
  const [uploading, setUploading] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (meta && !model) setModel(rememberedModel(meta.models) ?? meta.default_model);
  }, [meta, model]);
  const chooseModel = (id: string) => { setModel(id); rememberModel(id); };

  const set = (field: keyof Brief) => (e: React.ChangeEvent<HTMLInputElement | HTMLTextAreaElement>) =>
    setBrief((b) => ({ ...b, [field]: e.target.value }));

  const useCase = (c: SampleCase) => {
    setBrief({ problem: c.problem, budget: c.budget, geography: c.geography, target_customers: c.target_customers, constraints: c.constraints, expected_output: c.expected_output, economics: c.economics ?? undefined });
    setShowContext(true);
  };

  const upload = async (file: File) => {
    setUploading(true); setError(null);
    try {
      const res = await api.upload(file);
      setDataset({ id: res.dataset_id, name: res.profile.file_name, rows: res.profile.row_count });
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setUploading(false);
    }
  };

  const submit = async () => {
    if (brief.problem.trim().length < 3 || submitting) return;
    setSubmitting(true); setError(null);
    try {
      await onStart({ ...brief, mode, model: model || meta?.default_model, dataset_id: dataset?.id, web_research: web });
    } catch (e) {
      setError((e as Error).message);
      setSubmitting(false);
    }
  };

  return (
    <div className="compose-wrap">
      <h1>What should we work on?</h1>
      <p className="lede">Bring a decision or a question, then keep asking follow-ups. Every number shows where it came from.</p>

      <PromptBox
        size="hero" autoFocus value={brief.problem} onChange={(problem) => setBrief((b) => ({ ...b, problem }))} onSubmit={submit}
        placeholder="e.g. Checkout conversion fell from 4.1% to 3.2% last quarter while traffic grew 20%. Why, and what should we fix first?"
        meta={meta} mode={mode} setMode={setMode} model={model} setModel={chooseModel} web={web} setWeb={setWeb}
        sending={submitting} canSend={canRun}
        attachment={dataset} onAttach={upload} onRemoveAttachment={() => setDataset(null)} uploading={uploading}
      />
      {(mode !== "auto" || web) && <p className="mode-hint">{mode !== "auto" && MODE_HINTS[mode]}{web && " Web research adds sourced public facts first."}</p>}
      {!canRun && <div className="notice warn">No API key is configured on the server. Add your own key under Settings in the sidebar.</div>}
      {error && <div className="notice error">{error}</div>}

      {cases.length > 0 && (
        <div className="starters" aria-label="Start from an example">
          {cases.slice(0, 4).map((c) => (
            <button key={c.name} className="starter" onClick={() => useCase(c)} title={c.problem}>{c.name.replace(/\s*\(.*\)$/, "")}</button>
          ))}
        </div>
      )}

      <div className="context-row">
        <button className="context-toggle" onClick={() => setShowContext((v) => !v)} aria-expanded={showContext}>
          {showContext ? <ChevronDown size={15} /> : <ChevronRight size={15} />}Add context: budget, market, customers, constraints
        </button>
      </div>
      {showContext && (
        <div className="context-grid">
          <Field label="Budget" value={brief.budget} onChange={set("budget")} placeholder="e.g. USD 2M, 18-month payback" />
          <Field label="Geography" value={brief.geography} onChange={set("geography")} placeholder="e.g. Bangkok, Thailand" />
          <Field label="Target customers" value={brief.target_customers} onChange={set("target_customers")} placeholder="e.g. SMB retailers" />
          <Field label="Constraints" value={brief.constraints} onChange={set("constraints")} placeholder="e.g. no new headcount" />
          <Field label="Expected output" value={brief.expected_output} onChange={set("expected_output")} placeholder="e.g. go / no-go with a pilot plan" />
        </div>
      )}
    </div>
  );
}

function Field({ label, ...props }: { label: string } & React.InputHTMLAttributes<HTMLInputElement>) {
  const id = `f-${label.toLowerCase().replace(/\s+/g, "-")}`;
  return <div className="field"><label htmlFor={id}>{label}</label><input id={id} {...props} /></div>;
}
