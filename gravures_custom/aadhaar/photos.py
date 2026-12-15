"""Which picture of an employee is the official one.

TWO PICTURES, ONE EMPLOYEE
---------------------------
The same employee can have two pictures:

* the **Aadhaar photo** - the picture printed on the Aadhaar letter / card,
  read out of the Aadhaar Secure QR,
* the **ZKTeco photo** - the face enrolled on the attendance device.

Both are kept.  ``Employee.photo_source`` says which one is on show
(``Employee.image``), and the HR manager can switch between them: an
Aadhaar letter can be ten years old and show a completely different person,
while the picture the attendance device has is of yesterday.

The device never throws the Aadhaar picture away.  It always stores its own
picture in ``Employee.zkteco_photo`` and only puts it on show when the
Aadhaar picture is not the one being shown.

These fields only exist on a site where the Aadhaar QR feature is switched
on, so every read and write of them has to survive a site that does not
have them.
"""

import frappe

#: the sources a picture can come from
SOURCES = ("Aadhaar", "ZKTeco", "Manual")

#: the Employee field that holds the picture of each source
SOURCE_FIELDS = {
	"Aadhaar": "aadhaar_photo",
	"ZKTeco": "zkteco_photo",
}

MISSING_PHOTO = {
	"Aadhaar": "This employee has no Aadhaar photo yet. Scan the Aadhaar QR code first.",
	"ZKTeco": "This employee has no photo from the attendance device yet.",
}


def feature_enabled():
	"""True when the Aadhaar QR feature is switched on for this site."""
	if not hasattr(frappe.local, "aadhaar_kyc_enabled"):
		from gravures_custom.patches.ensure_aadhaar_kyc_fields import is_enabled

		frappe.local.aadhaar_kyc_enabled = is_enabled()
	return frappe.local.aadhaar_kyc_enabled


def photo_url(doc, source):
	"""The picture stored for a source, or None."""
	field = SOURCE_FIELDS.get(source)
	if not field:
		return None
	return doc.get(field) or None


def apply_source(doc, source):
	"""Put the picture of ``source`` on show.

	Returns False when there is no such picture - the caller then leaves the
	employee alone.
	"""
	if source == "Manual":
		# a picture that was put on by hand - the one that is there is the one
		doc.photo_source = "Manual"
		return True

	field = SOURCE_FIELDS.get(source)
	if not field:
		return False

	url = doc.get(field)
	if not url:
		return False

	doc.image = url
	doc.photo_source = source
	return True


def sync_photo_source(doc, method=None):
	"""Keep ``Employee.image`` in step with ``Employee.photo_source``.

	The HR manager picks the picture in the form; this makes sure the
	picture that is on show really is the one that was picked - also when the
	field was changed through the API instead of through the form.
	"""
	if not feature_enabled():
		return
	if not doc.meta.has_field("photo_source"):
		return
	if doc.is_new():
		# a new employee - there is nothing to switch yet
		return

	previous = doc.get_doc_before_save()
	old_source = (previous.get("photo_source") or "") if previous else ""
	new_source = doc.get("photo_source") or ""

	if old_source != new_source:
		if not new_source:
			# nothing picked - the picture that is there stays
			return
		# the manager picked another picture - put it on show
		if apply_source(doc, new_source):
			return
		# there is no such picture - keep what was there and say so
		doc.photo_source = old_source
		frappe.msgprint(
			MISSING_PHOTO.get(new_source, "That picture is not available."),
			title=_("Photo"),
			indicator="orange",
		)
		return

	if doc.has_value_changed("image") and doc.get("image"):
		# the picture was changed by hand - but not to one of our own
		# pictures, so it is a picture somebody uploaded
		if doc.get("image") not in (doc.get("aadhaar_photo"), doc.get("zkteco_photo")):
			doc.photo_source = "Manual"


def remove_superseded_photos(employee, keep_file_name, prefix):
	"""Remove the old pictures of this employee - only ours, and only when
	nothing points at them any more.

	``prefix`` is the file name prefix of the pictures this module owns
	("aadhaar_" or "zkteco_").
	"""
	removed = []
	user_id = frappe.db.get_value("Employee", employee, "user_id")
	for row in frappe.db.sql(
		"""SELECT name, file_name, file_url FROM `tabFile`
		   WHERE file_name LIKE %s
		     AND ((attached_to_doctype='Employee' AND attached_to_name=%s)
		          OR (attached_to_doctype='User' AND attached_to_name=%s))""",
		(prefix + "%", employee, user_id or "\0none\0"),
		as_dict=True,
	):
		if row.file_name == keep_file_name:
			continue
		# another Employee or User may still use this exact file
		if frappe.db.exists("Employee", {"image": row.file_url}) or frappe.db.exists(
			"User", {"user_image": row.file_url}
		):
			continue
		# the picture may be kept aside for the HR manager to choose from
		for field in SOURCE_FIELDS.values():
			if frappe.db.has_column("Employee", field) and frappe.db.exists(
				"Employee", {field: row.file_url}
			):
				break
		else:
			frappe.delete_doc("File", row.name, ignore_permissions=True)
			removed.append(row.file_name)
	return removed
