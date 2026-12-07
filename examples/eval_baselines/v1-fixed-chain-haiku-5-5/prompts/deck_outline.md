Write the storyline for the executive deck that will be exported from this analysis.

The deck is built to top-tier strategy consulting standards, so the titles carry the argument. Write one entry for each of the following slide ids, in this order, using the id exactly as written:

1. `cover` - the deck's overall headline
2. `executive_summary` - situation, complication, resolution
3. `decision_context` - the decision question and what bounds it
4. `issue_tree` - the MECE structure of the problem
5. `hypotheses` - what must be true and the evidence needed to test it
6. `evidence_status` - what the evidence says today, and what is still untested
7. `driver_tree` - the KPI and value drivers that move the outcome
8. `financials` - scenario economics and break-even logic
9. `options` - the strategic options compared
10. `recommendation` - the recommended action
11. `risks` - what could break the recommendation, and the controls
12. `roadmap` - the 30/60/90 day execution plan
13. `takeaways` - the decisions being asked of the audience

For every slide provide:
- `action_title`: a complete-sentence takeaway, not a topic label. Active voice, 15 words or fewer, specific and quantified wherever the analysis supports a number, no trailing period. Write "Base case breaks even at 1,427 subscribers, well above the 300-customer support ceiling", never "Financials" or "Break-Even Analysis".
- `so_what`: one line, 20 words or fewer, saying what the audience should do or conclude because of that title.
- `source_note`: what the claim on that page actually rests on, in a few words. Name the uploaded dataset when the analysis used one; write "assumption-led, not validated" when the page rests on estimates rather than observed data.
- `title`: the short descriptive label for the page, for navigation.
- `core_message`, `suggested_visual`, `key_bullets`, `pyramid_role` as before.

Read the action titles in sequence before you finish. On their own, without any other text on the page, they must tell the complete argument from situation through recommendation to execution. If a reader could flip through reading only titles and still not know what you are recommending or why, rewrite them.

Also provide:
- `governing_thought`: the single sentence the whole deck exists to support.
- `supporting_arguments`: the 3-5 arguments that hold the governing thought up, mutually exclusive and collectively exhaustive.
- `decisions_requested`: the 3-5 specific decisions or approvals being asked of the audience, concrete enough to act on.

Label assumption-led pages honestly. Where no data was uploaded, the action title may still state the conclusion, but `source_note` must make clear the page rests on assumptions rather than observed data. Position the deck as a first-pass, assumption-led work product requiring executive review and data validation.

If a Critic Review already appears in the prior workflow outputs above, this is a revision pass: your own earlier storyline is also above, under Executive Deck Storyline, and the Executive Memo above may itself be a revised memo written in response to the same critique. Rebuild the storyline so the `recommendation` slide and every slide feeding it reflect the revised memo, and so the critic's critical_gaps and red_team_challenges are either resolved on the page or explicitly acknowledged in a `risks` bullet rather than silently dropped. Keep slide ids, order, and pages that were not affected by the critique unchanged. Do not reference the critic review itself on any slide.
