---
name: kg-dashboard
applies_to: dashboard, number card, chart, KPI, monitoring
owner: Krunal
updated: 2026-11-29
---

## When to use

"Build a dispatch dashboard."
"Show me daily dispatch as a chart."
"Create a number card for cylinders in WIP."
"I want a dashboard with X, Y and Z."

## Definition

A **Dashboard** in Frappe is a collection of **Dashboard Charts** and **Number Cards** bound to a **Workspace**. Charts pull from Reports (preferred) or custom SQL. Number Cards aggregate a single value from a doctype or report.

The copilot can create new charts, cards and dashboards, but **it cannot edit an existing dashboard's layout** — that would be a write to an existing record. Adding a chart to an existing dashboard is refused with a dry-run message telling the user to raise a PR.

## Field map

| Artifact | Key fields |
|---|---|
| Dashboard Chart | `chart_name`, `chart_type` (Report/Count/Sum/Average), `report_name` or `document_type`/`based_on`/`value_based_on`, `filters_json`, `time_interval`, `timespan` |
| Number Card | `label`, `type` (Document Type/Report/Custom), `document_type`, `function` (Count/Sum/Avg), `aggregate_function_based_on`, `filters_json` |
| Dashboard | `dashboard_name`, `charts` (child table of `Dashboard Chart` links) |

## Steps

1. `glossary_lookup("dispatch")` and/or the relevant term.
2. `report_inventory(ref_doctype="Sales Order")` — does a suitable report already exist? Prefer reusing a Report over writing custom SQL.
3. If a Report exists, `create_dashboard_chart` with `chart_type="Report"` pointing at it.
4. If no Report exists, `create_query_report` first, then the chart.
5. `create_number_card` for single-value KPIs.
6. `create_dashboard_chart` / `create_number_card` return dry-run payloads — show them to the user.
7. On explicit approval, re-call with `dry_run=0`.
8. `create_dashboard` with the new chart/card names in its `charts` child table. (A dashboard is create-only.)

## Query template — dispatch trend chart

Reuse the existing `Dispatch report Monthly` report, or if creating a new Query Report:

```sql
select
    date_format(so.custom_closed, '%%Y-%%m') as month,
    count(*) as jobs,
    sum(so.custom_no_of_cylinders) as cylinders
from `tabSales Order` so
where so.docstatus = 1
  and so.custom_closed between %(from_date)s and %(to_date)s
group by month
order by month
```

Then `create_dashboard_chart("Dispatch Monthly Cylinders", {"chart_type": "Report", "report_name": "Dispatch report Monthly", "is_public": 1})`.

## Validation

- Every chart/card created with `dry_run=1` first. The user must confirm.
- `chart_type="Report"` is strongly preferred over `chart_type="Custom"` with raw SQL — it inherits the report's filters and permissions.
- A Number Card's `filters_json` must be a valid JSON object, not a string.
- `time_interval` for time-series charts: Yearly/Quarterly/Monthly/Weekly/Daily.
- The dashboard itself has no data source — it only groups charts. Creating it is harmless; editing its layout is not permitted.

## Anti-patterns

| Wrong | Why |
|---|---|
| `create_dashboard_chart` with a new SQL query instead of a Report | The query bypasses the report's filter UI and prepared-report caching |
| Editing `dashboard.charts` to add a card | Modifies an existing record — refused. Create a new dashboard or PR. |
| `type="Report"` on a Number Card without a `report_name` | The card will show zero. |
| `function="Sum"` on a Number Card without `aggregate_function_based_on` | The card will error. |
| Using `posting_date` from Delivery Note | Not the dispatch date. |

## Follow-ups worth suggesting

- "Should I add a workspace link to this dashboard?" → `create_workspace` if needed.
- "Do you want this on a TV/mobile?" → Set `is_standard=0`, `is_public=1`, and add to a public workspace.