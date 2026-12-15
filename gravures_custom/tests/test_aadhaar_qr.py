"""Tests for the Aadhaar Secure QR reader.

Run on a bench:

    bench --site krunal_test run-tests --module gravures_custom.tests.test_aadhaar_qr

No test writes to the database: a UIDAI style payload is built here (with a
key generated for the test), signed, and then read back through exactly the
code the desk uses.
"""

import io
import sys
import zlib

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from frappe.tests import UnitTestCase

import frappe

from ..aadhaar import photos, secure_qr

# The test builds a payload the way UIDAI does - as one long decimal string.
# Python refuses int -> str above 4300 digits, and the production code never
# does that conversion (it reads the digits in chunks), so the limit is only
# raised for the test.
if hasattr(sys, "set_int_max_str_digits"):
	sys.set_int_max_str_digits(100000)

DELIMITER = b"\xff"

LAST_DIGIT = "4"
MOBILE = "9876543210"
EMAIL = "prakash@example.com"

#: the 16 fields every Secure QR carries, in UIDAI's order
LEGACY_FIELDS = [
	"3",
	"123420261215103000000",
	"PRAKASH TALPADA",
	"1990-04-12",
	"M",
	"S/O Ramesh Talpada",
	"Ahmedabad",
	"Near the old mill",
	"12 Shreeji Residency",
	"Ahmedabad",
	"380015",
	"Ahmedabad",
	"Gujarat",
	"Prahladnagar",
	"Ahmedabad",
	"Vtc",
]

#: the "V2" layout (2022 and later) adds the version in front and the last four
#: digits of the linked mobile number at the end - and carries no hashes
V2_FIELDS = ["V2", *LEGACY_FIELDS, "5678"]


