"""Answer a question about the uploaded dataset: choose, compute, interpret.

"Agent proposes, workflow acts", with read-only tools:
1. The model picks one analysis from a fixed whitelist (`DataAnalysisChoice`)
   and the columns to run it on, from the data profile alone.
2. Python validates the column names against the real dataframe and runs the
   tool from `tools/analysis_tools.py`. An invalid choice falls back to the
   general exploration rather than failing the request.
3. The model interprets the computed result (`DataInsightOutput`).

Every number in the readout comes from step 2. Cell values and column names
are user data, so the tool output is fenced as untrusted before it reaches
the interpretation prompt.
"""

from __future__ import annotations

import pandas as pd

from core.config import AppConfig
from core.schemas import AgentResult, AnalysisResult, BusinessProblemInput, DataAnalysisChoice, DataInsightOutput
from tools.analysis_tools import run_eda, run_segmentation_analysis
from tools.query_tools import run_queries
from utils.json_parser import model_to_markdown
from utils.llm_client import AgentUsage, call_agent, combine_usage
from utils.prompt_loader import load_prompt_template, load_system_prompt, render_prompt
from utils.untrusted import UPLOADED_DATA, fence


def run(
    business_input: BusinessProblemInput,
    prior_results: list[AgentResult],
    config: AppConfig,
    dataframe: pd.DataFrame | None = None,
) -> tuple[AgentResult, AgentUsage]:
    system_prompt = load_system_prompt(config)

    choose_template = load_prompt_template(config.prompts_dir, "data_analyst_choice")
    context, instructions = render_prompt(choose_template, business_input, prior_results)
    choice, choice_usage = call_agent(system_prompt, context, instructions, DataAnalysisChoice, config=config)

    analysis, note = run_choice(choice, dataframe)
    query_results = run_queries(dataframe, choice.queries) if dataframe is not None and choice.queries else []

    interpret_template = load_prompt_template(config.prompts_dir, "data_analyst")
    interpret_context = context + [_analysis_block(analysis, choice, note, query_results)]
    insight, insight_usage = call_agent(
        system_prompt, interpret_context, interpret_template, DataInsightOutput, config=config
    )

    data = insight.model_dump()
    data["analysis_result"] = analysis.model_dump()
    data["analysis_choice"] = choice.model_dump()
    data["query_results"] = query_results
    result = AgentResult(
        key="data_analyst",
        title="Data Analysis",
        content=model_to_markdown(insight),
        data=data,
    )
    return result, combine_usage(choice_usage, insight_usage)


def run_choice(choice: DataAnalysisChoice, dataframe: pd.DataFrame | None) -> tuple[AnalysisResult, str]:
    """Run what the model asked for if the columns exist; otherwise explain
    why and run the general exploration instead."""
    if dataframe is None:
        empty = AnalysisResult(
            analysis_type="unavailable",
            title="No dataset",
            summary="No uploaded dataset is available in this session, so no analysis was computed.",
        )
        return empty, "No dataframe was available."

    if choice.analysis_type == "segmentation":
        missing = [
            column
            for column in (choice.segment_column, choice.metric_column, choice.weight_column)
            if column and column not in dataframe.columns
        ]
        if not choice.segment_column or not choice.metric_column:
            return run_eda(dataframe), "Segmentation needs a segment and a metric column; ran exploration instead."
        if missing:
            return run_eda(dataframe), f"Requested column(s) not in the dataset: {', '.join(missing)}; ran exploration instead."
        return (
            run_segmentation_analysis(
                dataframe,
                segment_col=choice.segment_column,
                metric_col=choice.metric_column,
                weight_col=choice.weight_column or None,
            ),
            "",
        )
    return run_eda(dataframe), ""


def _round(value):
    """Three significant decimals at most: the model quotes what it is given,
    and 0.7735849056603774 reads as more certain than 53 rows can support."""
    if isinstance(value, float):
        return round(value, 3) if abs(value) < 100 else round(value, 1)
    if isinstance(value, dict):
        return {key: _round(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_round(item) for item in value]
    return value


def _analysis_block(
    analysis: AnalysisResult, choice: DataAnalysisChoice, note: str, query_results: list[dict] | None = None
) -> str:
    table = _round(analysis.result_table[:25])
    body = (
        "## Computed Analysis Result\n\n"
        f"**Analysis run:** {analysis.title} ({analysis.analysis_type})\n\n"
        f"**Why this analysis:** {choice.rationale}\n\n"
        + (f"**Note:** {note}\n\n" if note else "")
        + f"**Summary:** {analysis.summary}\n\n"
        f"**Key metrics:** {_round(analysis.key_metrics)}\n\n"
        f"**Result table (first {len(table)} rows):** {table}\n\n"
        f"**Warnings:** {'; '.join(analysis.warnings) or 'None'}\n\n"
        f"**Limitations:** {'; '.join(analysis.limitations) or 'None'}"
    )
    if query_results:
        body += "\n\n## Query Results\n" + "\n".join(_query_line(i, r) for i, r in enumerate(query_results, 1))
    return fence(UPLOADED_DATA, body)


def _query_line(number: int, result: dict) -> str:
    head = f"\n**Query {number}** ({result.get('operation')}"
    head += f": {result['purpose']})" if result.get("purpose") else ")"
    if "error" in result:
        return f"{head} - not run: {result['error']}"
    note = f" {result['note']}" if result.get("note") else ""
    return f"{head} - {result.get('description', '')}:{note} {result.get('rows', [])}"
