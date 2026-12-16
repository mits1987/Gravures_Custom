"""Aadhaar QR: read the QR, show what it says, write it to the Employee.

The flow is deliberately in two steps:

1. `scan_qr` decodes the picture of the QR code and checks UIDAI's signature.
   It writes nothing - it only puts the decoded payload in the cache under a
   token and hands the caller a preview.
2. `update_employee` takes that token, re-reads the payload out of the cache
   (the browser never gets to say what the QR contained) and writes the
   Employee.

The phone number and the e-mail address cannot be read out of a Secure QR:
UIDAI only puts a hash of them in it.  The operator types the number and it is
checked against that hash before it is saved.
"""

import base64
import os
import re

import frappe
from frappe.utils import get_datetime, now

from gravures_custom.aadhaar import photos, secure_qr

CACHE_PREFIX = "aadhaar_kyc_scan"
CACHE_TTL = 30 * 60
MAX_IMAGE_BYTES = 8 * 1024 * 1024


def _cache_key(token):
	return f"{CACHE_PREFIX}:{token}"

GENDER_MAP = {"M": "Male", "F": "Female", "T": "Other"}

DOB_ISO = re.compile(r"^\d{4}-\d{2}-\d{2}$")
DOB_DMY = re.compile(r"^\d{2}-\d{2}-\d{4}$")


# ---------------------------------------------------------------------------
# settings
# ---------------------------------------------------------------------------


def is_enabled():
	"""True when the Aadhaar QR feature is switched on for this site."""
	from gravures_custom.patches.ensure_aadhaar_kyc_fields import is_enabled as _is_enabled

	return _is_enabled()


def _require_signature():
	"""True when the UIDAI signature must be verified.

	Defaults to **False**: UIDAI rotates the Secure QR signing certificate
	and the bundled certificates may not cover a recently printed card.  With
	signature verification off, the QR is still decoded and its demographics
	are written to the Employee - only the cryptographic proof that it came
	from UIDAI is skipped.  Switch it on once you have the current UIDAI
	offline public key certificate in ``aadhaar/certs/``.
	"""
	try:
		value = frappe.db.get_single_value("Aadhaar KYC Settings", "require_signature")
	except Exception:
		return False
	return bool(value)


def _replace_photo():
	try:
		value = frappe.db.get_single_value("Aadhaar KYC Settings", "replace_photo")
	except Exception:
		return True
	return True if value is None else bool(value)


def set_boot_flags(bootinfo):
	"""Tell the desk whether the button may be shown."""
	bootinfo.aadhaar_kyc_enabled = is_enabled()


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _guard():
	if frappe.session.user == "Guest":
		frappe.throw("You are not signed in.", frappe.PermissionError)
	if not frappe.db.exists("DocType", "Employee"):
		frappe.throw("This site has no Employee doctype.")
	if not is_enabled():
		frappe.throw("The Aadhaar QR feature is not enabled on this site.", frappe.PermissionError)


def _image_bytes(payload):
	if not payload:
		frappe.throw("No image was received.")

	text = payload.strip()
	if text.startswith("data:") and "," in text:
		text = text.split(",", 1)[1]

	try:
		raw = base64.b64decode(text)
	except Exception:
		frappe.throw("The image could not be read.")

	if not raw:
		frappe.throw("The image is empty.")
	if len(raw) > MAX_IMAGE_BYTES:
		frappe.throw("The image is too large. Please take a smaller photo of the QR code only.")
	return raw


def _parse_dob(value):
	"""The QR carries the date of birth; return it as a date or None."""
	value = (value or "").strip()
	if DOB_ISO.match(value):
		parsed = get_datetime(value)
	elif DOB_DMY.match(value):
		day, month, year = value.split("-")
		parsed = get_datetime(f"{year}-{month}-{day}")
	else:
		return None
	return parsed.date() if parsed else None


def _gender_value(code):
	"""M / F / T -> the Gender record ERPNext links to."""
	name = GENDER_MAP.get((code or "").strip().upper()[:1])
	if not name:
		return None
	if not frappe.db.exists("Gender", name):
		frappe.get_doc({"doctype": "Gender", "gender": name}).insert(ignore_permissions=True)
	return name


