"""Keep the Patch Log intact, even if somebody clears it.

WHY THIS EXISTS
---------------
`tabPatch Log` looks like a log - a table full of patch names and
timestamps - but it is NOT audit noise. It is the record of which patches
have already been applied to this site. Frappe decides what to run with
(`frappe/modules/patch_handler.py`):

    executed = set(frappe.get_all("Patch Log", filters={"skipped": 0}, ...))
    ...
    for patch in patches:
        if patch and (patch not in executed):
            run_patch(patch)

and `run_single()` -> `executed()` repeats the same check. So an EMPTY
Patch Log means every patch in every installed app is "pending" again: on
this bench that is 1047 patches on production, including ones that drop
indexes, delete doctypes and move data. One `bench migrate` - or one
`bench run-tests`, which also migrates on this bench - would re-run them
all.

The Patch Log was cleared on 2026-12-13 as part of a log cleanup. This
hook puts it back automatically, BEFORE the patch runner gets a chance to
look at it, so any later migrate behaves exactly as it did before.

THE BACKUP
----------
One file per site, on disk:

    /home/mitesh/frappe-bench-v16/backups/patch_log/<site>_patch_log.json

It holds the list of patch identifiers that had been applied. If the file
is missing this hook does nothing and the site behaves normally (a
populated Patch Log means there is nothing to restore).

WHAT IT DOES NOT DO
-------------------
It does not undo anything, and it does not invent history. It only puts
back entries that were in the backup and are missing now.
"""

import json
import os

import frappe

BACKUP_DIR = "/home/mitesh/frappe-bench-v16/backups/patch_log"


def backup_path(site: str | None = None) -> str:
	site = site or frappe.local.site
	return os.path.join(BACKUP_DIR, f"{site}_patch_log.json")


def write_backup(site: str | None = None) -> tuple[str, int]:
	"""Write this site's Patch Log to disk. Run BEFORE clearing it.

	The backup holds the FULL rows - including the `skipped` flag and the
	original timestamps - so a restore reproduces the site exactly, rather
	than resetting every entry to "now".
	"""
	site = site or frappe.local.site
	rows = frappe.db.sql(
		"SELECT name, patch, creation, modified, modified_by, owner, skipped "
		"FROM `tabPatch Log`",
		as_dict=True,
	)
	os.makedirs(BACKUP_DIR, exist_ok=True)
	path = backup_path(site)
	with open(path, "w") as fh:
		json.dump(rows, fh, indent=1, default=str)
	return path, len(rows)


def _insert_rows(rows: list[dict]):
	"""Insert Patch Log rows verbatim, preserving their original timestamps.

	`frappe.get_doc(...).insert()` would stamp every row with the current
	time, which would make the log lie about when the patches actually ran.
	"""
	for r in rows:
		frappe.db.sql(
			"INSERT INTO `tabPatch Log` "
			"(name, patch, creation, modified, modified_by, owner, skipped) "
			"VALUES (%s, %s, %s, %s, %s, %s, %s)",
			(
				r.get("name"),
				r.get("patch"),
				r.get("creation"),
				r.get("modified"),
				r.get("modified_by"),
				r.get("owner"),
				int(r.get("skipped") or 0),
			),
		)


def restore_if_missing(site: str | None = None):
	"""`before_migrate` hook: put back any Patch Log entries that went missing.

	Restores every backed-up row whose patch is not currently logged - the
	`skipped` flag included, so a patch that was previously skipped stays
	skipped (Frappe retries skipped patches on every migrate by design, and
	that behaviour must not change).
	"""
	site = site or frappe.local.site
	path = backup_path(site)
	if not os.path.exists(path):
		return

	try:
		with open(path) as fh:
			rows = json.load(fh)
	except Exception:
		return
	if not rows:
		return

	# a plain list of patch names is the older backup format - accept it
	if isinstance(rows[0], str):
		rows = [{"patch": p, "skipped": 0} for p in rows]

	# Match on the row's `name` (the primary key), NOT on the patch string.
	# The Patch Log legitimately contains the same patch string more than once
	# (128 such rows on the test site), so a name-based match can tell "this
	# exact row is missing" from "this patch has been run at some point".
	logged_names = set(frappe.get_all("Patch Log", pluck="name"))
	logged_patches = set(frappe.get_all("Patch Log", pluck="patch"))

	missing = []
	for r in rows:
		name = r.get("name")
		patch = r.get("patch")
		if not patch:
			continue
		if name and name in logged_names:
			continue
		# no name in the backup (older backup format): fall back to the patch
		if not name and patch in logged_patches:
			continue
		missing.append(r)
	if not missing:
		return

	_insert_rows(missing)
	frappe.db.commit()
	print(
		f"patch_log_guard: restored {len(missing)} Patch Log entr(ies) for {site} "
		f"from {path}"
	)
