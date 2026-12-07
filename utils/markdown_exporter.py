from __future__ import annotations

import re
from datetime import datetime

from core.schemas import FinalConsultingReport


def build_markdown_report(report: FinalConsultingReport) -> str:
    """Build the client-ready markdown work product.

    A v2 report (`execution_plan` set) contains only the sections its plan
    ran, so single- and selective-mode requests export what was asked for
    rather than 27 headings of "Not provided". A full run and every v1 report
    export the complete document.

    What the client reads is the analysis, not how it was made: the agent
    list, the partner-review score and red-team notes, and product
    boilerplate are run notes and stay in the app.
    Sections with nothing to say are left out, and headings are sentence case.
    """
    plan = report.execution_plan
    if report.conversation_reply is not None:
        # A chat reply is not a consulting document: no title block, no basis line.
        return report.conversation_reply.reply.strip() + "\n"
    if plan is not None and plan.mode == "single":
        sections = [
            _title(report),
            _direct_answer(report),
            _data_insight(report),
            _saved_analysis_results(report),
            _web_research(report),
        ]
    elif plan is not None and plan.mode == "selective":
        ran = set(plan.steps)
        sections = [
            _title(report),
            _uploaded_data_profile(report),
            _data_insight(report),
            _executive_summary(report),
            _decision_question(report) if "problem_framing" in ran else "",
            _scq(report) if "problem_framing" in ran else "",
            _root_cause(report),
            _issue_tree(report) if "issue_tree" in ran else "",
            _hypothesis_tree(report) if "hypotheses" in ran else "",
            _insight_synthesis(report) if "insight_synthesis" in ran else "",
            _scenario_sensitivity_analysis(report) if "financial_assumptions" in ran else "",
            _options_evaluation(report),
            _recommendation(report) if "executive_memo" in ran else "",
            _priority_actions(report),
            _risk_register(report) if "executive_memo" in ran else "",
            _slide_storyline(report) if "deck_outline" in ran else "",
            _web_research(report),
        ]
    else:
        sections = [
            _title(report),
            _uploaded_data_profile(report),
            _saved_analysis_results(report),
            _data_insight(report),
            _executive_summary(report),
            _decision_question(report),
            _scq(report),
            _success_criteria(report),
            _root_cause(report),
            _issue_tree(report),
            _hypothesis_tree(report),
            _analytics_plan(report),
            _insight_synthesis(report),
            _kpi_driver_tree(report),
            _data_request_list(report),
            _evidence_register(report),
            _assumption_register(report),
            _options_evaluation(report),
            _strategic_options_matrix(report),
            _recommendation(report),
            _expected_impact(report),
            _scenario_sensitivity_analysis(report),
            _risk_register(report),
            _priority_actions(report),
            _action_plan(report),
            _decision_roadmap(report),
            _stakeholder_lens(report),
            _slide_storyline(report),
            _web_research(report),
        ]
    model_titles = {result.title for result in report.data_analysis_results}
    sections = [_EMPTY_SUBSECTION.sub("", section) if section else section for section in sections]
    kept = [_sentence_case_headings(section, model_titles) for section in sections if _has_content(section)]
    return "\n\n".join(kept).strip() + "\n"


_EMPTY_BODIES = {"", "not provided.", "not provided", "- not provided."}
# "### Next 30 days" followed only by "Not provided." (up to the next heading or the end).
_EMPTY_SUBSECTION = re.compile(r"\n*^### [^\n]+\n+(?:- )?Not provided\.\s*(?=^#|\Z)", re.M)


def _title(report: FinalConsultingReport) -> str:
    """The decision as the title, and one honest line on what the document is."""
    framing = report.problem_framing
    question = (framing.decision_question if framing and framing.decision_question.strip()
                else report.business_input.problem)
    question = _short_title(" ".join(question.split()))
    basis = ("Preliminary draft built from the brief and stated assumptions; "
             "figures marked illustrative are not validated against data.")
    if report.data_profile or report.data_analysis_results:
        basis = "Preliminary draft built from the brief, the uploaded data and stated assumptions."
    return f"# {question}\n\n*{basis} {datetime.now():%d %B %Y}.*"


