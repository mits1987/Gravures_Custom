"""Configuration helpers for the KG bridge (source site -> target site).

The bridge is driven by the ``KG Bridge Settings`` single doctype.  A site is
only allowed to *push* when ``enabled`` is set and ``source_site`` matches the
current site, which keeps production inert until it is explicitly switched on.
A site only *accepts* inbound payloads when ``accept_inbound`` is set.
"""

import datetime

import frappe

from datetime import date

DEFAULT_JOBTYPES = ("CFAB", "CSUP", "CFOC")
DEFAULT_SYNC_FROM_DATE = date(2026, 11, 15)

# The bridge only ever touches these doctypes.  Anything else - in particular
# Payment Entry, Payment Entry Reference, Mode of Payment, Bank Account,
# Delivery Note, Journal Entry and every other accounting document - is
# explicitly out of scope and can never be synced to the target site.
ALLOWED_DOCTYPES = (
	"Customer",
	"Address",
	"Item",
	"Drawing Details",
	"Sales Order",
	"Sales Invoice",
)

# Documents that must never be pushed to the target site.
FORBIDDEN_DOCTYPES = (
	"Payment Entry",
	"Payment Entry Reference",
	"Mode of Payment",
	"Bank Account",
	"Journal Entry",
	"Delivery Note",
	"Purchase Invoice",
	"Purchase Receipt",
	"Expense Claim",
)


def assert_syncable(doctype):
	"""Guard: refuse to build a payload for a doctype outside the whitelist."""
	if doctype in FORBIDDEN_DOCTYPES:
		raise frappe.ValidationError(f"{doctype} must never be synced by the KG Bridge")
	if doctype not in ALLOWED_DOCTYPES:
		raise frappe.ValidationError(f"{doctype} is not a KG Bridge doctype")
	return True


def get_settings():
	"""Return the ``KG Bridge Settings`` single document or ``None``."""
	try:
		return frappe.get_cached_doc("KG Bridge Settings")
	except Exception:
		return None


def get_sync_from_date():
	"""Sales Orders dated before this date are never bridged or invoiced.

	The date is compared against the Sales Order ``transaction_date`` so that a
	late closing of an old order can never flood the target with historic
	invoices.
	"""
	settings = get_settings()
	value = settings.get("sync_from_date") if settings else None
	if not value:
		return DEFAULT_SYNC_FROM_DATE
	if isinstance(value, str):
		try:
			value = frappe.utils.getdate(value)
		except Exception:
			return DEFAULT_SYNC_FROM_DATE
	if isinstance(value, datetime.datetime):
		value = value.date()
	return value


def is_within_sync_window(transaction_date):
	"""True when the given Sales Order date may be bridged to the target."""
	cutoff = get_sync_from_date()
	if not transaction_date:
		return False
	if isinstance(transaction_date, str):
		transaction_date = frappe.utils.getdate(transaction_date)
	if isinstance(transaction_date, datetime.datetime):
		transaction_date = transaction_date.date()
	return transaction_date >= cutoff


def get_jobtypes():
	"""Sales Order job types that trigger invoice creation on the target."""
	settings = get_settings()
	raw = (settings.jobtypes if settings else "") or ""
	values = [part.strip() for part in raw.replace("\n", ",").split(",") if part.strip()]
	return tuple(values) or DEFAULT_JOBTYPES


def get_zero_tax_template():
	"""The Item Tax Template the target pins on every Sales Order row.

	An Item's own tax template decides whether a Sales Order row is taxed:
	ERPNext derives the row template from the Item when the row does not
	carry one, and the row's template is what the tax amounts are built
	from.  Pinning the template on the row therefore makes the target's
	0% invoice a property of the bridge instead of a property of the item
	master, so the item master is free to be identical on both sites.
	"""
	settings = get_settings()
	return ((settings.target_zero_tax_template if settings else "") or "").strip()


def get_pinned_tax_items():
	"""Items whose tax template on the target is never overwritten.

	The target's 0% configuration is deliberate: some items on the target
	carry a nil-rated template that the source charges GST on.  Pinning
	those items keeps that configuration while the rest of the item master
	follows the source.
	"""
	settings = get_settings()
	raw = (settings.target_pinned_tax_items if settings else "") or ""
	values = [part.strip() for part in raw.replace("\n", ",").split(",") if part.strip()]
	return tuple(values)


def get_invoice_naming_series():
	"""The naming series the target uses for the invoices raised by the bridge.

	The bridge invoices get a series of their own (``C.ABBR./.FYC./.#`` ->
	``CKG/2627/1``) so that they can never be mistaken for one of the site's
	own invoices (``KG/2627/1``) and so that the job type they belong to is
	visible in the name.  The ``FYC`` part is the financial year of the
	document, so the series rolls over on its own.  An empty setting falls
	back to the site's default series.
	"""
	settings = get_settings()
	return ((settings.target_invoice_naming_series if settings else "") or "").strip()


def is_active_source():
	"""True only on the site that is explicitly configured as the bridge source."""
	if not getattr(frappe.local, "site", None):
		return False
	settings = get_settings()
	if not settings or not settings.enabled:
		return False
	source = (settings.source_site or "").strip()
	if not source:
		return False
	return source == frappe.local.site


def is_active_target():
	"""True on a site that is willing to accept inbound bridge payloads."""
	if not getattr(frappe.local, "site", None):
		return False
	settings = get_settings()
	if not settings or not settings.accept_inbound:
		return False
	return True


def flag(settings, name, default=False):
	"""Read a checkbox from the settings doc with a safe fallback."""
	if not settings:
		return default
	value = settings.get(name)
	if value is None:
		return default
	return bool(value)


def get_secret(settings, fieldname):
	"""Read a Password field in plaintext.

	``doc.get(fieldname)`` returns the masked value ("********") for Password
	fields, so the decrypted value has to be requested explicitly.  Comparing
	masked values would make every password check pass.
	"""
	if not settings:
		return ""
	try:
		value = settings.get_password(fieldname)
	except Exception:
		value = None
	if not value:
		value = settings.get(fieldname) or ""
	value = (value or "").strip()
	if set(value) == {"*"}:
		return ""
	return value
