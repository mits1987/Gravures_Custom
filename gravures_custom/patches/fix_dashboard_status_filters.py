"""Drop ``null`` entries from the Select filters of dashboard widgets.

ERPNext's standard number card "Sales Orders to Deliver" filters with

	[["Sales Order","status","in",["To Deliver and Bill","To Deliver",null]],
	 ["Sales Order","docstatus","=","1"]]

The ``null`` is meant to catch documents whose status is empty.  It breaks the
desk in two ways:

1. Clicking the card opens the Sales Order list and the desk raises
   ``"" is not a valid Status.``  Frappe turns a Select ``in`` filter into a
   MultiSelect control and validates every value against the field's options
   (``frappe/public/js/frappe/ui/filters/filter.js``)::

	   const unknown = value.find((v) => !options.includes(String(v)));

   ``null`` stringifies to ``"null"``, which is not a status option, and
   ``frappe.utils.escape_html(null)`` returns ``""`` - hence the empty value in
   the message.  The list still opens, but a red error toast is shown.

2. ``x NOT IN ('a','b',NULL)`` is never TRUE, so every chart that filters with
   ``not in`` and a ``null`` returns no rows at all.

Removing the ``null`` changes no counts on the number cards: no submitted Sales
Order or Purchase Order has an empty status, and ``x IN ('a','b',NULL)``
already behaves like ``x IN ('a','b')``.

The widgets are re-imported from their JSON on ``bench migrate`` when the file
is newer than the stored document, so this also runs from the ``after_migrate``
hook.  Writing the widget with ``frappe.db.set_value`` bumps ``modified``,
which makes Frappe skip the re-import of an already fixed standard card
(``frappe/modules/import_file.py`` -> ``is_db_timestamp_latest``).

**The per-user saved chart config keeps its own copy of the filters.**  When
a user opens a chart's filter dialog and saves it, the desk writes the whole
filter list into ``Dashboard Settings.chart_config`` for that user
(``frappe/public/js/frappe/widgets/chart_widget.js`` ->
``save_chart_config_for_user``).  Fixing only the widget row therefore left
the saved copy - and the red toast - in place: the widget reads the saved
copy back when it renders.  So the saved configs are cleaned as well.

The saved copy is a user's own choice of statuses, so only the ``null`` is
removed - the statuses the user picked are left alone.  A ``null`` inside a
**date** range (``["Sales Invoice","posting_date","Between",[null, ...]]``)
is a legitimate "no lower bound" placeholder and is left alone too: only
filters on a **Select** field are touched.
"""

import json
import logging

import frappe

# filters of a dashboard widget are stored as a JSON list of conditions:
#   [doctype, fieldname, operator, value, apply_to_all_doctypes]
FILTER_FIELDS = ("filters_json", "dynamic_filters_json")

# operators that take a list of values
LIST_OPERATORS = ("in", "not in")


def _select_options(doctype, fieldname):
	"""Return the options of a Select field, or None if it is not a Select."""
	try:
		df = frappe.get_meta(doctype).get_field(fieldname)
	except Exception:
		return None

	if not df or df.fieldtype != "Select":
		return None

	return (df.options or "").split("\n")


def _clean_filters(filters):
	"""Return (filters, changed) with the ``null`` entries removed.

	Only Select fields are touched, and only the ``null`` entries of an
	``in`` / ``not in`` list.  Every other filter is left exactly as it is.

	The doctype of each condition is read from the condition itself, so the
	same function serves the widget rows and the per-user saved configs.
	"""
	changed = False
	cleaned = []

	for condition in filters:
		if not isinstance(condition, list) or len(condition) < 4:
			cleaned.append(condition)
			continue

		field_doctype, fieldname, operator, value = condition[:4]

		if operator not in LIST_OPERATORS or not isinstance(value, list):
			cleaned.append(condition)
			continue

		if _select_options(field_doctype, fieldname) is None:
			cleaned.append(condition)
			continue

		without_null = [v for v in value if v is not None]
		if len(without_null) != len(value):
			changed = True
			condition = list(condition)
			condition[3] = without_null

		cleaned.append(condition)

	return cleaned, changed


def _fix_widget(doctype, name, dry_run=False):
	"""Remove the ``null`` entries of one widget.  Returns the changed fields."""
	changed = []

	for fieldname in FILTER_FIELDS:
		blob = frappe.db.get_value(doctype, name, fieldname)
		if not blob:
			continue

		try:
			filters = json.loads(blob)
		except ValueError:
			continue

		if isinstance(filters, str):
			try:
				filters = json.loads(filters)
			except ValueError:
				continue

		if not isinstance(filters, list):
			continue

		cleaned, has_changed = _clean_filters(filters)
		if not has_changed:
			continue

		if not dry_run:
			frappe.db.set_value(doctype, name, fieldname, json.dumps(cleaned))
		changed.append(fieldname)

	return changed