def _short_title(question: str) -> str:
    """A title is one line: keep the main clause of a long decision question
    ("Should we launch X with Y, and if so, ..." -> "Should we launch X with Y?").
    The full question follows in its own section."""
    if len(question) <= 110:
        return question
    # Split only where a second question starts, never inside a list ("keep, modify or retire").
    second = (r",?\s+(?:and|or|but)\s+(?:if\b|should\b|what\b|how\b|which\b|when\b|whether\b)"
              r"|,\s+(?:given|while|considering|based on|so that|without)\b|;\s+|\s+-\s+")
    head = re.split(second, question, maxsplit=1)[0].rstrip(" ,.;:")
    if len(head) > 140:
        return "Decision memo"
    return head + ("?" if question.endswith("?") and not head.endswith("?") else "")


def _has_content(section: str) -> bool:
    """False for an empty section, or a heading whose only body is a
    placeholder: a heading over "Not provided." tells the reader nothing."""
    if not section or not section.strip():
        return False
    if not section.lstrip().startswith("#"):
        return True
    body = [line for line in section.strip().splitlines()[1:] if line.strip()]
    return " ".join(body).strip().lower() not in _EMPTY_BODIES


_KEEP_CASE = re.compile(r"^([A-Z0-9/&+]{2,}s?|I)$")


def _lower_word(word: str) -> str:
    """Lower-case a heading word, keeping acronyms: 'CEO' stays, '90-Day' -> '90-day'."""
    return "-".join(part if _KEEP_CASE.match(part.rstrip(":,")) else part.lower() for part in word.split("-"))


def _sentence_case_headings(section: str, model_titles: set[str]) -> str:
    """'## Key Unknowns That Could Change The Answer' becomes '## Key unknowns
    that could change the answer'. Acronyms (SCQ, KPI, CEO) and numbers keep
    their case; a heading that carries a model-written title keeps its own."""
    lines = []
    for line in section.splitlines():
        match = re.match(r"^(##|###) (.+)$", line)
        if match and match.group(2) not in model_titles:
            words = match.group(2).split(" ")
            first = words[0] if _KEEP_CASE.match(words[0].rstrip(":,")) else words[0][:1] + _lower_word(words[0][1:])
            line = f"{match.group(1)} {' '.join([first, *(_lower_word(w) for w in words[1:])])}"
        lines.append(line)
    return "\n".join(lines)


def _direct_answer(report: FinalConsultingReport) -> str:
    answer = report.advisor_answer
    if answer is None:
        return ""
    parts = ["## Answer", answer.answer, "### Key Points", _bullets(answer.key_points)]
    if answer.assumptions:
        parts += ["### Assumptions", _bullets(answer.assumptions)]
    if answer.caveats:
        parts += ["### Caveats", _bullets(answer.caveats)]
    if answer.recommended_next_step:
        parts.append(f"**Recommended next step:** {answer.recommended_next_step}")
    if answer.deeper_analysis_recommended:
        parts.append(f"**A structured analysis is recommended:** {answer.deeper_analysis_reason}")
    return "\n\n".join(parts)


def _data_insight(report: FinalConsultingReport) -> str:
    insight = report.data_insight
    if insight is None:
        return ""
    return "\n\n".join([
        "## Data Analysis",
        f"**{_clean(insight.headline)}**",
        "### Findings", _bullets(insight.findings),
        "### Business Implications", _bullets(insight.business_implications),
        "### Data Limitations", _bullets(insight.data_limitations),
        "### Recommended Next Analyses", _bullets(insight.recommended_next_analyses),
    ])


