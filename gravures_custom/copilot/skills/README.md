# Skills

One markdown file per recurring task. A skill is loaded **before** the agent acts, and it outranks the model's general knowledge.

## Why files, not fine-tuning

A skill is a diff. Krunal can edit `dispatch-report.md` in a browser and the change takes effect on the next request. Fine-tuning needs a dataset, a GPU and a week. We fine-tune only after 300+ accepted artifacts, and only to compress what the skills already say.

## Format

```markdown
---
name: kebab-case-id
applies_to: short description of the trigger
owner: Krunal
updated: YYYY-MM-DD
---

## When to use
Phrases the user actually says.

## Definition
The business meaning, in one or two sentences. This is the part models get wrong.

## Field map
| Term | DocType | Field | Type |

## Steps
1. Numbered, in the order the agent must call tools.

## Query template
Runnable SQL with named parameters.

## Validation
Checks that must pass before the answer is returned.

## Anti-patterns
Things that look right and are wrong. This section saves the most time.
```

## Rules

- **Never** put a field name in a skill that you have not seen in `describe_doctype`. Run `tools/build_corpus.py` after every `bench migrate` and check the diff.
- Every query template must pass `validate_sql` unchanged.
- If a skill and `docs/GLOSSARY.md` disagree, the glossary wins and the skill is a bug.
- Keep them short. A skill that needs scrolling is a skill the model will skim.

## Index

| Skill | Trigger |
|---|---|
| `dispatch-report.md` | "how much did we dispatch", "dispatch by job type", "monthly dispatch" |
| `job-card-stages.md` | "WIP by stage", "where are jobs stuck", "cycle time" |
| `kg-dashboard.md` | "build a dashboard", "show me a chart", "number card for KPI" |
| `drawing-details.md` | "drawing for job", "color separation", "pending drawing approval" |
