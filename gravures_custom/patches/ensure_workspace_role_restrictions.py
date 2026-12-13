"""Apply the site's role-based workspace restrictions.

Why this exists
---------------
Every workspace in Frappe v16 is `public = 1` with an empty `roles` child
table unless somebody restricts it. An empty `roles` means "visible to every
signed-in user":

    frappe/desk/desktop.py :: Workspace.is_permitted()
        allowed = [d.role for d in self.doc.roles]
        if not allowed:
            return True

So the shop floor sees Accounting, Selling, Stock, System, Projects, Website
and the whole ERPNext administration surface, and the only thing separating
the departments is the doctype permissions underneath. That is a lot of
surface for a shop user who should only see their own module.

This patch writes the `roles` child row for each workspace, so the
restriction is enforced by the desk itself.

Two kinds of workspace are covered:

* the 22 upstream workspaces, whose roles are recovered from the 2026-12-11
  pre-cleanup backup (see below);
* the 10 custom shop-floor workspaces (Engraving, Proofing, Copper Cutting,
  ...), which have no app JSON and therefore nothing else to keep the three
  sites in step. They are listed with the role list production has been
  running since 2026-12-05, so `kreativ216`, `kreativ316` and `krunal_test`
  cannot drift apart again.

Where the mapping comes from
----------------------------
It is the configuration that was live on `kreativ316` before the 2026-12-11
developer-mode workspace export polluted the app source (see
`feedback-workspace-export-pollutes-upstream`). It was recovered from the
pre-cleanup 316 database backup
(`sites/kreativ316/private/backups/20261212_022357-kreativ316-database.sql.gz`)
and is reproduced here as code, so it is reviewable, diffable and survives a
migrate.

It is a functional-role mapping: each upstream workspace is gated by the
roles that do that job.

    Accounting / Assets / Financial Reports / Invoicing / Payments
        -> Accounts Manager, Accounts User
    Buying -> Purchase Manager, Purchase User, Store Keeper
    CRM    -> Sales Manager, Sales User
    Selling -> Production Manager, Sales Manager, Sales User
    Stock  -> Production Manager, Stock Manager, Store Keeper
    Manufacturing -> Manufacturing Manager, Production Manager
    Quality -> Production Manager, Quality Manager
    Gravures Custom -> Accounts Manager, Production Manager, Sales Manager
        (+ the roles that can actually open something behind it, see below)
    everything else -> System Manager

The "Gravures Custom" exception
--------------------------------
`Gravures Custom` is the only workspace that holds links to `Graphics Work`
and to the five Dispatch reports, and it is the ONLY route to them: the
shop-floor's own workspaces (Engraving, Proofing, Copper Cutting, ...) carry
no links at all.

Restricting it to the management trio alone would remove a capability from
users who demonstrably have it:

    anil@kreativgravures.com   Graphics User   -> read/write on `Graphics Work`
    bhavesh_raval@kreativ.com   Engraving User  -> can run `Dispatch By Custom_Closed`
    bipin@kreativ.com           Engraving User  -> can run `Dispatch By Custom_Closed`
    mohan@kreativ.com           Engraving User  -> can run `Dispatch By Custom_Closed`
    ppandey@kreativ.com         Proofing User   -> can run `Dispatch By Custom_Closed`
    vishnu@erp.com              Graphics / Engraving / Proofing / Manufacturing User

So the shop roles that can already open something behind this workspace are
kept on it: `Graphics User`, `Engraving User`, `Proofing User` and
`Manufacturing User`. The roles whose users cannot open anything behind it
today (`Copper Cutting User`, `Chrome User`, `Fabrication User`,
`Copper Plating User`, `Copper Polish User`) are deliberately NOT added -
they would gain an entry point they do not have now.

How it is implemented
---------------------
The `Has Role` rows are written with direct SQL rather than
`doc.save()`. `Workspace.on_update()` calls `export_workspace()` whenever
`developer_mode` is on, which writes the workspace back into the app source
and dirties an upstream app directory - the exact failure that produced the
2026-12-11 pollution. Direct SQL has no such side effect, and the only
other thing `on_update()` does (`resettle_sidebar_rows` /
`relabel_sidebar_rows`) reacts to changes in `module` / `public` /
`for_user` / `title`, none of which this patch touches.

`modified` is bumped on the workspace. Frappe imports a workspace file only
when the file is newer than the stored document
(`frappe/modules/import_file.py`: `is_db_timestamp_latest`), and the upstream
files carry `"roles": []`. Without the bump, every migrate would import the
file, wipe the restriction and let this patch put it back - correct, but
noisy, and it would briefly expose the workspace between the two steps.
Bumping `modified` makes the upstream file stale, so it is skipped until a
future ERPNext release ships a genuinely newer file; and because this patch
runs at the very END of a migrate (`after_migrate`), the restriction is
re-applied even if such an import did land.
"""

import frappe

