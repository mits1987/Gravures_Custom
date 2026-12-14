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

from ..aadhaar import secure_qr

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

FIELDS = [
	"V2",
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
	"5678",
]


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


def _build_payload(photo=None):
	"""The signed body of a Secure QR (no signature yet)."""
	body = DELIMITER.join(field.encode("iso-8859-1") for field in FIELDS)
	body += photo if photo is not None else _photo_bytes()
	body += bytes.fromhex(secure_qr.sha256_repeat(EMAIL, int(LAST_DIGIT)))
	body += bytes.fromhex(secure_qr.sha256_repeat(MOBILE, int(LAST_DIGIT)))
	return body


def _envelope(key, photo=None):
	body = _build_payload(photo)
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

	def test_only_the_last_four_digits_of_the_aadhaar_are_kept(self):
		text = _as_qr_text(_envelope(self.key))
		payload = secure_qr.parse_envelope(secure_qr.decode_qr_text(text))
		last4, signed_at = secure_qr.parse_reference_id(payload["referenceid"])

		self.assertEqual(last4, "1234")
		self.assertEqual(len(last4), 4)
		self.assertIsNotNone(signed_at)

	def test_the_signature_is_checked_against_the_key(self):
		envelope = _envelope(self.key)

		self.assertTrue(secure_qr.verify_signature(envelope, [("test", self.key.public_key())])[0])

		other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
		self.assertFalse(secure_qr.verify_signature(envelope, [("other", other.public_key())])[0])

	def test_a_qr_that_uidai_did_not_sign_is_refused(self):
		# the bundled production certificates must not verify a made up payload
		envelope = _envelope(self.key)
		self.assertFalse(secure_qr.verify_signature(envelope)[0])

	def test_the_phone_and_email_are_only_checked_against_the_hash(self):
		text = _as_qr_text(_envelope(self.key))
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


def _packed(envelope):
	compressor = zlib.compressobj(9, zlib.DEFLATED, 16 + zlib.MAX_WBITS)
	return compressor.compress(envelope) + compressor.flush()