def _same_name(left, right):
	"""Compare two names without caring about spaces and case."""
	normalise = lambda value: re.sub(r"[^A-Z0-9]", "", (value or "").upper())  # noqa: E731
	return normalise(left) == normalise(right) and bool(normalise(left))


# ---------------------------------------------------------------------------
# step 1 - read the QR
# ---------------------------------------------------------------------------


@frappe.whitelist()
def scan_qr(image_base64=None, employee=None):
	"""Decode a picture of an Aadhaar Secure QR and check UIDAI's signature.

	Nothing is written to the Employee.  The decoded payload is kept in the
	cache under a token so that the update step works on the QR code itself
	and not on whatever the browser says it saw.
	"""
	_guard()

	if not employee or not frappe.db.exists("Employee", employee):
		frappe.throw("Select the employee first.")

	image_bytes = _image_bytes(image_base64)
	try:
		texts = secure_qr.decode_qr_codes_from_image(image_bytes)
	except secure_qr.AadhaarQRError as exc:
		# keep the picture that could not be read: it is the only way to find
		# out what the camera actually sent
		_debug_save(image_bytes)
		frappe.throw(str(exc))

	failures = []
	for text in texts:
		try:
			envelope = secure_qr.decode_qr_text(text)
			payload = secure_qr.parse_envelope(envelope)
		except secure_qr.AadhaarQRError as exc:
			failures.append(str(exc))
			continue

		verified, signer = secure_qr.verify_signature(envelope)
		if _require_signature() and not verified:
			# keep the payload: it is the only way to find out which UIDAI key
			# signed it
			_debug_save_text(text)
			failures.append(
				"This QR code is not signed by UIDAI, so it cannot be trusted. "
				"Make sure it is the large QR code from the original Aadhaar letter or card."
			)
			continue

		last4, signed_at = secure_qr.parse_reference_id(payload.get("referenceid"))
		# UIDAI puts a JPEG 2000 picture into the QR - turn it into something
		# a browser can show
		photo = secure_qr.photo_as_jpeg(payload.get("_photo"))
		preview = {
			"name": payload.get("name") or "",
			"dob": payload.get("dob") or "",
			"gender": payload.get("gender") or "",
			"address": secure_qr.build_address(payload),
			"pincode": payload.get("pincode") or "",
			"state": payload.get("state") or "",
			"aadhaar_last4": last4,
			"signed_at": signed_at.strftime("%Y-%m-%d %H:%M") if signed_at else "",
			"version": payload.get("version") or "",
			"verified": verified,
			"signer": signer,
			"mobile_hash_present": bool(payload.get("_mobile_hash")),
			"email_hash_present": bool(payload.get("_email_hash")),
			"has_photo": bool(photo),
			"photo": _photo_data_url(photo),
		}

		token = frappe.generate_hash(length=32)
		frappe.cache.set_value(
			_cache_key(token),
			{"qr_text": text, "employee": employee},
			expires_in_sec=CACHE_TTL,
		)

		return {"ok": True, "token": token, "employee": employee, "preview": preview}

	frappe.throw(
		"No usable Aadhaar QR code was found in that image. "
		+ (" ".join(failures) if failures else "")
	)


def _photo_data_url(photo):
	if not photo:
		return None
	return "data:image/jpeg;base64," + base64.b64encode(photo).decode()


def _debug_folder():
	"""The private folder the failed scans are kept in."""
	folder = frappe.get_site_path("private", "files", "aadhaar_debug")
	frappe.create_folder(folder, False)
	return folder


def _debug_save(image_bytes):
	"""Keep a picture that could not be read, so it can be looked at later.

	Temporary: the file goes into the site's PRIVATE files folder (it is never
	served without a login) and only the last few are kept.
	"""
	try:
		ts = now().replace(" ", "_").replace(":", "-").replace(".", "-")
		name = f"scan_{ts}_{frappe.generate_hash(length=6)}.jpg"
		path = os.path.join(_debug_folder(), name)
		with open(path, "wb") as handle:
			handle.write(image_bytes)
		frappe.logger().info(f"Aadhaar QR: picture that could not be read saved to {path}")
		_trim_debug_folder()
	except Exception as exc:
		frappe.logger().info(f"Aadhaar QR: could not save the picture ({exc})")