def _fix_widgets(doctype, dry_run=False):
	"""Fix every widget of a doctype.  Returns a summary dict."""
	summary = {"fixed": [], "checked": 0, "dry_run": dry_run}

	if not frappe.db.exists("DocType", doctype):
		return summary

	for name in frappe.get_all(doctype, pluck="name"):
		summary["checked"] += 1
		try:
			changed = _fix_widget(doctype, name, dry_run=dry_run)
		except Exception:
			frappe.logger("gravures_custom").error(
				"Could not clean the filters of {} '{}'".format(doctype, name)
			)
			frappe.logger("gravures_custom").error(frappe.get_traceback())
			continue

		if changed:
			summary["fixed"].append({"name": name, "fields": changed})

	return summary


def _fix_saved_chart_config(dry_run=False):
	"""Remove the ``null`` from the filters a user saved for a chart.

	The desk stores the filters of a chart per user in
	``Dashboard Settings.chart_config``::

		{"<chart name>": {"timespan": "Last Month", "filters": [[...]]}}

	Only the ``filters`` of each chart are looked at, and only a filter on a
	**Select** field has its ``null`` entries removed - a ``null`` in a date
	range is a legitimate placeholder.
	"""
	fixed = []

	if not frappe.db.exists("DocType", "Dashboard Settings"):
		return fixed

	if not frappe.db.has_column("Dashboard Settings", "chart_config"):
		return fixed

	for user, blob in frappe.db.sql("SELECT name, chart_config FROM `tabDashboard Settings`"):
		if not blob:
			continue

		try:
			config = json.loads(blob) if isinstance(blob, str) else blob
		except ValueError:
			continue

		if not isinstance(config, dict):
			continue

		changed = False
		for chart_name, chart_config in config.items():
			if not isinstance(chart_config, dict):
				continue

			filters = chart_config.get("filters")
			if not isinstance(filters, list):
				continue

			cleaned, has_changed = _clean_filters(filters)
			if not has_changed:
				continue

			chart_config["filters"] = cleaned
			changed = True
			fixed.append({"user": user, "chart": chart_name})

		if changed and not dry_run:
			frappe.db.set_value("Dashboard Settings", user, "chart_config", json.dumps(config))

	return fixed


def execute(dry_run=False):
	"""Fix the number cards and the saved chart configs.  Never raises - a
	failure must not break `bench migrate`.

	The number cards are the ones the user clicks ("Orders to Deliver"), and
	removing the ``null`` does not change a single count.

	The saved chart configs are what actually feeds the dashboard's filters at
	render time, so they have to be clean as well - otherwise the red toast
	keeps coming back even though the widget row is fixed.

	``dry_run=True`` only reports what would change, without writing anything.
	"""
	logger = frappe.logger("gravures_custom")

	# frappe's default log level is ERROR (frappe/utils/logger.py ->
	# default_log_level), so an INFO line is dropped and the repair would leave
	# no trace at all.  Lower it for this logger so the change is recorded in
	# sites/<site>/logs/gravures_custom.log.
	logger.setLevel(logging.INFO)

	try:
		summary = _fix_widgets("Number Card", dry_run=dry_run)
	except Exception:
		logger.error("Could not clean the filters of the number cards")
		logger.error(frappe.get_traceback())
		return []

	for widget in summary["fixed"]:
		logger.info(
			"Removed a null filter value from number card '{}' ({})".format(
				widget["name"], ", ".join(widget["fields"])
			)
		)

	try:
		saved = _fix_saved_chart_config(dry_run=dry_run)
	except Exception:
		logger.error("Could not clean the saved chart configs")
		logger.error(frappe.get_traceback())
		saved = []

	for row in saved:
		logger.info(
			"Removed a null filter value from the saved config of chart '{}' ({})".format(
				row["chart"], row["user"]
			)
		)

	return {"number_cards": summary, "saved_chart_configs": saved}


def execute_charts(dry_run=False):
	"""Fix the dashboard charts.

	Unlike the number cards this changes what the charts show: a chart that
	filters with ``not in`` and a ``null`` currently returns no rows at all
	(``x NOT IN (..., NULL)`` is never TRUE), so fixing it makes the chart show
	the rows it was written for.  This is therefore not part of the
	``after_migrate`` hook and has to be run per site on purpose:

		bench --site <site> execute gravures_custom.patches.fix_dashboard_status_filters.execute_charts
	"""
	logger = frappe.logger("gravures_custom")

	try:
		summary = _fix_widgets("Dashboard Chart", dry_run=dry_run)
	except Exception:
		logger.error("Could not clean the filters of the dashboard charts")
		logger.error(frappe.get_traceback())
		return []

	for widget in summary["fixed"]:
		logger.info(
			"Removed a null filter value from dashboard chart '{}' ({})".format(
				widget["name"], ", ".join(widget["fields"])
			)
		)

	return summary