def _root_cause(report: FinalConsultingReport) -> str:
    rc = report.root_cause
    if rc is None:
        return ""
    rows = [(d.driver, "; ".join(d.sub_drivers), d.likelihood, d.evidence_for, d.test) for d in rc.driver_tree]
    return "\n\n".join([
        "## Root Cause Analysis",
        f"**Symptom:** {_clean(rc.symptom)}",
        _table(["Driver", "Sub-drivers", "Likelihood", "Evidence so far", "Test"], rows),
        "### Most Likely Root Causes", _bullets(rc.most_likely_root_causes),
        "### Ruled Out or Unlikely", _bullets(rc.ruled_out_or_unlikely),
        "### Validation Plan", _bullets(rc.validation_plan),
    ])


def _options_evaluation(report: FinalConsultingReport) -> str:
    ev = report.options_evaluation
    if ev is None or not ev.options:
        return ""
    criteria = [c.name for c in ev.criteria]
    headers = ["Rank", "Option", *[f"{c.name} ({c.weight_pct:g}%)" for c in ev.criteria], "Weighted score", "Key risk"]
    rows = []
    for option in ev.options:
        by_name = {score.criterion: score.score for score in option.scores}
        label = option.option + (" (do nothing)" if option.is_do_nothing else "")
        rows.append((option.rank, label, *[by_name.get(name, "-") for name in criteria],
                     f"{option.weighted_score:.2f}", option.key_risk))
    parts = [
        "## Options Evaluation",
        "Weighted scores (1-5) are computed from the criterion scores, not estimated.",
        _table(headers, rows),
        f"**Leading option:** {_clean(ev.leading_option)} (margin {ev.margin_over_next:.2f})",
        f"**Decisive trade-off:** {_clean(ev.decisive_tradeoff)}",
    ]
    if ev.warnings:
        parts += ["### Caveats", _bullets(ev.warnings)]
    return "\n\n".join(parts)


def _web_research(report: FinalConsultingReport) -> str:
    research = report.web_research
    if research is None:
        return ""
    facts = [
        f"{_clean(f.claim)}" + (f" ({f.as_of})" if f.as_of else "") + " " + "".join(f"[{i}]" for i in f.source_ids)
        + f" - confidence {f.confidence}"
        for f in research.facts
    ]
    sources = [f"[{s.id}] [{_clean(s.title) or s.url}]({s.url})" + (f" - {s.page_age}" if s.page_age else "") for s in research.sources]
    parts = [
        "## Web Research",
        f"Public sources found by {research.searches} web search(es); not verified by the team.",
        _clean(research.summary),
    ]
    if facts:
        parts += ["### Facts", _bullets(facts)]
    if research.gaps:
        parts += ["### Not found online", _bullets(research.gaps)]
    if sources:
        parts += ["### Sources", "  \n".join(sources)]
    return "\n\n".join(p for p in parts if p)


def _priority_actions(report: FinalConsultingReport) -> str:
    actions = report.action_plan.priority_actions
    if not actions:
        return ""
    rows = [(a.priority, a.action, a.impact, a.effort, a.owner, a.timing, a.success_metric, a.addresses)
            for a in actions]
    return "## Priority Actions\n\n" + _table(
        ["Priority", "Action", "Impact", "Effort", "Owner", "Timing", "Success metric", "Addresses"], rows
    )


def build_full_report(report: FinalConsultingReport) -> str:
    return build_markdown_report(report)


def safe_filename(name: str = "consulting_report.md") -> str:
    timestamp = datetime.now().strftime("%Y%m%d_%H%M")
    stem, extension = _split_filename(name)
    stem = re.sub(r"[^a-zA-Z0-9_-]+", "_", stem).strip("_").lower() or "consulting_report"
    extension = re.sub(r"[^a-zA-Z0-9]+", "", extension).lower() or "md"
    return f"{stem}_{timestamp}.{extension}"


