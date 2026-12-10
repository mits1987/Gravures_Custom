"""Grant Accounts roles access to the ERPNext bank-statement import doctypes.

Why this exists
---------------
Upstream ERPNext v16 ships `Bank Statement Import Log` and `Bank Statement Import`
with a single permission row: `System Manager`. The new Banking SPA
(`/statement-importer`, `/banking`) creates a `Bank Statement Import Log` for every
CSV/XLSX/PDF statement upload, so an ordinary accountant can never use it.

The failure is at the very first step of the upload, not at the import itself:

    frappe/handler.py :: upload_file()
        -> check_write_permission("Bank Statement Import Log", "new-bank-statement-import-log-...")
        -> frappe.new_doc(doctype).check_permission("write")   # <-- PermissionError

Everything else the flow touches is already permitted for Accounts Manager
(`Bank Account`, `Bank Transaction`, `File`, `Company`, `Account`), so the import
log is the single missing link.

How it is implemented
---------------------
Permissions are written with `Custom DocPerm`, not by editing the standard
`DocPerm` rows:

  * `bench migrate` re-imports every DocType JSON (`frappe.model.sync.sync_all`),
    which deletes and re-inserts the DocType record and therefore resets the
    standard `permissions` child table back to the JSON. A direct DocPerm edit
    would be wiped on the next migrate.
  * `Custom DocPerm.parent` is a `Data` field (not a Link), so the rows are not
    cascade-deleted when the DocType record is re-created. Verified on this
    bench: Custom DocPerm rows created on 2026-11-19 survived the 2026-12-03
    migrate untouched.
  * `frappe.model.meta.Meta.set_custom_permissions()` replaces the whole
    permission set for a doctype as soon as *any* Custom DocPerm row exists for
    it. So we must first copy the standard rows over, otherwise the roles that
    already had access (System Manager) would silently lose it.

`frappe.permissions.setup_custom_perms()` does exactly that copy and is a no-op
when Custom DocPerm rows already exist, which makes this patch idempotent.
"""

import frappe

# Doctypes that make up the bank statement import flow.
#   Bank Statement Import Log -> used by the Banking SPA (CSV / XLSX / PDF)
#   Bank Statement Import     -> legacy importer, still linked from the Accounting workspace
IMPORT_DOCTYPES = ("Bank Statement Import Log", "Bank Statement Import")

# Roles that reconcile the bank ledger. They already hold full CRUD on
# `Bank Account`, `Bank Transaction` and `Account`, so the import log must
# grant the same level of access for the flow to be usable end to end.
ACCOUNTS_ROLES = ("Accounts Manager", "Accounts User")

# Mirrors the upstream `System Manager` permission row on these doctypes.
ACCOUNTS_PERMS = {
	"select": 1,
	"read": 1,
	"write": 1,
	"create": 1,
	"delete": 1,
	"report": 1,
	"export": 1,
	"print": 1,
	"email": 1,
	"share": 1,
}


def _ensure_custom_perms_exist(doctype):
	"""Copy the standard DocPerm rows to Custom DocPerm the first time we touch a doctype.

	Frappe replaces a doctype's entire permission set with its Custom DocPerm
	rows as soon as one exists, so the standard rows have to be carried over or
	existing roles (System Manager) would lose access.
	"""
	if frappe.db.exists("Custom DocPerm", {"parent": doctype}):
		return False

	from frappe.permissions import setup_custom_perms

	setup_custom_perms(doctype)
	return True


def _grant(doctype, role):
	"""Ensure `role` has `ACCOUNTS_PERMS` on `doctype` via Custom DocPerm."""
	existing = frappe.db.get_value(
		"Custom DocPerm", {"parent": doctype, "role": role, "permlevel": 0}, "name"
	)

	if existing:
		row = frappe.get_doc("Custom DocPerm", existing)
		changed = False
		for ptype, value in ACCOUNTS_PERMS.items():
			if not row.get(ptype):
				row.set(ptype, value)
				changed = True
		if changed:
			row.save(ignore_permissions=True)
		return changed

	row = frappe.new_doc("Custom DocPerm")
	row.update(
		{
			"parent": doctype,
			"parenttype": "DocType",
			"parentfield": "permissions",
			"role": role,
			"permlevel": 0,
			"if_owner": 0,
		}
	)
	for ptype, value in ACCOUNTS_PERMS.items():
		row.set(ptype, value)
	row.insert(ignore_permissions=True)
	return True


def ensure():
	"""Grant the Accounts roles access to the bank statement import doctypes.

	Runs on every migrate so a wiped/reset permission set heals itself instead
	of surfacing as "Not permitted" in production.
	"""
	granted = []
	copied = []

	for doctype in IMPORT_DOCTYPES:
		if not frappe.db.exists("DocType", doctype):
			continue

		if _ensure_custom_perms_exist(doctype):
			copied.append(doctype)

		for role in ACCOUNTS_ROLES:
			if not frappe.db.exists("Role", role):
				continue
			if _grant(doctype, role):
				granted.append(f"{role}/{doctype}")

		frappe.clear_cache(doctype=doctype)

	if granted:
		frappe.db.commit()
		frappe.logger().info(
			"ensure_bank_statement_import_perms: granted %d perm(s): %s",
			len(granted),
			", ".join(granted),
		)

	return {
		"granted": granted,
		"copied_standard_perms": copied,
	}