def _debug_save_text(text):
	"""Keep a QR payload whose UIDAI signature did not match."""
	try:
		ts = now().replace(" ", "_").replace(":", "-").replace(".", "-")
		name = f"payload_{ts}_{frappe.generate_hash(length=6)}.txt"
		path = os.path.join(_debug_folder(), name)
		with open(path, "w") as handle:
			handle.write(text)
		frappe.logger().info(f"Aadhaar QR: payload with an unknown signature saved to {path}")
		_trim_debug_folder()
	except Exception as exc:
		frappe.logger().info(f"Aadhaar QR: could not save the payload ({exc})")


def _trim_debug_folder(keep=6):
	"""Keep only the last few files - they carry personal data."""
	try:
		folder = _debug_folder()
		files = sorted(
			(os.path.join(folder, name) for name in os.listdir(folder)),
			key=os.path.getmtime,
		)
		for path in files[:-keep]:
			os.remove(path)
	except Exception:
		pass


# ---------------------------------------------------------------------------
# step 2 - write the Employee
# ---------------------------------------------------------------------------


@frappe.whitelist()
def update_employee(employee=None, token=None, phone=None, email=None):
	"""Apply a scanned Aadhaar QR to the Employee."""
	_guard()

	if not employee or not token:
		frappe.throw("Nothing to update.")

	employee_doc = frappe.get_doc("Employee", employee)
	employee_doc.check_permission("write")

	cached = frappe.cache.get_value(_cache_key(token))
	if not cached:
		frappe.throw("The scan has expired. Please scan the QR code again.")
	if cached.get("employee") != employee_doc.name:
		frappe.throw("This scan belongs to another employee. Please scan the QR code again.")

	envelope = secure_qr.decode_qr_text(cached["qr_text"])
	payload = secure_qr.parse_envelope(envelope)
	verified, _signer = secure_qr.verify_signature(envelope)
	if _require_signature() and not verified:
		frappe.throw("This QR code is not signed by UIDAI, so it cannot be trusted.")

	changes = {}
	skipped = []
	warnings = []

	# --- name: shown, never overwritten (ERPNext builds it from first/last) ---
	qr_name = payload.get("name") or ""
	if qr_name and not _same_name(employee_doc.employee_name, qr_name):
		warnings.append(
			f"The Aadhaar says '{qr_name}' but the employee is '{employee_doc.employee_name}'. "
			"The name was not changed."
		)

	# --- date of birth ---
	dob = _parse_dob(payload.get("dob"))
	if dob:
		if dob > frappe.utils.getdate():
			skipped.append("The date of birth on the Aadhaar is in the future, so it was not saved.")
		elif employee_doc.date_of_birth and employee_doc.date_of_birth != dob:
			warnings.append(
				f"The date of birth changed from {employee_doc.date_of_birth} to {dob}."
			)
			changes["date_of_birth"] = dob
		else:
			changes["date_of_birth"] = dob
	else:
		skipped.append("The QR code does not carry a usable date of birth.")

	# --- gender ---
	gender = _gender_value(payload.get("gender"))
	if gender:
		changes["gender"] = gender
	else:
		skipped.append("The QR code does not carry a gender.")

	# --- address ---
	address = secure_qr.build_address(payload)
	if address:
		changes["current_address"] = address
		if not employee_doc.permanent_address:
			changes["permanent_address"] = address
	else:
		skipped.append("The QR code does not carry an address.")

	# --- phone / e-mail: only ever written when the hash matches ---
	phone = (phone or "").strip()
	if phone:
		if payload.get("_mobile_hash"):
			if secure_qr.verify_mobile_number(payload, phone):
				changes["cell_number"] = phone
			else:
				skipped.append("The phone number does not match the Aadhaar record, so it was not saved.")
		else:
			skipped.append(
				"This Aadhaar has no registered mobile number, so the phone number cannot be checked."
			)
	elif employee_doc.cell_number and payload.get("_mobile_hash"):
		if secure_qr.verify_mobile_number(payload, employee_doc.cell_number):
			warnings.append("The phone number on file matches the Aadhaar record.")

	email = (email or "").strip()
	if email:
		if payload.get("_email_hash"):
			if secure_qr.verify_email(payload, email):
				changes["personal_email"] = email
			else:
				skipped.append("The e-mail address does not match the Aadhaar record, so it was not saved.")
		else:
			skipped.append(
				"This Aadhaar has no registered e-mail address, so the e-mail address cannot be checked."
			)
	elif employee_doc.personal_email and payload.get("_email_hash"):
		if secure_qr.verify_email(payload, employee_doc.personal_email):
			warnings.append("The e-mail address on file matches the Aadhaar record.")

	# --- photo ---
	# UIDAI puts a JPEG 2000 picture into the QR - that has to be turned into
	# a JPEG before a browser can show it.
	photo = secure_qr.photo_as_jpeg(payload.get("_photo"))
	if photo and _replace_photo():
		field = "aadhaar_photo" if employee_doc.meta.has_field("aadhaar_photo") else "image"
		file = frappe.utils.file_manager.save_file(
			fname=f"aadhaar_{employee_doc.name}.jpg",
			content=photo,
			dt="Employee",
			dn=employee_doc.name,
			folder="Home/Attachments",
			decode=False,
			is_private=0,
			df=field,
		)
		if field == "aadhaar_photo":
			changes["aadhaar_photo"] = file.file_url
		changes["image"] = file.file_url
		if employee_doc.meta.has_field("photo_source"):
			changes["photo_source"] = "Aadhaar"
	elif not photo:
		skipped.append("This QR code does not carry a photo.")

	# --- the verification stamp ---
	last4, _signed_at = secure_qr.parse_reference_id(payload.get("referenceid"))
	meta = employee_doc.meta
	if meta.has_field("aadhaar_verified"):
		changes["aadhaar_verified"] = 1
	if meta.has_field("aadhaar_verified_at"):
		changes["aadhaar_verified_at"] = now()
	if meta.has_field("aadhaar_last4") and last4:
		changes["aadhaar_last4"] = last4

	for field, value in changes.items():
		employee_doc.set(field, value)
	employee_doc.save()

	# the picture that was replaced is not needed any more
	if photo and _replace_photo():
		photos.remove_superseded_photos(employee_doc.name, f"aadhaar_{employee_doc.name}.jpg", "aadhaar_")

	frappe.cache.delete_value(_cache_key(token))

	return {
		"ok": True,
		"updated": sorted(changes.keys()),
		"skipped": skipped,
		"warnings": warnings,
		"image": changes.get("image"),
	}


# ---------------------------------------------------------------------------
# step 3 - choose which picture is the official one
# ---------------------------------------------------------------------------


@frappe.whitelist()
def set_photo_source(employee=None, source=None):
	"""Put the other picture of the employee on show.

	The HR manager picks which picture is the official one: the Aadhaar
	picture (the default) or the picture from the attendance device.  Both
	pictures are kept, only the one on show changes.
	"""
	_guard()

	if not employee or not frappe.db.exists("Employee", employee):
		frappe.throw("Select the employee first.")

	employee_doc = frappe.get_doc("Employee", employee)
	employee_doc.check_permission("write")

	source = (source or "").strip()
	if source not in photos.SOURCES:
		frappe.throw("Choose either the Aadhaar photo or the device photo.")

	if not photos.apply_source(employee_doc, source):
		frappe.throw(photos.MISSING_PHOTO.get(source, "That picture is not available."))

	employee_doc.save()

	return {
		"ok": True,
		"photo_source": source,
		"image": employee_doc.image,
		"available": {
			name: photos.photo_url(employee_doc, name) for name in photos.SOURCE_FIELDS
		},
	}