def _executive_summary(report: FinalConsultingReport) -> str:
    bullets = []
    if report.problem_framing:
        bullets.append(f"Decision focus: {report.problem_framing.decision_question}")
    if report.executive_memo:
        bullets.append(f"Recommendation: {report.executive_memo.recommendation}")
        bullets.extend(report.executive_memo.rationale[:3])
    if report.expected_impact:
        bullets.append(f"Expected impact: {report.expected_impact[0]}")
    return "## Executive Summary\n\n" + _bullets(bullets)


def _uploaded_data_profile(report: FinalConsultingReport) -> str:
    if not report.data_profile:
        return ""  # the title line already says the work rests on the brief and assumptions
    profile = report.data_profile
    missing_rows = [
        (
            column,
            profile.inferred_dtypes.get(column, ""),
            profile.missing_values.get(column, 0),
            profile.missing_percentages.get(column, 0),
        )
        for column in profile.column_names
    ]
    return (
        "## Uploaded Data Profile\n\n"
        f"**File:** {profile.file_name}\n\n"
        f"**Shape:** {profile.row_count:,} rows x {profile.column_count:,} columns\n\n"
        f"**Duplicate rows:** {profile.duplicate_row_count:,}\n\n"
        f"**Detected date columns:** {', '.join(profile.date_columns_detected) or 'None detected.'}\n\n"
        "### Column Metadata\n\n"
        f"{_table(['Column', 'Type', 'Missing', 'Missing %'], missing_rows)}\n\n"
        "### Data Quality Notes\n\n"
        f"{_bullets(profile.data_quality_notes)}\n\n"
        "### Possible Analysis Suggestions\n\n"
        f"{_bullets(profile.possible_analysis_suggestions)}"
    )


def _saved_analysis_results(report: FinalConsultingReport) -> str:
    if not report.data_analysis_results:
        return ""
    sections = ["## Saved Dataset Analysis Results"]
    for result in report.data_analysis_results:
        sections.append(
            f"### {result.title}\n\n"
            f"{result.summary}\n\n"
            f"**Columns used:** {', '.join(result.input_columns_used) or 'Manual inputs / not applicable'}\n\n"
            f"**Key metrics:** {result.key_metrics}\n\n"
            f"**Warnings:** {'; '.join(result.warnings) or 'None'}\n\n"
            f"**Limitations:** {'; '.join(result.limitations) or 'None'}"
        )
    return "\n\n".join(sections)


def _decision_question(report: FinalConsultingReport) -> str:
    question = report.problem_framing.decision_question if report.problem_framing else report.business_input.problem
    return "## Decision Question\n\n" + question


def _scq(report: FinalConsultingReport) -> str:
    scq = report.problem_framing.scq if report.problem_framing else None
    rows = [
        ("Situation", scq.situation if scq else _join(report.situation_context[:3])),
        ("Complication", scq.complication if scq else "Not provided."),
        ("Question", scq.question if scq else (report.problem_framing.decision_question if report.problem_framing else report.business_input.problem)),
    ]
    return "## SCQ: Situation / Complication / Question\n\n" + _table(["Element", "Content"], rows)


def _success_criteria(report: FinalConsultingReport) -> str:
    criteria = report.problem_framing.success_criteria if report.problem_framing else []
    unknowns = report.problem_framing.key_unknowns if report.problem_framing else []
    return (
        "## Success Criteria\n\n"
        f"{_bullets(criteria)}\n\n"
        "### Key Unknowns That Could Change The Answer\n\n"
        f"{_bullets(unknowns)}"
    )


def _issue_tree(report: FinalConsultingReport) -> str:
    if not report.issue_tree:
        return "## Issue Tree\n\nNot provided."
    rows = [(branch.name, _join(branch.questions), _join(branch.sub_branches)) for branch in report.issue_tree.branches]
    return (
        "## Issue Tree\n\n"
        f"{_table(['Branch', 'Key Questions', 'Sub-Branches'], rows)}\n\n"
        f"**Branch logic:** {report.issue_tree.branch_logic}\n\n"
        "### Highest-Leverage Branches\n\n"
        f"{_bullets(report.issue_tree.highest_leverage_branches)}"
    )