def _photo_bytes(size=48):
	"""A tiny JPEG, like the one inside a Secure QR."""
	from PIL import Image

	image = Image.new("RGB", (size, size), (40, 90, 160))
	for x in range(size):
		for y in range(size):
			if (x // 8 + y // 8) % 2:
				image.putpixel((x, y), (220, 200, 60))
	buffer = io.BytesIO()
	image.save(buffer, format="JPEG", quality=40)
	return buffer.getvalue()


def _jpeg2000_bytes(size=48):
	"""UIDAI puts a JPEG 2000 picture into the QR - no browser shows that."""
	from PIL import Image

	image = Image.new("RGB", (size, size), (40, 90, 160))
	buffer = io.BytesIO()
	image.save(buffer, format="JPEG2000")
	return buffer.getvalue()


def _noise_photo_bytes(size=160):
	"""A photo that does not compress - makes the payload realistically big."""
	import random

	from PIL import Image

	random.seed(7)
	pixels = [(random.randrange(256), random.randrange(256), random.randrange(256)) for _ in range(size * size)]
	image = Image.new("RGB", (size, size))
	image.putdata(pixels)
	buffer = io.BytesIO()
	image.save(buffer, format="JPEG", quality=90)
	return buffer.getvalue()


def _build_payload(photo=None, fields=None, with_hashes=None):
	"""The signed body of a Secure QR (no signature yet)."""
	fields = V2_FIELDS if fields is None else fields
	if with_hashes is None:
		# only the old layout carries hashes
		with_hashes = not fields[0].startswith("V")

	body = DELIMITER.join(field.encode("iso-8859-1") for field in fields)
	# UIDAI puts a delimiter after the LAST field as well - the photo starts
	# right behind it
	body += DELIMITER
	body += photo if photo is not None else _photo_bytes()
	if with_hashes:
		# e-mail hash first, mobile hash last
		body += bytes.fromhex(secure_qr.sha256_repeat(EMAIL, int(LAST_DIGIT)))
		body += bytes.fromhex(secure_qr.sha256_repeat(MOBILE, int(LAST_DIGIT)))
	return body


def _envelope(key, photo=None, fields=None, with_hashes=None):
	body = _build_payload(photo, fields=fields, with_hashes=with_hashes)
	signature = key.sign(body, padding.PKCS1v15(), hashes.SHA256())
	return body + signature


def _as_qr_text(envelope):
	"""The way UIDAI writes it: gzip compressed, then as a decimal string."""
	compressor = zlib.compressobj(9, zlib.DEFLATED, 16 + zlib.MAX_WBITS)
	packed = compressor.compress(envelope) + compressor.flush()
	return str(int.from_bytes(packed, "big"))


class TestAadhaarSecureQr(UnitTestCase):
	def setUp(self):
		self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)

	def test_the_demographics_are_read_out_of_the_qr(self):
		text = _as_qr_text(_envelope(self.key))
		payload = secure_qr.parse_envelope(secure_qr.decode_qr_text(text))

		self.assertEqual(payload["version"], "V2")
		self.assertEqual(payload["name"], "PRAKASH TALPADA")
		self.assertEqual(payload["dob"], "1990-04-12")
		self.assertEqual(payload["gender"], "M")
		self.assertEqual(payload["pincode"], "380015")
		self.assertEqual(payload["state"], "Gujarat")
		self.assertEqual(payload["email_mobile_status"], "3")

	def test_a_v2_qr_carries_no_hashes(self):
		# UIDAI stopped putting the e-mail / mobile hashes into the Secure QR
		# with the "V2" layout - it puts the last four digits of the mobile
		# number there instead
		text = _as_qr_text(_envelope(self.key))
		payload = secure_qr.parse_envelope(secure_qr.decode_qr_text(text))

		self.assertEqual(payload["mobile_last_four"], "5678")
		self.assertEqual(payload["_mobile_hash"], "")
		self.assertEqual(payload["_email_hash"], "")

	def test_the_old_layout_still_carries_the_hashes(self):
		text = _as_qr_text(_envelope(self.key, fields=LEGACY_FIELDS))
		payload = secure_qr.parse_envelope(secure_qr.decode_qr_text(text))

		self.assertEqual(payload["version"], "legacy")
		self.assertTrue(payload["_mobile_hash"])
		self.assertTrue(payload["_email_hash"])
		self.assertTrue(secure_qr.verify_mobile_number(payload, MOBILE))
		self.assertTrue(secure_qr.verify_email(payload, EMAIL))

	def test_the_old_layout_carries_the_email_hash_when_there_is_no_mobile(self):
		fields = list(LEGACY_FIELDS)
		fields[0] = "1"
		body = DELIMITER.join(field.encode("iso-8859-1") for field in fields)
		body += _photo_bytes()
		body += bytes.fromhex(secure_qr.sha256_repeat(EMAIL, int(LAST_DIGIT)))
		envelope = body + self.key.sign(body, padding.PKCS1v15(), hashes.SHA256())

		payload = secure_qr.parse_envelope(envelope)
		self.assertTrue(payload["_email_hash"])
		self.assertEqual(payload["_mobile_hash"], "")
		self.assertTrue(secure_qr.verify_email(payload, EMAIL))
		self.assertFalse(secure_qr.verify_mobile_number(payload, MOBILE))

	def test_the_phone_number_is_accepted_in_any_ordinary_form(self):
		fields = list(LEGACY_FIELDS)
		body = DELIMITER.join(field.encode("iso-8859-1") for field in fields)
		body += _photo_bytes()
		body += bytes.fromhex(secure_qr.sha256_repeat(EMAIL, int(LAST_DIGIT)))
		body += bytes.fromhex(secure_qr.sha256_repeat(MOBILE, int(LAST_DIGIT)))
		envelope = body + self.key.sign(body, padding.PKCS1v15(), hashes.SHA256())
		payload = secure_qr.parse_envelope(envelope)

		self.assertTrue(secure_qr.verify_mobile_number(payload, "+91 98765 43210"))
		self.assertTrue(secure_qr.verify_mobile_number(payload, "09876543210"))
		self.assertTrue(secure_qr.verify_mobile_number(payload, "987-654-3210"))
		self.assertFalse(secure_qr.verify_mobile_number(payload, "1234567890"))

	def test_only_the_last_four_digits_of_the_aadhaar_are_kept(self):
		text = _as_qr_text(_envelope(self.key))
		payload = secure_qr.parse_envelope(secure_qr.decode_qr_text(text))
		last4, signed_at = secure_qr.parse_reference_id(payload["referenceid"])

		self.assertEqual(last4, "1234")
		self.assertEqual(len(last4), 4)
		self.assertIsNotNone(signed_at)

	def test_a_broken_reference_id_gives_no_aadhaar_number(self):
		last4, signed_at = secure_qr.parse_reference_id("not-a-reference-id")
		self.assertEqual(last4, "")
		self.assertIsNone(signed_at)

	def test_the_signature_is_checked_against_the_key(self):
		envelope = _envelope(self.key)

		self.assertTrue(secure_qr.verify_signature(envelope, [("test", self.key.public_key())])[0])

		other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
		self.assertFalse(secure_qr.verify_signature(envelope, [("other", other.public_key())])[0])

	def test_a_qr_that_uidai_did_not_sign_is_refused(self):
		# the bundled production certificates must not verify a made up payload
		envelope = _envelope(self.key)
		self.assertFalse(secure_qr.verify_signature(envelope)[0])

	def test_the_uidai_offline_certificates_are_bundled(self):
		certificates = secure_qr.load_certificates()
		names = [name for name, _certificate in certificates]

		self.assertGreaterEqual(len(names), 6)
		self.assertIn("uidai_offline_publickey_2026.cer", names)
		self.assertIn("uidai_offline_publickey_26022021.cer", names)

	def test_the_phone_and_email_are_only_checked_against_the_hash(self):
		# the hashes only exist in the old layout
		text = _as_qr_text(_envelope(self.key, fields=LEGACY_FIELDS))
		payload = secure_qr.parse_envelope(secure_qr.decode_qr_text(text))

		self.assertTrue(secure_qr.verify_mobile_number(payload, MOBILE))
		self.assertFalse(secure_qr.verify_mobile_number(payload, "9876543211"))
		self.assertTrue(secure_qr.verify_email(payload, EMAIL))
		self.assertFalse(secure_qr.verify_email(payload, "someone@example.com"))

	def test_the_photo_comes_out_of_the_qr(self):
		photo = _photo_bytes()
		text = _as_qr_text(_envelope(self.key, photo=photo))
		payload = secure_qr.parse_envelope(secure_qr.decode_qr_text(text))

		self.assertIsNotNone(payload["_photo"])
		self.assertEqual(payload["_photo"][:2], b"\xff\xd8")
		self.assertEqual(len(payload["_photo"]), len(photo))

	def test_a_jpeg2000_photo_is_turned_into_a_jpeg(self):
		# UIDAI puts a JPEG 2000 picture into the QR - a browser cannot show
		# that, so it has to be converted
		photo = _jpeg2000_bytes()
		text = _as_qr_text(_envelope(self.key, photo=photo))
		payload = secure_qr.parse_envelope(secure_qr.decode_qr_text(text))

		self.assertEqual(secure_qr.photo_mime_type(payload["_photo"]), "image/jp2")
		converted = secure_qr.photo_as_jpeg(payload["_photo"])
		self.assertIsNotNone(converted)
		self.assertEqual(secure_qr.photo_mime_type(converted), "image/jpeg")

	def test_a_photo_that_is_not_an_image_is_not_used(self):
		self.assertIsNone(secure_qr.photo_as_jpeg(b"not an image"))
		self.assertIsNone(secure_qr.photo_as_jpeg(b""))

	def test_a_qr_without_a_photo_is_still_readable(self):
		text = _as_qr_text(_envelope(self.key, photo=b""))
		payload = secure_qr.parse_envelope(secure_qr.decode_qr_text(text))

		self.assertIsNone(payload["_photo"])
		self.assertEqual(payload["name"], "PRAKASH TALPADA")
	def test_the_address_is_put_back_together(self):
		text = _as_qr_text(_envelope(self.key))
		payload = secure_qr.parse_envelope(secure_qr.decode_qr_text(text))
		address = secure_qr.build_address(payload)

		self.assertIn("12 Shreeji Residency", address)
		self.assertIn("380015", address)
		self.assertIn("Gujarat", address)
		self.assertTrue(address.index("12 Shreeji Residency") < address.index("Gujarat"))

	def test_a_payload_of_more_than_4300_digits_is_still_decoded(self):
		# Python refuses int(text) above 4300 digits and a real Aadhaar payload
		# is roughly 10000 digits long
		envelope = _envelope(self.key, photo=_noise_photo_bytes())
		text = _as_qr_text(envelope)
		self.assertGreater(len(text), 4300)
		self.assertEqual(len(secure_qr.digits_to_bytes(text)), len(_packed(envelope)))

	def test_something_that_is_not_an_aadhaar_qr_is_refused(self):
		with self.assertRaises(secure_qr.AadhaarQRError):
			secure_qr.decode_qr_text("hello")
		with self.assertRaises(secure_qr.AadhaarQRError):
			secure_qr.decode_qr_text("")

	def test_the_qr_is_read_out_of_a_picture(self):
		try:
			import qrcode
		except ImportError:
			self.skipTest("the qrcode package is not installed")

		text = _as_qr_text(_envelope(self.key))
		qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_L, box_size=2, border=2)
		qr.add_data(text)
		qr.make(fit=True)
		image = qr.make_image(fill_color="black", back_color="white").convert("RGB")
		buffer = io.BytesIO()
		image.save(buffer, format="PNG")

		found = secure_qr.decode_qr_codes_from_image(buffer.getvalue())
		self.assertIn(text, found)


