---
name: dispatch-report
applies_to: dispatch volume, dispatch by job type, monthly dispatch, dispatch value
owner: Krunal
updated: 2026-11-29
---

## When to use

"How much did we dispatch last month?"
"Dispatch by job type for FY 2025-26."
"Which customers did we dispatch to in October?"
"Monthly dispatch trend."

## Definition

**Dispatch is `Sales Order.custom_closed`.** It is a Date. There is no boolean, no status transition, and ERPNext's own `status` / `per_delivered` / `delivery_date` fields are *not* the dispatch record.

A Sales Order is dispatched when `custom_closed IS NOT NULL`. Dispatched volume is counted on the Sales Order, not on the Delivery Note, because the shop floor closes the order when the goods leave.

## Field map

| Term | DocType | Field | Type |
|---|---|---|---|
| Dispatch date | Sales Order | `custom_closed` | Date |
| Job type | Sales Order | `custom_jobtype` | Select |
| Cylinders | Sales Order | `custom_no_of_cylinders` | Int |
| Customer | Sales Order | `customer` | Link → Customer |
| Order value | Sales Order | `grand_total` | Currency |
| Job name | Sales Order | `custom_job_name` | Data |

## Steps

1. `glossary_lookup("dispatch")` — confirm the definition, do not skip this.
2. `describe_doctype("Sales Order")` — confirm the field names above still exist.
3. `validate_sql(query)` with the template below.
4. `sample_result(query)` with a 5-row cap — eyeball the job types and values.
5. `run_readonly_sql(query)` and return the table plus the validation notes.

## Query template

```sql
select
    so.custom_jobtype              as job_type,
    count(*)                       as jobs,
    sum(so.custom_no_of_cylinders) as cylinders,
    sum(so.grand_total)            as value,
    min(so.custom_closed)          as first_dispatch,
    max(so.custom_closed)          as last_dispatch
from `tabSales Order` so
where so.docstatus = 1
  and so.custom_closed between %(from_date)s and %(to_date)s
group by so.custom_jobtype
order by cylinders desc
```

Monthly variant — replace the `group by`:

```sql
    date_format(so.custom_closed, '%%Y-%%m') as month
```

Note the doubled `%%` — `frappe.db.sql` treats `%` as a placeholder, so any literal percent must be escaped.

## Validation

- `docstatus = 1` — cancelled (2) and draft (0) orders are excluded. Draft orders have no dispatch date anyway; cancelled ones may.
- A `NULL` job type row means the field was left blank on a dispatched order. Report it as **"Unclassified: N"** rather than dropping it, because dropping it makes the total wrong.
- `sum(cylinders)` must be ≥ `count(jobs)`; if not, some orders have `custom_no_of_cylinders = 0` and that is a data-quality finding, not a query bug.
- Cross-check: `select count(*) from \`tabSales Order\` where docstatus = 1 and custom_closed between ...` must equal `sum(jobs)`.

## Anti-patterns

| Wrong | Why |
|---|---|
| `where status = 'Completed'` | ERPNext status is not the dispatch record |
| `where per_delivered = 100` | Depends on Delivery Notes, which the shop floor does not always raise |
| `custom_closed = 1` | It is a Date, not a Check |
| Joining on `custom_job_name` | Not unique — join on Sales Order / Work Order |
| `custom_job_type` on Sales Order | Wrong spelling — Sales Order uses `custom_jobtype` |
| `Delivery Note.posting_date` | Records the paperwork, not the dispatch decision |

## Follow-ups worth suggesting

- `Dispatch Monthly Customer` already exists; prefer `run_report` over new SQL if the user just wants the existing view.
- If the user asks for a *new* dispatch report, call `duplicate_reports(ref_doctype="Sales Order")` first. There are six dispatch reports already; consolidating them is more valuable than adding a seventh.