def _hypothesis_tree(report: FinalConsultingReport) -> str:
    if not report.hypotheses:
        return "## Hypothesis Tree\n\nNot provided."
    tree_rows = [
        (item.branch, _join(item.hypotheses), _join(item.evidence_needed), item.decision_link)
        for item in report.hypotheses.hypothesis_tree
    ]
    hypothesis_rows = [
        (item.hypothesis, item.why_it_matters, item.evidence_needed, item.potential_decision_impact)
        for item in report.hypotheses.hypotheses
    ]
    return (
        "## Hypothesis Tree\n\n"
        f"{_table(['Branch', 'Hypotheses', 'Evidence Needed', 'Decision Link'], tree_rows)}\n\n"
        "### Key Hypotheses\n\n"
        f"{_table(['Hypothesis', 'Why It Matters', 'Evidence Needed', 'Decision Impact'], hypothesis_rows)}\n\n"
        f"**Initial lean:** {report.hypotheses.initial_lean}"
    )


def _analytics_plan(report: FinalConsultingReport) -> str:
    if not report.analytics_plan:
        return "## Analytics Plan\n\nNot provided."
    rows = [
        (
            item.hypothesis,
            item.analytical_question,
            item.business_metric_needed,
            _join(item.data_fields_needed),
            item.recommended_analysis_method,
            item.expected_output,
            item.decision_relevance,
            item.priority,
            item.limitations_or_assumptions,
        )
        for item in report.analytics_plan.plan
    ]
    return (
        "## Analytics Plan\n\n"
        f"{report.analytics_plan.summary}\n\n"
        f"{_table(['Hypothesis', 'Analytical Question', 'Metric Needed', 'Data Fields', 'Method', 'Expected Output', 'Decision Relevance', 'Priority', 'Limitations / Assumptions'], rows)}"
    )


def _insight_synthesis(report: FinalConsultingReport) -> str:
    if not report.insight_synthesis:
        return "## Insight Synthesis\n\nNot provided."
    synthesis = report.insight_synthesis
    status_rows = [
        (item.hypothesis, item.status.replace("_", " ").title(), item.rationale)
        for item in synthesis.hypothesis_support_status
    ]
    return (
        "## Insight Synthesis\n\n"
        "### Key Insights\n\n"
        f"{_bullets(synthesis.key_insights)}\n\n"
        "### Observations\n\n"
        f"{_bullets(synthesis.observations)}\n\n"
        "### Supporting Evidence\n\n"
        f"{_bullets(synthesis.supporting_evidence)}\n\n"
        "### Business Implications\n\n"
        f"{_bullets(synthesis.business_implications)}\n\n"
        f"**Confidence level:** {synthesis.confidence_level.title()}\n\n"
        "### Limitations\n\n"
        f"{_bullets(synthesis.limitations)}\n\n"
        "### Recommended Actions\n\n"
        f"{_bullets(synthesis.recommended_actions)}\n\n"
        "### Hypothesis Support Status\n\n"
        f"{_table(['Hypothesis', 'Status', 'Rationale'], status_rows)}"
    )


def _kpi_driver_tree(report: FinalConsultingReport) -> str:
    rows = [
        (item.kpi, item.driver, item.formula_or_logic, item.data_needed, item.assumption_if_no_data)
        for item in report.kpi_driver_tree
    ]
    return "## KPI / Driver Tree\n\n" + _table(
        ["KPI", "Driver", "Formula / Logic", "Data Needed", "Assumption If No Data"],
        rows,
    )


