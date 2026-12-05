"""Replace icon names that do not exist in the v16 icon sprites.

The desk paints a nav icon with ``frappe.utils.icon(name)``::

	<svg class="icon icon-sm"><use href="#icon-<name>"></use></svg>

The browser resolves that ``#icon-<name>`` against **every** symbol in the
document, and the desk loads several sprites at once (``app_include_icons``):

	frappe   lucide/icons.svg        1862 symbols
	frappe   timeless/icons.svg        141 symbols   (the v15 names)
	frappe   espresso/icons.svg       257 symbols   (``es-`` prefix)
	frappe   desktop_icons/alphabets.svg
	frappe   module-icons.svg
	erpnext  pos-icons.svg, module-icons.svg
	hrms     module-icons.svg

A name that is in none of them renders as an **empty SVG** - no error, no
console message, the row simply has no glyph.  That is the bug this patch
fixes.

The names that are still in the sites and that resolve nowhere:

	``share-people``             -> ``users``          (lucide renamed it)
	``album``                    -> ``images``        (lucide renamed it)
	``octicon octicon-calendar`` -> ``calendar``      (old Octicons class style)
	``file-code-2``              -> ``file-code``     (not in this lucide build)
	``fa fa-lock``               -> ``lock``          (FontAwesome class style)
	``fa fa-rocket``             -> ``rocket``        (FontAwesome class style)
	``tree``                     -> ``list-tree``     (ERPNext's own BOM icon)

Why this has to run from ``after_migrate``:

* The **custom** rows (the workspaces and sidebars that carry ``share-people``)
  are not shipped by any app, so a migrate never touches them - they only need
  the one-off fix.
* The **standard** rows are shipped by an app and *are* re-imported by
  ``bench migrate``:

	``frappe``    Build sidebar, item "DocType" -> ``file-code-2``
	``frappe``    Page ``permission-manager``    -> ``fa fa-lock``
	``erpnext``   Page ``bom-browser``           -> ``tree``
	``print_designer``  Page ``print-designer``  -> ``fa fa-rocket``

  Their upstream JSON still holds the old name, so the value has to be
  re-asserted after every migrate.  Writing it with ``frappe.db.set_value``
  also bumps ``modified``, which makes Frappe skip the re-import of an
  already fixed row (``frappe/modules/import_file.py`` ->
  ``is_db_timestamp_latest``).

What is deliberately **not** touched:

* ``DocType.icon`` values like ``fa fa-cog``.  Frappe guards them on purpose -
  ``frappe/public/js/frappe/list/list_view.js`` skips any icon that starts
  with ``fa fa-``, and ``doctype_settings.js`` and ``kanban_page.js`` do the
  same - so they never paint blank.  They are upstream ERPNext/Frappe values
  and they are left exactly as they are.
* ``Workflow State.icon`` (``ok-sign``, ``question-sign``) and ``Page.icon``
  are never handed to ``frappe.utils.icon`` in v16, so they paint nothing
  either way.  ``Page.icon`` is still normalised because the values are
  plainly wrong (a FontAwesome class in a v16 sprite world) and the upstream
  v16 ``permission-manager`` already ships ``lock``.

Nothing is ever deleted here - only the ``icon`` field of an existing row is
rewritten, so every standard sidebar / workspace / icon object stays exactly
where it was.
"""

import logging

import frappe

# the names that are in none of the sprites, and the names that replace them
COMMON_RENAMES = {
	"share-people": "users",
	"album": "images",
	"octicon octicon-calendar": "calendar",
	"file-code-2": "file-code",
}

# ``Page.icon`` is a plain Data field (not an ``Icon`` field), so it never had
# to follow the sprite names - but it held FontAwesome classes from v15.
PAGE_RENAMES = {
	"fa fa-lock": "lock",
	"fa fa-rocket": "rocket",
	"tree": "list-tree",
}

