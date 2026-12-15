"""Create the Employee fields the Aadhaar QR feature writes to.

They are only created on a site where "Aadhaar KYC Settings" is enabled, so a
site that never uses the feature does not grow the columns and does not show
them in the Employee list.

The same function is called by the settings doctype when the feature is
switched on, so the fields exist the moment the button is used.
"""

import frappe

CUSTOM_FIELDS = {
	"Employee": [
		{
			"fieldname": "aadhaar_verified",
			"fieldtype": "Check",
			"label": "Aadhaar Verified",
			"read_only": 1,
			"in_list_view": 1,
			"in_standard_filter": 1,
			"description": "Ticked when the employee's Aadhaar Secure QR was read and its UIDAI signature was verified.",
		},
		{
			"fieldname": "aadhaar_last4",
			"fieldtype": "Data",
			"label": "Aadhaar Last 4",
			"read_only": 1,
			"in_list_view": 1,
			"description": "The last four digits of the Aadhaar number - the only part of it a Secure QR carries.",
		},
		{
			"fieldname": "aadhaar_verified_at",
			"fieldtype": "Datetime",
			"label": "Aadhaar Verified On",
			"read_only": 1,
			"description": "When the Aadhaar QR was last read and verified for this employee.",
		},
		{
			"fieldname": "photo_source",
			"fieldtype": "Select",
			"label": "Photo Source",
			# The first option is empty on purpose: a Select takes its first
			# option as the default, and "Aadhaar" would then be written on
			# every new Employee - even one that has no Aadhaar photo at all.
			"options": "\nAadhaar\nZKTeco\nManual",
			"read_only": 0,
			"in_standard_filter": 1,
			"description": "Which picture of the employee is the official one. Both pictures are kept - the Aadhaar photo and the photo from the attendance device. A picture marked Aadhaar is never overwritten by the attendance device sync.",
		},
		{
			"fieldname": "aadhaar_photo",
			"fieldtype": "Attach Image",
			"label": "Aadhaar Photo",
			"read_only": 1,
			"insert_after": "photo_source",
			"description": "The picture from the Aadhaar Secure QR. It is kept even when the device picture is the one on show.",
		},
		{
			"fieldname": "zkteco_photo",
			"fieldtype": "Attach Image",
			"label": "Device Photo (ZKTeco)",
			"read_only": 1,
			"insert_after": "aadhaar_photo",
			"description": "The face enrolled on the attendance device. It is kept even when the Aadhaar picture is the one on show.",
		},
	]
}


def is_enabled():
	"""True when the Aadhaar QR feature is switched on for this site."""
	try:
		return bool(frappe.db.get_single_value("Aadhaar KYC Settings", "enabled"))
	except Exception:
		return False


def add_list_view_columns():
	"""Put the Aadhaar columns into the saved Employee list layout.

	Frappe v16 keeps one saved column layout per doctype ("List View
	Settings"). When a layout exists it wins over the in_list_view flags, so a
	new field would stay invisible in the Employee list until somebody adds
	it by hand. This adds the two columns once, for everybody.

	Returns the number of columns that were added.
	"""
	if not frappe.db.exists("DocType", "List View Settings"):
		return 0
	if not frappe.db.exists("List View Settings", "Employee"):
		# no saved layout - the list takes the columns from the in_list_view
		# flags and the new field already shows up there
		return 0

	doc = frappe.get_doc("List View Settings", "Employee")
	fields = frappe.parse_json(doc.fields) if doc.fields else []
	if not isinstance(fields, list):
		return 0

	existing = {f.get("fieldname") for f in fields if isinstance(f, dict)}
	added = 0
	for column in (
		{"fieldname": "aadhaar_verified", "label": "Aadhaar Verified", "width": 120},
		{"fieldname": "aadhaar_last4", "label": "Aadhaar Last 4", "width": 110},
	):
		if column["fieldname"] not in existing:
			fields.append(column)
			added += 1

	if added:
		doc.fields = frappe.as_json(fields)
		doc.save()

	return added


def reset_empty_photo_sources():
	"""Clear a photo source that has no picture behind it.

	An Employee used to get "Aadhaar" as the default of its photo source -
	even when it had no Aadhaar picture at all.  Such a row would keep the
	attendance device picture from ever being shown, so it is cleared.
	"""
	if not frappe.db.has_column("Employee", "photo_source"):
		return 0
	if not frappe.db.has_column("Employee", "aadhaar_photo"):
		return 0

	return frappe.db.sql(
		"""UPDATE `tabEmployee`
		     SET photo_source = NULL
		   WHERE photo_source = 'Aadhaar'
		     AND (aadhaar_photo IS NULL OR aadhaar_photo = '')"""
	)


def ensure():
	"""Create the Employee custom fields if the feature is enabled here."""
	if not frappe.db.exists("DocType", "Employee"):
		return False
	if not is_enabled():
		return False

	from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

	create_custom_fields(CUSTOM_FIELDS)
	add_list_view_columns()
	reset_empty_photo_sources()
	return True
