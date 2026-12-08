import { AlertTriangle, ChevronRight } from "lucide-react";
import type { ReactNode } from "react";
import type { PriorityAction, Report as ReportData } from "../api";
import { humanize, provenanceOf, stripIllustrative } from "../format";

export interface Section { id: string; title: string }

/** Sections present in this report, in reading order: answer first, appendix last. */
export function sectionsOf(report: ReportData): Section[] {
  const s: Section[] = [{ id: "answer", title: "Answer" }];
  if (report.data_insight) s.push({ id: "data", title: "Data analysis" });
  if (report.options_evaluation?.options.length) s.push({ id: "options", title: "Options" });
  if (priorityActions(report).length) s.push({ id: "actions", title: "Priority actions" });
  if (report.root_cause) s.push({ id: "root-cause", title: "Root cause" });
  if (report.insight_synthesis) s.push({ id: "insights", title: "Insights" });
  if (report.financial_model) s.push({ id: "economics", title: "Economics" });
  if (report.web_research) s.push({ id: "web", title: "Web sources" });
  if (report.critic) s.push({ id: "review", title: "Red-team review" });
  if (report.problem_framing || report.issue_tree || report.hypotheses || report.deck_outline) s.push({ id: "appendix", title: "Working" });
  return s;
}

function priorityActions(report: ReportData): PriorityAction[] {
  return report.action_plan?.priority_actions ?? report.executive_memo?.priority_actions ?? [];
}

const FIGURE_LABELS: Record<string, string> = {
  break_even_customers: "Customers to break even",
  peak_funding_need: "Peak funding need",
  cumulative_cash_at_horizon: "Cumulative cash at horizon",
  required_penetration_pct: "Required penetration",
  contribution_per_customer_year: "Contribution per customer per year",
  price_used_per_month: "Price used per month",
  total_cost_over_horizon: "Total cost over horizon",
};
const FIGURE_ORDER = ["break_even_customers", "peak_funding_need", "cumulative_cash_at_horizon", "required_penetration_pct"];

const FIGURE_SOURCES: Record<string, string> = {
  "executive_memo.financial_implications": "memo, financial implications",
  "executive_memo.rationale": "memo, rationale",
  "executive_memo.expected_impact": "memo, expected impact",
  "deck_outline.action_titles": "deck slide titles",
  "insight_synthesis.key_insights": "key insights",
};

/** Numbers the writing agents quoted that match nothing the engines computed.
 * A check-before-sharing prompt, not an error: some are legitimate (a figure
 * from the brief), some are invented. */
function UnsupportedFigures({ figures }: { figures?: Record<string, number[]> }) {
  const entries = Object.entries(figures ?? {}).filter(([, values]) => values.length > 0);
  if (entries.length === 0) return null;
  return (
    <div className="notice warn">
      <AlertTriangle />
      <span>
        Check before sharing: these figures do not match any number the models computed.{" "}
        {entries.map(([where, values], i) => (
          <span key={where}>{i > 0 && "; "}{values.map((v) => v.toLocaleString()).join(", ")} ({FIGURE_SOURCES[where] ?? where})</span>
        ))}
      </span>
    </div>
  );
}