# (doctype, fieldname) -> {old icon name: new icon name}
ICON_RENAMES = {
	("Workspace", "icon"): COMMON_RENAMES,
	("Workspace Sidebar", "header_icon"): COMMON_RENAMES,
	("Sidebar", "header_icon"): COMMON_RENAMES,
	("Custom Sidebar", "header_icon"): COMMON_RENAMES,
	("Sidebar Item", "icon"): COMMON_RENAMES,
	("Workspace Sidebar Item", "icon"): COMMON_RENAMES,
	("Desktop Icon", "icon"): COMMON_RENAMES,
	("Workspace Link", "icon"): COMMON_RENAMES,
	("Workspace Shortcut", "icon"): COMMON_RENAMES,
	("Dock Item", "icon"): COMMON_RENAMES,
	("Navbar Item", "icon"): COMMON_RENAMES,
	("Custom Workspace", "icon"): COMMON_RENAMES,
	("Page", "icon"): PAGE_RENAMES,
}


def _icon_names():
	"""Every icon name the desk can actually paint, from the loaded sprites."""
	import glob
	import os
	import re

	from frappe.utils import get_bench_path

	apps = os.path.join(get_bench_path(), "apps")
	render = set()

	hooks_files = glob.glob(os.path.join(apps, "*", "*", "hooks.py"))
	for hooks in hooks_files:
		try:
			raw = open(hooks, encoding="utf-8").read()
		except OSError:
			continue
		match = re.search(r"^app_include_icons\s*=\s*\[(.*?)\]", raw, re.S | re.M)
		if not match:
			continue
		for url in re.findall(r"[\"'](/assets/[^\"']+)[\"']", match.group(1)):
			match = re.match(r"^/assets/([^/]+)/(.*)$", url)
			if not match:
				continue
			app, rest = match.groups()
			for candidate in (
				os.path.join(apps, app, "public", rest),
				os.path.join(apps, app, app, "public", rest),
			):
				if not os.path.isfile(candidate):
					continue
				try:
					raw = open(candidate, encoding="utf-8").read()
				except OSError:
					break
				for part in raw.split('id="icon-')[1:]:
					render.add(part.split('"')[0])
				break

	return render


def _fix_field(doctype, fieldname, renames, render, dry_run=False):
	"""Rewrite the icon of every row of `doctype` that holds a broken name."""
	fixed = []

	if not frappe.db.exists("DocType", doctype):
		return fixed

	if not frappe.db.has_column(doctype, fieldname):
		return fixed

	rows = frappe.db.sql(
		"SELECT name, `{field}` FROM `tab{doctype}` WHERE `{field}` IN ({names})".format(
			field=fieldname, doctype=doctype, names=", ".join(["%s"] * len(renames))
		),
		tuple(renames),
	)

	for name, icon in rows:
		new_icon = renames[icon]

		# never write a name the desk cannot paint
		if new_icon not in render:
			continue

		if not dry_run:
			frappe.db.set_value(doctype, name, fieldname, new_icon)

		fixed.append({"doctype": doctype, "field": fieldname, "name": name, "from": icon, "to": new_icon})

	return fixed


def execute(dry_run=False):
	"""Replace every icon name that renders blank.  Never raises.

	`dry_run=True` only reports what would change, without writing anything.
	"""
	logger = frappe.logger("gravures_custom")

	# frappe's default log level is ERROR (frappe/utils/logger.py ->
	# default_log_level), so an INFO line is dropped and the repair would leave
	# no trace at all.  Lower it for this logger so the change is recorded in
	# sites/<site>/logs/gravures_custom.log.
	logger.setLevel(logging.INFO)

	try:
		render = _icon_names()
	except Exception:
		logger.error("Could not read the icon sprites")
		logger.error(frappe.get_traceback())
		return []

	if not render:
		logger.error("No icon names found - refusing to touch any icon")
		return []

	fixed = []
	for (doctype, fieldname), renames in ICON_RENAMES.items():
		try:
			fixed.extend(_fix_field(doctype, fieldname, renames, render, dry_run=dry_run))
		except Exception:
			logger.error("Could not fix the icons of {}.{}".format(doctype, fieldname))
			logger.error(frappe.get_traceback())

	for row in fixed:
		logger.info(
			"Replaced the blank icon '{}' of {}.{} '{}' with '{}'".format(
				row["from"], row["doctype"], row["field"], row["name"], row["to"]
			)
		)

	return fixed