def _data_request_list(report: FinalConsultingReport) -> str:
    rows = [
        (
            item.data_name,
            item.purpose,
            item.owner,
            item.priority,
            _join(item.required_fields),
            item.assumption_if_missing,
        )
        for item in report.data_request_list
    ]
    return "## Data Request List\n\n" + _table(
        ["Data", "Purpose", "Owner", "Priority", "Required Fields", "Assumption If Missing"],
        rows,
    )


def _evidence_register(report: FinalConsultingReport) -> str:
    rows = [
        (
            item.claim,
            item.evidence,
            item.source,
            "Yes" if item.data_backed else "No - assumption-led",
            item.strength,
            item.implication,
        )
        for item in report.evidence_register
    ]
    return "## Evidence Register\n\n" + _table(
        ["Claim", "Evidence", "Source", "Data-Backed", "Strength", "Implication"],
        rows,
    )


def _assumption_register(report: FinalConsultingReport) -> str:
    rows = [
        (item.assumption, item.source, item.importance, item.validation_needed, item.status)
        for item in report.assumption_register
    ]
    return "## Assumption Register\n\n" + _table(
        ["Assumption", "Source", "Importance", "Validation Needed", "Status"],
        rows,
    )


def _strategic_options_matrix(report: FinalConsultingReport) -> str:
    rows = [
        (
            item.option,
            item.description,
            item.upside,
            item.downside,
            item.expected_impact,
            item.investment_required,
            item.confidence_level,
            item.decision_implication,
        )
        for item in report.strategic_options
    ]
    return "## Strategic Options Matrix\n\n" + _table(
        ["Option", "Description", "Upside", "Downside", "Expected Impact", "Investment", "Confidence", "Decision Implication"],
        rows,
    )


def _recommendation(report: FinalConsultingReport) -> str:
    if not report.executive_memo:
        return "## Recommendation With Rationale\n\nNot provided."
    return (
        "## Recommendation With Rationale\n\n"
        f"{report.executive_memo.recommendation}\n\n"
        "### Rationale\n\n"
        f"{_bullets(report.executive_memo.rationale)}\n\n"
        f"**Financial implications:** {report.executive_memo.financial_implications}"
    )


def _expected_impact(report: FinalConsultingReport) -> str:
    return "## Expected Impact\n\n" + _bullets(report.expected_impact)


def _scenario_sensitivity_analysis(report: FinalConsultingReport) -> str:
    if not report.financial_assumptions:
        return "## Scenario / Sensitivity Analysis\n\nNot provided."
    scenario_rows = [
        (
            item.scenario,
            _format_number(item.price),
            _format_number(item.volume),
            _format_number(item.variable_cost_per_unit),
            _format_number(item.fixed_cost),
            _format_number(item.revenue),
            _format_number(item.gross_profit),
            _format_number(item.gross_margin, is_ratio=True),
            _format_number(item.break_even_units),
            _format_number(item.operating_profit),
            item.notes,
        )
        for item in report.financial_assumptions.scenarios
    ]
    break_even = report.financial_assumptions.break_even_logic
    break_even_text = ""
    if break_even:
        break_even_text = (
            "\n\n### Break-Even Logic\n\n"
            f"**Formula:** {break_even.formula}\n\n"
            f"**Interpretation:** {break_even.interpretation}\n\n"
            f"**Key constraint:** {break_even.key_constraint}"
        )
    return (
        "## Scenario / Sensitivity Analysis\n\n"
        f"{_table(['Scenario', 'Price', 'Volume', 'Variable Cost / Unit', 'Fixed Cost', 'Revenue', 'Gross Profit', 'Gross Margin', 'Break-Even Units', 'Operating Profit', 'Notes'], scenario_rows)}\n\n"
        "### Sensitivities\n\n"
        f"{_bullets(report.financial_assumptions.sensitivities)}"
        f"{break_even_text}"
    )


