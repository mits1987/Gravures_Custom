---
name: job-card-stages
applies_to: WIP by stage, bottleneck, cycle time, where are jobs stuck
owner: Krunal
updated: 2026-11-29
---

## When to use

"How many cylinders are in engraving right now?"
"Which stage is the bottleneck?"
"Average time in chrome last month."
"What is stuck in proofing?"

## Definition

Every stage on a Job Card stores four fields: `custom_<stage>_start` (Datetime), `custom_<stage>_end` (Datetime), `custom_<stage>_in_progress` (Check), `custom_<stage>_completed` (Check).

- **WIP at a stage** = `_in_progress = 1 AND _completed = 0`.
- **Completed** = `_completed = 1`. Do not infer completion from `_end IS NOT NULL` alone — the shop floor sometimes fills the end time and forgets the checkbox. Report the disagreement instead of silently picking one.
- **Cycle time** = `_end − _start`, in minutes, only where both are set and `_end >= _start`.

There is **no stage table**. The stages are columns, so every cross-stage query is a `UNION ALL` unpivot.

## Field map

| Stage | Prefix | Note |
|---|---|---|
| Cutting | `custom_cutting_` | |
| Engraving | `custom_engraving_` | |
| Chrome | `custom_chrome_` | |
| Platting | `custom_platting_` | **double t** — not "plating" |
| Polishing | `custom_polishing_` | |
| Proofing | `custom_proofing_` | |
| Fabrication | `custom_fabrication_` | |

Copper Cutting and Copper Plating exist as Workspaces but have **no** Job Card fields. Do not invent `custom_copper_*`.

## Query template — WIP by stage

```sql
select 'Cutting' as stage, count(*) as wip
  from `tabJob Card` where docstatus < 2 and custom_cutting_in_progress = 1 and custom_cutting_completed = 0
union all
select 'Engraving', count(*) from `tabJob Card`
  where docstatus < 2 and custom_engraving_in_progress = 1 and custom_engraving_completed = 0
union all
select 'Chrome', count(*) from `tabJob Card`
  where docstatus < 2 and custom_chrome_in_progress = 1 and custom_chrome_completed = 0
union all
select 'Platting', count(*) from `tabJob Card`
  where docstatus < 2 and custom_platting_in_progress = 1 and custom_platting_completed = 0
union all
select 'Polishing', count(*) from `tabJob Card`
  where docstatus < 2 and custom_polishing_in_progress = 1 and custom_polishing_completed = 0
union all
select 'Proofing', count(*) from `tabJob Card`
  where docstatus < 2 and custom_proofing_in_progress = 1 and custom_proofing_completed = 0
union all
select 'Fabrication', count(*) from `tabJob Card`
  where docstatus < 2 and custom_fabrication_in_progress = 1 and custom_fabrication_completed = 0
order by wip desc
```

## Query template — average cycle time

```sql
select
    count(*) as jobs,
    round(avg(timestampdiff(minute, custom_engraving_start, custom_engraving_end)), 1) as avg_minutes,
    round(max(timestampdiff(minute, custom_engraving_start, custom_engraving_end)), 1) as max_minutes
from `tabJob Card`
where docstatus < 2
  and custom_engraving_start is not null
  and custom_engraving_end is not null
  and custom_engraving_end >= custom_engraving_start
```

Swap `engraving` for any stage prefix.

## Validation

- `docstatus < 2` — Job Cards are submittable; cancelled cards must be excluded.
- A stage can be `_completed = 1` with `_start` null. That is a data-quality issue: count it, do not average it.
- `avg_minutes` above ~10,080 (7 days) is almost always a wrong-date typo, not a real cycle time. Flag rows over 7 days separately.
- If every stage reports the same WIP number, the `where` clause is probably wrong — check that the prefix matches the stage.

## Anti-patterns

| Wrong | Why |
|---|---|
| `custom_plating_*` | The schema says `platting` |
| A `Job Card Stage` table | It does not exist; stages are columns |
| `_end is not null` as "completed" | Disagrees with `_completed`; use the checkbox and report the gap |
| `timestampdiff(day, ...)` for cycle time | Loses sub-day resolution; the floor works in hours |
| `custom_copper_*` | No such fields |
