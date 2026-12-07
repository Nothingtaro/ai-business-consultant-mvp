# Benchmarks (curated by people, not generated)

This folder is intentionally empty of numbers. Benchmarks must come from real, citable sources chosen by a person; a model must never write them.

Not yet loaded into prompts: `utils/prompt_loader.py::load_system_prompt` reads only `standards/` and the chosen playbook. Wire benchmarks in (and give them their own provenance label) once the first curated file exists and an eval shows it improves driver assumptions.

Proposed format, one YAML file per topic (e.g. `saas_retention.yaml`):

```yaml
- metric: monthly_logo_churn_pct
  segment: B2B SaaS, SMB customers
  region: Global
  range: [low, high]          # the published range, unchanged
  year: 2025                  # year of the underlying data
  source: "Publisher, report title"
  url: "https://..."
  notes: "Definition used by the source; caveats."
```

Rules: keep the source's own definition; record the year; never average across sources with different definitions; review annually.