export function Report({ report }: { report: ReportData }) {
  const memo = report.executive_memo;
  const advisor = report.advisor_answer;
  const heading = report.problem_framing?.decision_question || report.business_input.problem;
  const actions = priorityActions(report);

  return (
    <article className="doc">
      <p className="request">{report.business_input.problem}</p>

      <section id="answer" className="section" style={{ marginTop: 0 }}>
        <h1>{heading}</h1>
        {advisor && (
          <>
            <p className="lead">{advisor.answer}</p>
            <List items={advisor.key_points} />
            {advisor.assumptions.length > 0 && <><h3>Assumptions</h3><List items={advisor.assumptions} /></>}
            {advisor.caveats.length > 0 && <><h3>When this would be wrong</h3><List items={advisor.caveats} /></>}
            {advisor.recommended_next_step && <p className="prose" style={{ marginTop: 14 }}><strong>Next step.</strong> {advisor.recommended_next_step}</p>}
            {advisor.deeper_analysis_recommended && (
              <div className="notice info"><AlertTriangle />A structured analysis is worth running: {advisor.deeper_analysis_reason}</div>
            )}
          </>
        )}
        {memo && (
          <>
            <Lead text={memo.recommendation} />
            {memo.rationale.length > 0 && <List items={memo.rationale} />}
          </>
        )}
        <UnsupportedFigures figures={report.unsupported_figures} />
        {!memo && !advisor && report.data_insight && <p className="lead">{report.data_insight.headline}</p>}
        {!memo && !advisor && !report.data_insight && report.insight_synthesis && <List items={report.insight_synthesis.key_insights} />}
        <KeyFigures report={report} />
      </section>

      {report.data_insight && (
        <Block id="data" title="Data analysis" sub="Figures computed from the uploaded file; interpretation by the analyst agent.">
          {(memo || advisor) && <p className="prose"><strong>{report.data_insight.headline}</strong></p>}
          <List items={report.data_insight.findings} />
          <h3>What it means</h3><List items={report.data_insight.business_implications} />
          <h3>Limits of this data</h3><List items={report.data_insight.data_limitations} />
          {report.data_insight.recommended_next_analyses.length > 0 && <><h3>Next analyses</h3><List items={report.data_insight.recommended_next_analyses} /></>}
        </Block>
      )}

      {report.options_evaluation && report.options_evaluation.options.length > 0 && (
        <Block id="options" title="Options" sub="Weighted scores are computed from the criterion scores on a shared 1–5 scale.">
          <OptionsTable evaluation={report.options_evaluation} />
          {report.options_evaluation.decisive_tradeoff && (
            <p className="prose" style={{ marginTop: 14 }}><strong>The decision turns on:</strong> {report.options_evaluation.decisive_tradeoff}</p>
          )}
          <Warnings items={report.options_evaluation.warnings} />
        </Block>
      )}

      {actions.length > 0 && (
        <Block id="actions" title="Priority actions" sub="Ordered by priority. P1 actions unblock the decision or carry the most value.">
          <div className="table-wrap">
            <table className="t">
              <thead><tr><th></th><th>Action</th><th>Owner</th><th>When</th><th>Success metric</th><th>Impact</th></tr></thead>
              <tbody>
                {actions.map((a, i) => (
                  <tr key={i}>
                    <td><span className={`tag ${a.priority === "P1" ? "p1" : ""}`}>{a.priority}</span></td>
                    <td>{a.action}{a.addresses && <div className="muted small" style={{ marginTop: 3 }}>Addresses: {a.addresses}</div>}</td>
                    <td>{a.owner || "—"}</td>
                    <td style={{ whiteSpace: "nowrap" }}>{a.timing || "—"}</td>
                    <td>{a.success_metric || "—"}</td>
                    <td><span className={`tag ${a.impact}`}>{a.impact}</span></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Block>
      )}

      {report.root_cause && (
        <Block id="root-cause" title="Root cause" sub={report.root_cause.symptom}>
          <h3>Most likely causes</h3><List items={report.root_cause.most_likely_root_causes} />
          <h3 style={{ marginTop: 22 }}>Driver tree</h3>
          <div className="table-wrap">
            <table className="t">
              <thead><tr><th>Driver</th><th>Likelihood</th><th>Evidence so far</th><th>Test that settles it</th></tr></thead>
              <tbody>
                {report.root_cause.driver_tree.map((d, i) => (
                  <tr key={i}>
                    <td><strong style={{ fontWeight: 500 }}>{d.driver}</strong>{d.sub_drivers.length > 0 && <div className="muted small">{d.sub_drivers.join(" · ")}</div>}</td>
                    <td><span className={`tag ${d.likelihood}`}>{d.likelihood}</span></td>
                    <td>{d.evidence_for || d.evidence_needed || "—"}</td>
                    <td>{d.test || "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {report.root_cause.ruled_out_or_unlikely.length > 0 && <><h3>Unlikely or ruled out</h3><List items={report.root_cause.ruled_out_or_unlikely} /></>}
        </Block>
      )}

      {report.insight_synthesis && (
        <Block id="insights" title="Insights" sub={`Confidence: ${report.insight_synthesis.confidence_level}`}>
          <List items={report.insight_synthesis.key_insights} />
          {report.insight_synthesis.limitations.length > 0 && <><h3>Limitations</h3><List items={report.insight_synthesis.limitations} /></>}
        </Block>
      )}

      {report.financial_model && <Economics report={report} />}

      {report.web_research && <WebResearch research={report.web_research} />}

      {report.critic && (
        <Block id="review" title="Red-team review" sub={`Scored ${report.critic.overall_score} of 5 by the critic agent. ${report.critic.final_verdict}`}>
          {report.critic.most_important_fix && <p className="prose"><strong>Most important fix:</strong> {report.critic.most_important_fix}</p>}
          <h3>Critical gaps</h3><List items={report.critic.critical_gaps} />
          <h3>Challenges a sceptical executive would raise</h3><List items={report.critic.red_team_challenges} />
        </Block>
      )}

      {(report.problem_framing || report.issue_tree || report.hypotheses || report.deck_outline || memo?.risks_and_mitigations?.length) && (
        <Block id="appendix" title="Working" sub="The structure behind the answer.">
          {report.problem_framing && (
            <Fold title="Problem framing">
              <dl className="prose">
                <p><strong>Situation.</strong> {report.problem_framing.scq.situation}</p>
                <p><strong>Complication.</strong> {report.problem_framing.scq.complication}</p>
                <p><strong>Question.</strong> {report.problem_framing.scq.question}</p>
              </dl>
              {report.problem_framing.scope?.decision_owner && <p className="prose"><strong>Decision owner.</strong> {report.problem_framing.scope.decision_owner}</p>}
              <h3>Success criteria</h3><List items={report.problem_framing.success_criteria} />
              <h3>Key unknowns</h3><List items={report.problem_framing.key_unknowns} />
            </Fold>
          )}
          {report.issue_tree && (
            <Fold title={`Issue tree · ${report.issue_tree.branches.length} branches`}>
              {report.issue_tree.branches.map((b, i) => (
                <div key={i} style={{ marginBottom: 12 }}>
                  <strong style={{ fontWeight: 500 }}>{b.name}</strong>
                  <List items={b.questions?.length ? b.questions : b.sub_branches} />
                </div>
              ))}
              {report.issue_tree.mece_check && <p className="muted small prose">MECE check: {report.issue_tree.mece_check}</p>}
            </Fold>
          )}
          {report.hypotheses && (
            <Fold title={`Hypotheses · ${report.hypotheses.hypotheses.length}`}>
              <div className="table-wrap">
                <table className="t">
                  <thead><tr><th>Hypothesis</th><th>Evidence needed</th><th>Would be wrong if</th></tr></thead>
                  <tbody>{report.hypotheses.hypotheses.map((h, i) => (
                    <tr key={i}><td>{h.hypothesis}</td><td>{h.evidence_needed}</td><td>{h.disconfirming_evidence || "—"}</td></tr>
                  ))}</tbody>
                </table>
              </div>
            </Fold>
          )}
          {memo && memo.risks_and_mitigations.length > 0 && (
            <Fold title={`Risks · ${memo.risks_and_mitigations.length}`}>
              <div className="table-wrap"><table className="t">
                <thead><tr><th>Risk</th><th>Mitigation</th></tr></thead>
                <tbody>{memo.risks_and_mitigations.map((r, i) => <tr key={i}><td>{r.risk}</td><td>{r.mitigation}</td></tr>)}</tbody>
              </table></div>
            </Fold>
          )}
          {report.deck_outline && report.deck_outline.slides.length > 0 && (
            <Fold title={`Deck storyline · ${report.deck_outline.slides.length} pages`}>
              <p className="prose"><strong>{report.deck_outline.governing_thought}</strong></p>
              <ol className="list">{report.deck_outline.slides.map((s, i) => <li key={i}>{s.action_title}</li>)}</ol>
            </Fold>
          )}
        </Block>
      )}
    </article>
  );
}

function KeyFigures({ report }: { report: ReportData }) {
  const base = report.financial_model?.base;
  const items: { value: string; label: string; prov: "computed" | "assumption" | "provided" }[] = [];
  if (base) {
    for (const key of FIGURE_ORDER) {
      const display = base.display_figures?.[key];
      if (display) items.push({ value: stripIllustrative(display), label: FIGURE_LABELS[key], prov: provenanceOf(display) });
    }
    // Without a price the engine computes no cash line, so there is no payback to report.
    const cashComputed = base.canonical_figures?.cumulative_cash_at_horizon != null;
    if (base.payback_month || cashComputed) {
      items.push({
        value: base.payback_month ? `Month ${base.payback_month}` : "Not within horizon",
        label: `Payback (${base.horizon_months}-month model)`,
        prov: "computed",
      });
    }
  }
  const cap = report.capacity_model?.max_supportable_customers_steady_state;
  if (cap != null) items.push({ value: Math.round(cap).toLocaleString(), label: "Customers support can carry", prov: "computed" });
  if (!items.length) return null;
  return (
    <>
      <div className="figures">
        {items.slice(0, 4).map((f, i) => (
          <div className="figure" key={i}>
            <div className="v"><span className={`prov-${f.prov}`}>{f.value}</span></div>
            <div className="l">{f.label}</div>
          </div>
        ))}
      </div>
      <ProvenanceLegend />
    </>
  );
}

export function ProvenanceLegend() {
  return (
    <div className="legend" aria-label="How to read the underlines">
      <span className="prov-computed">Computed by the model engines</span>
      <span className="prov-assumption">Rests on assumptions to validate</span>
      <span className="prov-provided">Provided by you</span>
    </div>
  );
}

function OptionsTable({ evaluation }: { evaluation: NonNullable<ReportData["options_evaluation"]> }) {
  return (
    <div className="table-wrap">
      <table className="t">
        <thead>
          <tr>
            <th className="n">#</th><th>Option</th><th>Weighted score</th>
            {evaluation.criteria.map((c) => <th key={c.name} className="n crit" title={`${c.name}: ${c.rationale}`}>{shorten(c.name)}<span className="muted"> {c.weight_pct}%</span></th>)}
          </tr>
        </thead>
        <tbody>
          {evaluation.options.map((o) => {
            const scores = Object.fromEntries(o.scores.map((s) => [s.criterion, s]));
            return (
              <tr key={o.option} className={o.rank === 1 ? "lead-row" : undefined}>
                <td className="n">{o.rank}</td>
                <td style={{ minWidth: 220 }}>
                  {o.option}{o.is_do_nothing && <span className="tag" style={{ marginLeft: 6 }}>do nothing</span>}
                  {o.key_risk && <div className="muted small" style={{ marginTop: 3 }}>Risk: {o.key_risk}</div>}
                </td>
                <td>
                  <div className="scorebar">
                    <div className="track"><div className={`fill ${o.is_do_nothing ? "baseline" : ""}`} style={{ width: `${((o.weighted_score - 1) / 4) * 100}%` }} /></div>
                    <b>{o.weighted_score.toFixed(2)}</b>
                  </div>
                </td>
                {evaluation.criteria.map((c) => <td key={c.name} className="n" title={scores[c.name]?.rationale}>{scores[c.name]?.score ?? "—"}</td>)}
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

function Economics({ report }: { report: ReportData }) {
  const fm = report.financial_model!;
  const keys = Object.keys(fm.base.display_figures ?? {});
  return (
    <Block id="economics" title="Economics" sub={`Low, base and high scenarios over ${fm.base.horizon_months} months, computed from the driver assumptions. Currency: ${fm.base.currency}.`}>
      <div className="table-wrap">
        <table className="t">
          <thead><tr><th>Figure</th><th className="n">Low</th><th className="n">Base</th><th className="n">High</th></tr></thead>
          <tbody>
            {keys.map((k) => (
              <tr key={k}>
                <td>{FIGURE_LABELS[k] ?? humanize(k)}</td>
                {(["low", "base", "high"] as const).map((s) => {
                  const d = fm[s].display_figures?.[k];
                  return <td key={s} className="n">{d ? <span className={`prov-${provenanceOf(d)}`}>{stripIllustrative(d)}</span> : "—"}</td>;
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <ProvenanceLegend />
      <Warnings items={fm.base.warnings} />
    </Block>
  );
}

/** Answer first: the recommendation's opening sentence carries the decision;
 * the rest (reasoning, conditions) reads as supporting text beneath it. */
function Lead({ text }: { text: string }) {
  const match = text.match(/^(.{40,320}?[.;:])\s+(?=[A-Z])/s);
  if (!match) return <p className="lead">{text}</p>;
  const first = match[1].replace(/[;:]$/, ".");
  return (
    <>
      <p className="lead lead-strong">{first}</p>
      <p className="lead-sub">{text.slice(match[0].length)}</p>
    </>
  );
}

function shorten(text: string): string {
  const first = text.split(/[,(:]| if | with | or /)[0].trim();
  return first.length > 28 ? `${first.slice(0, 26)}…` : first;
}

function WebResearch({ research }: { research: NonNullable<ReportData["web_research"]> }) {
  const searches = `${research.searches} search${research.searches === 1 ? "" : "es"}`;
  return (
    <Block id="web" title="Web sources" sub={`Public sources from ${searches}. Not verified by the team; check a figure at its source before relying on it.`}>
      {research.summary && <p className="prose">{research.summary}</p>}
      {research.facts.length > 0 && (
        <ul className="list web-facts">
          {research.facts.map((f, i) => (
            <li key={i}>
              {f.claim}{f.as_of && <span className="muted"> ({f.as_of})</span>}{" "}
              {f.source_ids.map((id) => <a key={id} className="cite" href={`#src-${id}`} aria-label={`Source ${id}`}>[{id}]</a>)}
              {f.confidence !== "high" && <span className="muted"> · {f.confidence} confidence</span>}
            </li>
          ))}
        </ul>
      )}
      {research.gaps.length > 0 && <><h3>Not found online</h3><List items={research.gaps} /></>}
      {research.sources.length > 0 && (
        <>
          <h3>Sources</h3>
          <ol className="sources">
            {research.sources.map((s) => (
              <li key={s.id} id={`src-${s.id}`} value={s.id}>
                {isWebUrl(s.url)
                  ? <a href={s.url} target="_blank" rel="noopener noreferrer">{s.title || s.url}</a>
                  : <span>{s.title || s.url}</span>}
                <span className="muted"> · {hostOf(s.url)}{s.page_age ? ` · ${s.page_age}` : ""}</span>
              </li>
            ))}
          </ol>
        </>
      )}
      {research.dropped_claims > 0 && <p className="sub">{research.dropped_claims} claim{research.dropped_claims === 1 ? "" : "s"} without a matching source were left out.</p>}
    </Block>
  );
}

// A source's URL comes from a web page the model read. Only http(s) becomes a
// link: a javascript: or data: URL would run in this page when clicked.
function isWebUrl(url: string): boolean {
  try { return ["http:", "https:"].includes(new URL(url).protocol); } catch { return false; }
}

function hostOf(url: string): string {
  try { return new URL(url).hostname.replace(/^www\./, ""); } catch { return url; }
}

function Block({ id, title, sub, children }: { id: string; title: string; sub?: string; children: ReactNode }) {
  return (
    <section id={id} className="section">
      <h2>{title}</h2>
      {sub && <p className="sub">{sub}</p>}
      {children}
    </section>
  );
}

function Fold({ title, children }: { title: string; children: ReactNode }) {
  return (
    <details className="fold">
      <summary><ChevronRight />{title}</summary>
      <div className="fold-body">{children}</div>
    </details>
  );
}

function List({ items }: { items?: string[] }) {
  if (!items?.length) return null;
  return <ul className="list">{items.map((item, i) => <li key={i}>{item}</li>)}</ul>;
}

function Warnings({ items }: { items?: string[] }) {
  if (!items?.length) return null;
  return <ul className="warn-list">{items.map((w, i) => <li key={i}><AlertTriangle />{w}</li>)}</ul>;
}
