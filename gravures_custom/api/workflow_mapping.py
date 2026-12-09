# Copyright (c) 2024, Kreativ Gravures and contributors
# For license information, please see license.txt

"""Shared workflow-action -> date-field mapping API.

Single source of truth for which Sales Order custom date fields get stamped
when a workflow action is applied.

The stamping itself happens server-side in
``gravures_custom.workflow_events.stamp_workflow_date_fields``, which is
registered as a Sales Order ``on_update`` hook.  Frappe's ``apply_workflow``
always ends in ``doc.save()``, so that hook fires for the Desk action button
*and* for the Scan App - both stamp the same fields for the same action.

This module only resolves the mapping; it is the lookup used by that hook and
by the DocType's client script.
"""

import frappe

MAPPING_DOCTYPE = "Workflow Date Field Mapping"
CHILD_DOCTYPE = "Workflow Date Field Item"
SALES_ORDER = "Sales Order"


def get_action_date_fields(action):
    """Return list of Sales Order date fieldnames for a workflow action.

    Args:
        action: Workflow action name (e.g. "Send for Engraving") or a
            Workflow Transition id (e.g. "18er4fgm6n").

    Returns:
        list[str]: Sales Order fieldnames (e.g. ["custom_engraving_start"]).
    """
    if not action:
        return []

    action = str(action).strip()
    if not action:
        return []

    mapping_name = _find_mapping(action)
    if not mapping_name:
        return []

    rows = frappe.db.sql(
        """
        SELECT date_field
        FROM `tabWorkflow Date Field Item`
        WHERE parent = %s
        ORDER BY idx
        """,
        mapping_name,
        as_dict=True,
    )

    return [_to_fieldname(r.date_field) for r in rows if r.date_field]


def _to_fieldname(value):
    """Strip the doctype prefix from a Custom Field link value.

    Link values are stored as "<doctype>-<fieldname>"
    (e.g. "Sales Order-custom_engraving_start").
    """
    if not value:
        return value
    if "-" in value:
        _dt, _sep, fieldname = value.partition("-")
        if fieldname:
            return fieldname
    return value


def _find_mapping(action):
    """Resolve a mapping record name from an action name or transition id."""
    # Direct hit on the readable action name.
    name = frappe.db.get_value(
        MAPPING_DOCTYPE, {"action": action}, "name", order_by=None
    )
    if name:
        return name

    # Legacy fallback: the transition id used to be the key. Only the sites
    # that still carry the older DocType definition have the `workflow_action`
    # column, so check the schema before querying. Without this guard an
    # action that has no mapping record (e.g. "Hold by Customer", "Open",
    # "Reject") raises "Unknown column 'workflow_action' in 'WHERE'" and
    # writes an Error Log row on every transition.
    if not _has_legacy_workflow_action_column():
        return None

    return frappe.db.get_value(
        MAPPING_DOCTYPE, {"workflow_action": action}, "name", order_by=None
    )


def _has_legacy_workflow_action_column() -> bool:
    """True if this site's Workflow Date Field Mapping still has the legacy column.

    Only sites that still carry the older DocType definition have it; querying
    it on a site without the column raises
    "Unknown column 'workflow_action' in 'WHERE'".
    """
    try:
        return bool(frappe.db.has_column(MAPPING_DOCTYPE, "workflow_action"))
    except Exception:
        return False


def get_action_date_map():
    """Return the whole mapping as ``{action_name: [fieldnames]}``."""
    result = {}

    parents = frappe.get_all(
        MAPPING_DOCTYPE,
        fields=["name", "action"],
    )

    for parent in parents:
        label = parent.get("action")
        if not label:
            continue

        rows = frappe.db.sql(
            """
            SELECT date_field
            FROM `tabWorkflow Date Field Item`
            WHERE parent = %s
            ORDER BY idx
            """,
            parent.name,
            as_dict=True,
        )
        fields = [_to_fieldname(r.date_field) for r in rows if r.date_field]
        if fields:
            result[label] = fields

    return result


@frappe.whitelist()
def get_workflow_field_map():
    """Whitelisted endpoint for the Desk client script.

    Returns a mapping of ``{action_name: [date_field, ...]}`` so the Desk can
    stamp the exact same fields the Scan app stamps.
    """
    return get_action_date_map()


@frappe.whitelist()
def get_workflow_actions():
    """Return the workflow action names available on the Sales Order workflow."""
    workflow = frappe.db.get_value(
        "Workflow", {"document_type": SALES_ORDER, "is_active": 1}, "name"
    )
    if not workflow:
        return []

    transitions = frappe.get_all(
        "Workflow Transition",
        filters={"parent": workflow, "parenttype": "Workflow"},
        fields=["action"],
    )

    return sorted({t.action for t in transitions if t.action})
