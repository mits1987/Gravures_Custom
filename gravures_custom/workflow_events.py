# Copyright (c) 2024, Kreativ Gravures and contributors
# For license information, please see license.txt

"""Server-side workflow date stamping for Sales Orders.

Frappe's ``apply_workflow`` always ends in ``doc.save()``, so a document event
fires for *every* path that advances the workflow - the Desk action button and
the Scan App alike.  Stamping the date fields here means there is exactly one
implementation instead of one in the Desk client script and another in the
scan app.

Which date fields belong to which action is read from the
``Workflow Date Field Mapping`` DocType so it can be maintained from the Desk
without a deploy.  A built-in fallback covers the common actions if that
DocType has no record yet.
"""

import frappe
from frappe.utils import now_datetime

SALES_ORDER = "Sales Order"

# Fallback used only when no mapping record exists for an action.
#
# Fabrication end is stamped natively by Frappe: the "Fabrication Complete"
# Workflow Document State carries update_field = custom_fabrication_end with
# update_value = frappe.utils.now_datetime().date(). Native runs inside
# run_workflow_transition() *before* doc.save(), so it wins; this hook only
# fills fields that are still empty and therefore acts as the failure-recovery
# path if the native config is ever removed or broken.
DEFAULT_ACTION_DATE_FIELDS = {
    # "Roll Processing" is the old name of the action that enters
    # "Fabrication In Process"; kept so older sites still resolve.
    "Roll Processing": ["custom_fabrication_start"],
    "Release Fabrication": ["custom_fabrication_start"],
    "Fabrication Completed": ["custom_fabrication_end"],
    "Send for Engraving": ["custom_engraving_start"],
    "Send for Proofing": ["custom_proofing_start", "custom_engraving_end"],
    "Send for Billing": ["custom_proofing_end"],
}


def stamp_workflow_date_fields(doc, method=None):
    """Stamp Sales Order date fields when the workflow state advances.

    Args:
        doc: The Sales Order being saved.
        method: Hook method name (unused).
    """
    if doc.doctype != SALES_ORDER:
        return

    previous = doc.get_doc_before_save()
    if not previous:
        return

    old_state = previous.get("workflow_state")
    new_state = doc.get("workflow_state")

    # Only react to an actual workflow advance.
    if not old_state or not new_state or old_state == new_state:
        return

    action = _resolve_action(doc.doctype, old_state, new_state)
    if not action:
        return

    fields = _get_date_fields(action)
    if not fields:
        return

    # Only fill fields that are still empty, so a value is never overwritten.
    values = {}
    for fieldname in fields:
        if not doc.get(fieldname):
            values[fieldname] = now_datetime()

    if not values:
        return

    # db.set_value bypasses submit/field-level validation, which is required
    # because most of these fields are not allow_on_submit.
    frappe.db.set_value(SALES_ORDER, doc.name, values)
    doc.update(values)


def _resolve_action(doctype, old_state, new_state):
    """Return the workflow action that moves a doc from old_state to new_state."""
    workflow = frappe.db.get_value(
        "Workflow", {"document_type": doctype, "is_active": 1}, "name"
    )
    if not workflow:
        return None

    rows = frappe.get_all(
        "Workflow Transition",
        filters={
            "parent": workflow,
            "parenttype": "Workflow",
            "state": old_state,
            "next_state": new_state,
        },
        fields=["action"],
    )

    actions = {r.action for r in rows if r.action}
    if not actions:
        return None

    # Several transitions can share the same state pair; they always belong to
    # the same action, so any of them is fine.
    return actions.pop()


def _get_date_fields(action):
    """Return the Sales Order date fields configured for a workflow action."""
    try:
        from gravures_custom.api.workflow_mapping import get_action_date_fields

        fields = get_action_date_fields(action)
    except Exception:
        frappe.log_error(
            title="Workflow date field mapping lookup failed",
            message=frappe.get_traceback(),
        )
        fields = []

    if fields:
        return fields

    return DEFAULT_ACTION_DATE_FIELDS.get(action, [])
