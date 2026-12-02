"""Safety gate for the Gravures Copilot tool layer.

The rules live here, not in a prompt. Every whitelisted tool is wrapped in
``@guarded``; every artifact write goes through ``create_if_absent``.

See ``docs/SAFETY.md`` for the policy this file enforces.

Design notes
------------
* ``copilot_enabled`` is read from ``site_config.json``, so the gate works
  before any Copilot doctype has been created by ``bench migrate``.
* The default is **off**. A site with no config raises on every tool call.
* ``create_if_absent`` can only insert. There is deliberately no update,
  delete, submit or cancel helper in this module, and none should be added.
"""

from __future__ import annotations

import functools
import json
import time

import frappe

# --------------------------------------------------------------------------- #
# Constants
# --------------------------------------------------------------------------- #

#: The only doctypes the copilot may ever create documents in.
ARTIFACT_DOCTYPES = frozenset(
    {
        "Report",
        "Dashboard Chart",
        "Number Card",
        "Dashboard",
        "Workspace",
        "Custom Field",
        "Property Setter",
        "Client Script",
        "Server Script",
    }
)

#: Doctypes that carry business transactions. Read-only, forever.
#: Documentation plus a second line of defence — the allowlist above is primary.
TRANSACTIONAL_DOCTYPES = frozenset(
    {
        "Sales Order",
        "Sales Order Item",
        "Quotation",
        "Quotation Item",
        "Sales Invoice",
        "Sales Invoice Item",
        "Purchase Order",
        "Purchase Order Item",
        "Purchase Invoice",
        "Purchase Receipt",
        "Delivery Note",
        "Delivery Note Item",
        "Stock Entry",
        "Stock Ledger Entry",
        "GL Entry",
        "Journal Entry",
        "Payment Entry",
        "Payment Ledger Entry",
        "Job Card",
        "Work Order",
        "BOM",
        "Subcontracting Order",
        "Subcontracting Receipt",
        "Subcontracting Inward Order",
        "Asset",
        "Asset Movement",
        "Serial and Batch Bundle",
        "Rejection Entry",
        "Graphics Work",
    }
)

#: Server Script types the copilot may create. ``Permission Query`` and other
#: security-sensitive types are refused — they can silently widen data access.
SERVER_SCRIPT_TYPES = frozenset({"DocType Event", "Scheduler Event", "API"})

CONF_ENABLED = "copilot_enabled"
CONF_ALLOWED_SITES = "copilot_allowed_sites"
CONF_FIXTURE_WRITE = "copilot_allow_fixture_write"
CONF_TEST_DATA = "copilot_allow_test_data"

LOG_NAME = "copilot"


class CopilotDenied(frappe.PermissionError):
	"""Raised when a tool call violates docs/SAFETY.md."""


# --------------------------------------------------------------------------- #
# Config helpers
# --------------------------------------------------------------------------- #


def _truthy(value) -> bool:
	"""``set-config`` stores strings, so ``bool("0")`` would be wrong."""
	if isinstance(value, bool):
		return value
	if value is None:
		return False
	if isinstance(value, (int, float)):
		return value != 0
	return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _allowed_sites() -> list[str]:
	raw = frappe.conf.get(CONF_ALLOWED_SITES)
	if not raw:
		return []
	if isinstance(raw, (list, tuple)):
		return [str(s).strip() for s in raw if str(s).strip()]
	text = str(raw).strip()
	if text.startswith("["):
		try:
			return [str(s).strip() for s in json.loads(text)]
		except (ValueError, TypeError):
			pass
	return [s.strip() for s in text.split(",") if s.strip()]


def is_enabled() -> bool:
	return _truthy(frappe.conf.get(CONF_ENABLED))


def assert_enabled() -> None:
	"""Gate every tool call. Raises unless the site opted in explicitly."""
	if not is_enabled():
		raise CopilotDenied(
			frappe._(
				"Copilot is not enabled on this site. Run "
				"`bench --site {0} set-config {1} 1` to enable it."
			).format(frappe.local.site, CONF_ENABLED)
		)

	allowed = _allowed_sites()
	if allowed and frappe.local.site not in allowed:
		raise CopilotDenied(
			frappe._("Copilot is not permitted on site {0}. Allowed: {1}").format(
				frappe.local.site, ", ".join(allowed)
			)
		)


def assert_fixture_write_allowed() -> None:
	if not _truthy(frappe.conf.get(CONF_FIXTURE_WRITE)):
		raise CopilotDenied(
			frappe._(
				"Fixture writes are disabled. Set `{0}` on a staging site only."
			).format(CONF_FIXTURE_WRITE)
		)


def assert_test_data_allowed() -> None:
	if not _truthy(frappe.conf.get(CONF_TEST_DATA)):
		raise CopilotDenied(
			frappe._("Test data creation is disabled. Set `{0}` to allow it.").format(
				CONF_TEST_DATA
			)
		)