def _risk_register(report: FinalConsultingReport) -> str:
    risks = report.executive_memo.risks_and_mitigations if report.executive_memo else []
    rows = [(risk.risk, risk.why_it_matters, risk.mitigation) for risk in risks]
    return "## Risk Register With Mitigation\n\n" + _table(["Risk", "Why It Matters", "Mitigation"], rows)


def _action_plan(report: FinalConsultingReport) -> str:
    return (
        "## 30 / 60 / 90-Day Execution Plan\n\n"
        "### Next 30 Days\n\n"
        f"{_bullets(report.action_plan.next_30_days)}\n\n"
        "### Next 60 Days\n\n"
        f"{_bullets(report.action_plan.next_60_days)}\n\n"
        "### Next 90 Days\n\n"
        f"{_bullets(report.action_plan.next_90_days)}"
    )


def _decision_roadmap(report: FinalConsultingReport) -> str:
    return "## Decision Roadmap\n\n" + _bullets(report.decision_roadmap)


def _stakeholder_lens(report: FinalConsultingReport) -> str:
    rows = [(stakeholder, _join(items)) for stakeholder, items in report.stakeholder_lens.items()]
    return "## Stakeholder Lens: CEO / CFO / COO / Data Team\n\n" + _table(["Stakeholder", "Likely Lens"], rows)


def _slide_storyline(report: FinalConsultingReport) -> str:
    if not report.deck_outline:
        return "## Slide Storyline Using Pyramid Principle\n\nNot provided."
    rows = [
        (str(slide.slide_number), slide.action_title or slide.title, slide.so_what, slide.pyramid_role, slide.suggested_visual, slide.source_note)
        for slide in report.deck_outline.slides
    ]
    sections = [
        "## Slide Storyline Using Pyramid Principle\n\n"
        "### Governing Thought And Supporting Arguments\n\n"
        f"{_bullets(report.deck_outline.pyramid_principle_storyline)}\n\n"
        "### Action Titles\n\n"
        f"{_table(['Slide', 'Action Title', 'So What', 'Pyramid Role', 'Suggested Visual', 'Basis'], rows)}"
    ]
    if report.deck_outline.decisions_requested:
        sections.append(
            "### Decisions Requested\n\n"
            f"{_bullets(report.deck_outline.decisions_requested)}"
        )
    return "\n\n".join(sections)


def _split_filename(name: str) -> tuple[str, str]:
    if "." not in name:
        return name, "md"
    stem, extension = name.rsplit(".", 1)
    return stem, extension or "md"


def _bullets(items: list[str]) -> str:
    if not items:
        return "Not provided."
    return "\n".join(f"- {_clean(item)}" for item in items)


def _table(headers: list[str], rows: list[tuple[object, ...]]) -> str:
    if not rows:
        return "Not provided."
    # A column that is empty in every row is dropped, not printed as a
    # column of placeholders.
    keep = [i for i in range(len(headers)) if any(not _is_placeholder(row[i]) for row in rows)]
    header_row = "| " + " | ".join(headers[i] for i in keep) + " |"
    divider = "| " + " | ".join("---" for _ in keep) + " |"
    body = ["| " + " | ".join(_clean(row[i]) for i in keep) + " |" for row in rows]
    return "\n".join([header_row, divider, *body])


def _is_placeholder(value: object) -> bool:
    return str(value or "").strip().lower() in _EMPTY_BODIES


def _join(items: list[str]) -> str:
    return "; ".join(_clean(item) for item in items) if items else "Not provided."


def _clean(value: object) -> str:
    return str(value).replace("\n", " ").replace("|", "\\|").strip()


def _format_number(value: float | None, is_ratio: bool = False) -> str:
    if value is None:
        return "Not provided."
    if is_ratio:
        return f"{value * 100:.1f}%"
    if float(value).is_integer() or abs(value) >= 100:
        return f"{value:,.0f}"  # cents on a six-figure sum is false precision
    return f"{value:,.2f}"