# The functional-role mapping. A workspace with a non-empty `roles` list is
# visible only to a user holding one of those roles.
WORKSPACE_ROLE_RESTRICTIONS = {
	# --- Accounts -------------------------------------------------------
	"Accounting": ("Accounts Manager", "Accounts User"),
	"Assets": ("Accounts Manager", "Accounts User"),
	"Financial Reports": ("Accounts Manager", "Accounts User"),
	"Invoicing": ("Accounts Manager", "Accounts User"),
	"Payments": ("Accounts Manager", "Accounts User"),
	# --- Buying ---------------------------------------------------------
	"Buying": ("Purchase Manager", "Purchase User", "Store Keeper"),
	# --- Selling --------------------------------------------------------
	"CRM": ("Sales Manager", "Sales User"),
	"Selling": ("Production Manager", "Sales Manager", "Sales User"),
	# --- Stock ----------------------------------------------------------
	"Stock": ("Production Manager", "Stock Manager", "Store Keeper"),
	# --- Production -----------------------------------------------------
	"Manufacturing": ("Manufacturing Manager", "Production Manager"),
	"Quality": ("Production Manager", "Quality Manager"),
	# --- Kraft / site ----------------------------------------------------
	"Gravures Custom": (
		"Accounts Manager",
		"Production Manager",
		"Sales Manager",
		# roles that can already open something behind this workspace
		"Graphics User",
		"Engraving User",
		"Proofing User",
		"Manufacturing User",
	),
	# --- System administration -------------------------------------------
	"Automation": ("System Manager",),
	"Build": ("System Manager",),
	"ERPNext Settings": ("System Manager",),
	"Email": ("System Manager",),
	"Integrations": ("System Manager",),
	"Printing": ("System Manager",),
	"Projects": ("System Manager",),
	"Support": ("System Manager",),
	"System": ("System Manager",),
	"Website": ("System Manager",),
	# --- Shop floor / custom workspaces ----------------------------------
	# These are custom workspaces (`standard = 0`): they have no app JSON, so
	# a migrate never imports them and nothing else keeps the three sites in
	# step. They are listed here with the role list production has been
	# running, so the sites cannot drift apart again.
	#
	# The pattern is the shop-floor role that owns the module, plus the three
	# back-office roles that need to look into it (Sales User, Accounts User,
	# Manufacturing User). `Subcontracting` is deliberately unrestricted on
	# production, so the empty tuple keeps it that way.
	"Chrome Plating and Polishing": (
		"Chrome User",
		"Sales User",
		"Manufacturing User",
		"Accounts User",
	),
	"Complete Job Status": ("Sales User", "Accounts User", "Manufacturing User"),
	"Copper Cutting": (
		"Copper Cutting User",
		"Sales User",
		"Accounts User",
		"Manufacturing User",
	),
	"Copper Plating": (
		"Copper Plating User",
		"Sales User",
		"Accounts User",
		"Manufacturing User",
	),
	"Copper Polish": (
		"Copper Polishing User",
		"Sales User",
		"Accounts User",
		"Manufacturing User",
	),
	"Engraving": (
		"Engraving User",
		"Sales User",
		"Accounts User",
		"Manufacturing User",
	),
	"Fabrication": (
		"Fabrication User",
		"Sales User",
		"Accounts User",
		"Manufacturing User",
	),
	"Proofing": (
		"Proofing User",
		"Sales User",
		"Accounts User",
		"Manufacturing User",
	),
	"Reports": ("Sales User", "Accounts User", "Manufacturing User"),
	"Subcontracting": (),
}


def _current_roles(workspace):
	return frappe.db.sql(
		"""
		SELECT role FROM `tabHas Role`
		WHERE parenttype = 'Workspace' AND parent = %s AND parentfield = 'roles'
		ORDER BY idx
		""",
		(workspace,),
		pluck=True,
	)


def _set_roles(workspace, roles):
	"""Replace the workspace's `roles` child rows with exactly `roles`."""
	frappe.db.sql(
		"""
		DELETE FROM `tabHas Role`
		WHERE parenttype = 'Workspace' AND parent = %s AND parentfield = 'roles'
		""",
		(workspace,),
	)

	for idx, role in enumerate(roles):
		frappe.db.sql(
			"""
			INSERT INTO `tabHas Role`
				(name, creation, modified, modified_by, owner, docstatus, idx, role,
				 parent, parentfield, parenttype)
			VALUES (%s, NOW(6), NOW(6), 'Administrator', 'Administrator', 0, %s, %s,
				%s, 'roles', 'Workspace')
			""",
			(frappe.generate_hash(length=10), idx + 1, role, workspace),
		)

	# Make the stored document newer than the app's workspace file, so the
	# file is not re-imported over this restriction on the next migrate.
	frappe.db.set_value(
		"Workspace",
		workspace,
		{"modified": frappe.utils.now(), "modified_by": "Administrator"},
		update_modified=False,
	)


def ensure():
	"""Apply the role-based workspace restrictions.

	Runs on every migrate so a restriction wiped by an app-file import heals
	itself instead of silently opening a workspace to the whole company.
	"""
	changed = []
	skipped = []

	for workspace, roles in WORKSPACE_ROLE_RESTRICTIONS.items():
		if not frappe.db.exists("Workspace", workspace):
			skipped.append(f"{workspace} (missing)")
			continue

		# A role that does not exist on this site would hide the workspace
		# from EVERYBODY except a Workspace Manager. Never write one.
		missing = [role for role in roles if not frappe.db.exists("Role", role)]
		if missing:
			skipped.append(f"{workspace} (unknown role: {', '.join(missing)})")
			continue

		current = _current_roles(workspace)
		if sorted(current) == sorted(roles):
			continue

		_set_roles(workspace, roles)
		changed.append(f"{workspace}: {current or '[]'} -> {list(roles)}")

	if changed:
		frappe.db.commit()
		frappe.clear_cache()
		frappe.logger().info(
			"ensure_workspace_role_restrictions: applied %d workspace restriction(s): %s",
			len(changed),
			"; ".join(changed),
		)

	return {
		"changed": changed,
		"skipped": skipped,
	}
