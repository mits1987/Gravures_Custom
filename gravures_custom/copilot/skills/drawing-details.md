---
name: drawing-details
applies_to: drawing, artwork, color details, color separation, drawing parameters
owner: Krunal
updated: 2026-11-29
---

## When to use

"Show me the drawing for job X"
"Color separation for drawing Y"
"Which drawings are pending approval?"
"Drawing parameters for customer Z"

## Definition

**Drawing Details** is a standalone doctype that stores customer artwork/design records.
Each Sales Order links to a Drawing via `custom_drawing_id_number`.
Address links via `custom_drawingref` (label "Drawing Parameters").

**Color Details** is a child table on Sales Order, Work Order, and Stock Entry
that stores color separation information for each cylinder.

## Field map

| Term | DocType | Field | Type |
|---|---|---|---|
| Drawing ID | Drawing Details | `name` | Link |
| Drawing Name | Drawing Details | `drawing_name` | Data |
| Customer | Drawing Details | `customer` | Link → Customer |
| Party Drawing Ref | Drawing Details | `party_drawing_ref` | Data |
| Drawing Status | Drawing Details | `status` | Select (Draft, Approved, Rejected) |
| Approved Date | Drawing Details | `approved_date` | Date |
| Color | Color Details | `color` | Data |
| Color Code | Color Details | `color_code` | Data |
| Separation Type | Color Details | `separation_type` | Select |
| Cylinder No | Color Details | `cylinder_no` | Int |
| Proof Status | Color Details | `proof_status` | Select |

## Query template — drawings for a customer

```sql
select
    dd.name as drawing_id,
    dd.drawing_name,
    dd.customer,
    dd.party_drawing_ref,
    dd.status,
    dd.approved_date
from `tabDrawing Details` dd
where dd.customer = %(customer)s
order by dd.creation desc
```

## Query template — color separations for a job

```sql
select
    so.name as sales_order,
    so.custom_job_name,
    cd.color,
    cd.color_code,
    cd.separation_type,
    cd.cylinder_no,
    cd.proof_status
from `tabSales Order` so
join `tabColor Details` cd on cd.parent = so.name
where so.name = %(so_name)s
order by cd.idx
```

## Query template — pending drawing approvals

```sql
select
    dd.name as drawing_id,
    dd.drawing_name,
    dd.customer,
    dd.creation as submitted_date
from `tabDrawing Details` dd
where dd.status = 'Draft'
order by dd.creation
```

## Validation

- Drawing Details is a standalone doctype — not a child table
- Color Details exists on Sales Order, Work Order, AND Stock Entry (check `parenttype`)
- `custom_drawing_id_number` on Sales Order is a Link to Drawing Details
- `Address.custom_drawingref` links Address to Drawing Details (label "Drawing Parameters")

## Anti-patterns

| Wrong | Why |
|---|---|
| Joining `tabDrawing Details` on `tabSales Order.custom_job_name` | Use `custom_drawing_id_number` |
| Querying Color Details without filtering by `parenttype` | Same child table used on 3 doctypes |
| Assuming one drawing per job | One drawing can be used across multiple SOs |

## Follow-ups worth suggesting

- "Should I create a report of pending drawing approvals?"
- "Do you want a dashboard chart of drawings by status?"
- "Need a custom field on Drawing Details for revision tracking?"