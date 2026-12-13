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
	"""Write this site's Patch Log to disk. Run BEFORE clearing it."""
	site = site or frappe.local.site
	patches = frappe.get_all(
		"Patch Log", filters={"skipped": 0}, pluck="patch", order_by="patch"
	)
	os.makedirs(BACKUP_DIR, exist_ok=True)
	path = backup_path(site)
	with open(path, "w") as fh:
		json.dump(patches, fh, indent=1)
	return path, len(patches)


def restore_if_missing(site: str | None = None):
	"""`before_migrate` hook: put back any Patch Log entries that went missing."""
	site = site or frappe.local.site
	path = backup_path(site)
	if not os.path.exists(path):
		return

	try:
		with open(path) as fh:
			patches = json.load(fh)
	except Exception:
		return
	if not patches:
		return

	logged = set(frappe.get_all("Patch Log", filters={"skipped": 0}, pluck="patch"))
	missing = [p for p in patches if p not in logged]
	if not missing:
		return

	for patch in missing:
		frappe.get_doc({"doctype": "Patch Log", "patch": patch}).insert(
			ignore_permissions=True
		)
	frappe.db.commit()
	print(
		f"patch_log_guard: restored {len(missing)} Patch Log entr(ies) for {site} "
		f"from {path}"
	)
