"""Google Drive offsite backup retention.

kreativ316 keeps its offsite backups in its own Drive folder
(`ERPDaily_Backup_kreativ316`), separate from kreativ216's
(`ERPDaily_Backup`), so the two sites' backup files never sit in the same
folder.

The Google Apps Script that prunes old backups
(`ERPNEXT162_Delete_Old_backups`) only knows the folder it was written
for.  It cannot be edited from this bench either: the stored OAuth token
carries the `drive` scope only, not `drive.scripts`, so the Apps Script
API answers `403 ACCESS_TOKEN_SCOPE_INSUFFICIENT` and Drive refuses to
write the project.  Left alone, 316's backups would pile up forever.

This job does for this site's folder exactly what the script does for the
folder the script knows:

  * a file is trashed when its last update is older than RETENTION_DAYS
    days,
  * the cut-off is the same absolute `now - N * 24h` comparison the Apps
    Script makes (`new Date() - fileDate > retention * 24 * 60 * 60 *
    1000`), so both folders keep the same nine days of history.

Folders the Apps Script already prunes are left alone - see
APPS_SCRIPT_FOLDERS - so production's retention stays with the script
that has always owned it and this job can never touch production's
backups.
"""

from datetime import datetime, timedelta, timezone

import frappe

# Nine days, matching the Apps Script's `retention: 09`.
RETENTION_DAYS = 9

# Drive folder ids whose retention is owned by the external Apps Script.
APPS_SCRIPT_FOLDERS = {
	"17774CkrZ03B3e2LLZuLxl1VRFZr2JWTh",  # ERPDaily_Backup (kreativ216)
}


def parse_drive_time(value: str) -> datetime | None:
	"""Parse a Drive RFC3339 timestamp (`2026-12-14T04:45:13.123Z`) into an
	aware UTC datetime."""
	if not value:
		return None
	try:
		return datetime.fromisoformat(value.replace("Z", "+00:00"))
	except ValueError:
		return None


def select_expired(files: list[dict], cutoff: datetime) -> list[dict]:
	"""Pure: the files whose last update is older than `cutoff`.

	`files` are Drive file resources with at least `id`, `name` and
	`modifiedTime`.  A file without a parsable timestamp is kept - the
	script would treat an unparsable date as "not old", and so do we.
	"""
	expired = []
	for f in files:
		modified = parse_drive_time(f.get("modifiedTime"))
		if modified is None:
			continue
		if modified < cutoff:
			expired.append(f)
	return expired


def list_folder_files(drive, folder_id: str) -> list[dict]:
	"""Every live file directly inside `folder_id`."""
	files = []
	page_token = None
	while True:
		response = drive.files().list(
			q=f"'{folder_id}' in parents and trashed=false",
			fields="nextPageToken,files(id,name,size,modifiedTime)",
			pageSize=1000,
			pageToken=page_token,
		).execute()
		files.extend(response.get("files", []))
		page_token = response.get("nextPageToken")
		if not page_token:
			return files


def prune_old_backups(dry_run: bool = False) -> dict:
	"""Trash this site's offsite backups that are older than the retention
	window.  Scheduled daily by `scheduler_events` in hooks.py."""
	settings = frappe.db.get_singles_dict("Google Drive", cast=True)
	folder_id = settings.get("backup_folder_id")
	folder_name = settings.get("backup_folder_name")

	if not settings.get("enable") or not folder_id:
		return {"skipped": "Google Drive backup is not enabled on this site"}

	if folder_id in APPS_SCRIPT_FOLDERS:
		return {"skipped": f"folder {folder_name} is pruned by the Apps Script"}

	from offsite_backups.offsite_backups.doctype.google_drive.google_drive import (
		get_google_drive_object,
	)

	drive, _account = get_google_drive_object()
	files = list_folder_files(drive, folder_id)
	cutoff = datetime.now(timezone.utc) - timedelta(days=RETENTION_DAYS)
	expired = select_expired(files, cutoff)

	trashed = []
	for f in expired:
		if not dry_run:
			drive.files().update(fileId=f["id"], body={"trashed": True}).execute()
		trashed.append(f.get("name"))

	if trashed and not dry_run:
		frappe.logger().info(
			f"drive_backup_retention: trashed {len(trashed)} file(s) older than "
			f"{RETENTION_DAYS} days in {folder_name}: {', '.join(trashed)}"
		)

	return {
		"folder": folder_name,
		"folder_id": folder_id,
		"retention_days": RETENTION_DAYS,
		"files_in_folder": len(files),
		"trashed": trashed,
		"dry_run": dry_run,
	}
