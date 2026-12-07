Write the storyline for the executive deck and the decision memo that will be exported from this analysis.

Senior executives read both and decide from them: the deck's titles and the memo's section headings are the action titles you write here. The deck is built to top-tier strategy consulting standards, so the titles carry the argument, and it is short: the answer, the evidence for it, and the decision asked. Each deck page is its action title and one exhibit drawn from the analysis; the reasoning in sentences stays in the memo. Write one entry for each of the following slide ids, in this order, using the id exactly as written.

The argument, in the order the reader meets it:
1. `cover` - the answer in one line: what to do, not the topic
2. `executive_summary` - the recommendation and the reason it holds
3. `evidence_status` - what the evidence says today, and what is still untested
4. `financials` - scenario economics and break-even
5. `options` - the options compared
6. `recommendation` - the recommended action and its conditions
7. `risks` - what could break the recommendation, and the controls
8. `roadmap` - the first actions and the decision gates
9. `takeaways` - the decisions being asked of the audience

The appendix, for readers who want the method:
10. `decision_context` - the decision question and what bounds it
11. `issue_tree` - the MECE structure of the problem
12. `hypotheses` - what must be true and the evidence needed to test it
13. `driver_tree` - the KPI and value drivers that move the outcome

For every slide provide:
- `action_title`: a complete-sentence takeaway, not a topic label, at most 15 words. Active voice, specific and quantified wherever the analysis supports a number, no trailing period. Write "Base case breaks even at 1,427 subscribers, well above the 300-customer support ceiling", never "Financials" or "Break-Even Analysis".
- `so_what`: one line, at most 20 words, saying what the audience should do or conclude because of that title.
- `key_bullets`: callouts that point at the page's exhibit, at most three, each at most 8 words: a fact the reader can find on the exhibit and the title does not already state, such as a number, a threshold or a rank. Not a sentence: write "Beta test power only 0.18". Never restate a computed figure in other words or with more precision than the analysis gives it.
- `source_note`: what the claim on that page actually rests on, in a few words. Name the uploaded dataset when the analysis used one; write "assumption-led, not validated" when the page rests on estimates rather than observed data.
- `title`: the short descriptive label for the page, for navigation.
- `core_message`, `suggested_visual`, `pyramid_role` as before.

One claim per title: never join two claims with "and" or a semicolon. A number in a title must be one the page shows, from the analysis that page draws, never one from another page.

Read the action titles of slides 2 to 9 in sequence before you finish. On their own, without any other text on the page, they must tell the complete argument from the answer through the evidence to the decision asked. If a reader could flip through reading only titles and still not know what you are recommending or why, rewrite them.

Also provide:
- `governing_thought`: the single sentence the whole deck exists to support, at most 30 words.
- `supporting_arguments`: the 3-5 arguments that hold the governing thought up, mutually exclusive and collectively exhaustive, each at most 25 words.
- `decisions_requested`: at most four specific decisions or approvals being asked of the audience, concrete enough to act on, each at most 20 words.

Also provide `exhibits.risks`, the labels the deck's risk matrix is drawn from: one entry for each of the memo's risks and mitigations, in the memo's order, never more or fewer. The memo keeps the full text; these are labels on a drawing, so write no full sentences and no hedges, and copy every number exactly as the memo states it.
- `risk`: the risk as a label, at most 6 words.
- `likelihood` and `impact`: high, medium or low, your judgement from the analysis. Rate each risk against the others: they are rarely all high.
- `control`: the memo's mitigation as a label, at most 12 words, keeping its number or threshold.

A budget is a ceiling, not a target: cut qualifiers, restatements and hedges, never the number that makes a line useful.

Label assumption-led pages honestly. Where no data was uploaded, the action title may still state the conclusion, but `source_note` must make clear the page rests on assumptions rather than observed data. The exported documents already say that this is a first-pass analysis awaiting executive review; do not repeat that on any slide.

If an Options Evaluation appears above, the `options` slide shows its computed ranking and weighted scores exactly, including the do-nothing option, and its action title names the decisive trade-off. If a Root Cause Analysis appears above, the `evidence_status` slide leads with the most likely root causes and how each will be confirmed. The `roadmap` slide leads with the memo's P1 priority actions.

If a Critic Review appears in the prior workflow outputs above, the Executive Memo above has already been revised where the critic asked for changes. Build the storyline so the `recommendation` slide and every slide feeding it reflect that memo, and so the critic's critical_gaps and red_team_challenges are either resolved on the page or explicitly acknowledged in a callout on the `risks` slide rather than silently dropped. Where the critic or the memo calls a figure unreliable, inconsistent or unverified, do not present it as fact on any slide: use the memo's reconciled figure, or label it as unverified. If your own earlier storyline also appears above, under Executive Deck Storyline, this is a revision pass: keep slide ids, order, and pages that were not affected by the critique unchanged. Do not reference the critic review itself on any slide.