class TestEmployeePhotoSource(UnitTestCase):
	"""Which picture of an employee is the official one.

	An employee can carry two pictures: the one from the Aadhaar letter and
	the one the attendance device has.  Both are kept; ``photo_source`` says
	which one is on show.
	"""

	def _employee(self):
		return frappe.get_doc(
			{
				"doctype": "Employee",
				"first_name": "Photo",
				"last_name": "Source",
				"gender": "Male",
				"date_of_birth": "1990-01-01",
				"date_of_joining": "2026-01-01",
				"company": frappe.db.get_value("Company", {"is_group": 0}, "name"),
				"status": "Active",
			}
		)

	def _inserted_employee(self):
		"""An Employee in the database, removed again after the test."""
		doc = self._employee()
		doc.insert(ignore_permissions=True)
		self.addCleanup(self._remove, doc.name)
		return doc

	def _remove(self, name):
		if frappe.db.exists("Employee", name):
			frappe.delete_doc("Employee", name, ignore_permissions=True, force=True)

	def test_the_aadhaar_picture_is_put_on_show(self):
		doc = self._employee()
		doc.aadhaar_photo = "/files/aadhaar_test.jpg"
		doc.zkteco_photo = "/files/zkteco_test.jpg"

		self.assertTrue(photos.apply_source(doc, "Aadhaar"))
		self.assertEqual(doc.image, "/files/aadhaar_test.jpg")
		self.assertEqual(doc.photo_source, "Aadhaar")

	def test_the_device_picture_is_put_on_show(self):
		doc = self._employee()
		doc.aadhaar_photo = "/files/aadhaar_test.jpg"
		doc.zkteco_photo = "/files/zkteco_test.jpg"

		self.assertTrue(photos.apply_source(doc, "ZKTeco"))
		self.assertEqual(doc.image, "/files/zkteco_test.jpg")
		self.assertEqual(doc.photo_source, "ZKTeco")

	def test_a_picture_that_is_not_there_is_not_put_on_show(self):
		doc = self._employee()
		doc.image = "/files/whatever.jpg"

		self.assertFalse(photos.apply_source(doc, "Aadhaar"))
		self.assertEqual(doc.image, "/files/whatever.jpg")

	def test_a_picture_somebody_uploaded_by_hand_is_kept(self):
		doc = self._employee()
		doc.image = "/files/uploaded_by_hand.jpg"

		self.assertTrue(photos.apply_source(doc, "Manual"))
		self.assertEqual(doc.image, "/files/uploaded_by_hand.jpg")
		self.assertEqual(doc.photo_source, "Manual")

	def test_a_new_employee_has_no_photo_source(self):
		# a Select takes its first option as the default, so the empty
		# option is what keeps a new employee from claiming to have an
		# Aadhaar picture it does not have
		doc = self._employee()
		self.assertEqual(doc.get("photo_source") or "", "")

	def test_the_picture_on_show_follows_the_source(self):
		doc = self._inserted_employee()
		doc.aadhaar_photo = "/files/aadhaar_test.jpg"
		doc.zkteco_photo = "/files/zkteco_test.jpg"
		doc.photo_source = "Aadhaar"
		doc.save(ignore_permissions=True)

		self.assertEqual(doc.image, "/files/aadhaar_test.jpg")

		doc.photo_source = "ZKTeco"
		doc.save(ignore_permissions=True)

		self.assertEqual(doc.image, "/files/zkteco_test.jpg")
		self.assertEqual(doc.photo_source, "ZKTeco")

	def test_a_picture_that_was_uploaded_by_hand_is_marked_as_such(self):
		doc = self._inserted_employee()
		doc.image = "/files/uploaded_by_hand.jpg"
		doc.save(ignore_permissions=True)

		self.assertEqual(doc.photo_source, "Manual")


def _packed(envelope):
	compressor = zlib.compressobj(9, zlib.DEFLATED, 16 + zlib.MAX_WBITS)
	return compressor.compress(envelope) + compressor.flush()