# --------------------------------------------------------------------------- #
# Write guards
# --------------------------------------------------------------------------- #


def assert_artifact_doctype(doctype: str) -> None:
	"""Refuse anything that is not an explicitly allowed, non-transactional doctype."""
	if doctype in TRANSACTIONAL_DOCTYPES:
		raise CopilotDenied(
			frappe._("Refusing to write to transactional doctype {0}.").format(doctype)
		)
	if doctype not in ARTIFACT_DOCTYPES:
		raise CopilotDenied(
			frappe._(
				"{0} is not in the artifact allowlist. Allowed: {1}"
			).format(doctype, ", ".join(sorted(ARTIFACT_DOCTYPES)))
		)


def assert_script_type(script_type: str) -> None:
	if script_type not in SERVER_SCRIPT_TYPES:
		raise CopilotDenied(
			frappe._("Server Script type {0} is not allowed. Allowed: {1}").format(
				script_type, ", ".join(sorted(SERVER_SCRIPT_TYPES))
			)
		)


def _identity(doctype: str, values: dict) -> dict:
	"""Return the filter that identifies an existing record of this doctype."""
	if doctype == "Custom Field":
		return {"dt": values.get("dt"), "fieldname": values.get("fieldname")}
	if doctype == "Property Setter":
		return {
			"doc_type": values.get("doc_type"),
			"field_name": values.get("field_name"),
			"property": values.get("property"),
		}
	if doctype == "Report":
		return {"name": values.get("report_name")}
	if doctype == "Dashboard Chart":
		return {"name": values.get("chart_name")}
	if doctype == "Number Card":
		return {"name": values.get("label")}
	if doctype == "Dashboard":
		return {"name": values.get("dashboard_name")}
	if doctype == "Workspace":
		return {"name": values.get("label") or values.get("name")}
	if doctype == "Client Script":
		return {"name": values.get("name")}
	if doctype == "Server Script":
		return {"name": values.get("name") or values.get("script_name")}
	return {k: v for k, v in values.items() if k in ("name",)}


def assert_absent(doctype: str, values: dict) -> None:
	"""C2: never overwrite. If it exists, the agent must propose a change instead."""
	identity = _identity(doctype, values)
	if not identity or not all(v not in (None, "") for v in identity.values()):
		raise CopilotDenied(
			frappe._(
				"Cannot verify that this {0} is new: identity key is incomplete ({1})."
			).format(doctype, identity)
		)
	existing = frappe.db.exists(doctype, identity)
	if existing:
		raise CopilotDenied(
			frappe._(
				"{0} {1} already exists. The copilot never modifies existing records — "
				"propose a new name or a PR diff instead."
			).format(doctype, existing)
		)


def create_if_absent(doctype: str, values: dict, dry_run: int = 1) -> dict:
	"""The only write path in the copilot.

	Creates a *new* document in an allowlisted doctype, or returns the payload it
	would create when ``dry_run`` is truthy (the default).
	"""
	assert_artifact_doctype(doctype)
	assert_absent(doctype, values)

	if _truthy(dry_run):
		return {
			"dry_run": True,
			"doctype": doctype,
			"values": values,
			"note": "Nothing was written. Pass dry_run=0 to create this record.",
		}

	doc = frappe.get_doc({"doctype": doctype, **values})
	doc.insert()
	return {
		"dry_run": False,
		"doctype": doctype,
		"name": doc.name,
		"url": f"/app/{frappe.scrub(doctype).replace('_', '-')}/{doc.name}",
	}


# --------------------------------------------------------------------------- #
# Logging + decorator
# --------------------------------------------------------------------------- #


def _log(tool: str, outcome: str, ms: int, detail: str = "") -> None:
	"""Best-effort audit line. Must never raise."""
	try:
		logger = frappe.logger(LOG_NAME, allow_site=True)
		logger.info(
			f"{tool} | user={frappe.session.user} | site={frappe.local.site} "
			f"| ms={ms} | {outcome}{(' | ' + detail) if detail else ''}"
		)
	except Exception:  # noqa: BLE001 - audit must never break a tool call
		pass


def guarded(fn):
	"""Gate a tool: assert the site opted in, then log duration and outcome.

	Apply *below* ``@frappe.whitelist`` so the framework registers the wrapper::

		@frappe.whitelist(methods=["GET"])
		@guarded
		def describe_doctype(doctype: str): ...
	"""

	@functools.wraps(fn)
	def wrapper(*args, **kwargs):
		assert_enabled()
		start = time.monotonic()
		try:
			result = fn(*args, **kwargs)
		except CopilotDenied:
			_log(fn.__name__, "denied", int((time.monotonic() - start) * 1000))
			raise
		except Exception as exc:
			_log(
				fn.__name__,
				"error",
				int((time.monotonic() - start) * 1000),
				type(exc).__name__,
			)
			raise
		_log(fn.__name__, "ok", int((time.monotonic() - start) * 1000))
		return result

	return wrapper
