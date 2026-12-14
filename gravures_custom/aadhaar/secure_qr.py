"""Decode, parse and verify an Aadhaar Secure QR code.

WHAT THE QR HOLDS
-----------------
The large QR printed on an Aadhaar letter / PVC card and on the e-Aadhaar PDF
carries the holder's demographics, a photo and a digital signature:

    QR text          a decimal (base 10) string
    -> big endian int -> big endian bytes
    -> gzip inflate
    -> [ signed body ][ 256 byte RSA-2048 PKCS#1 v1.5 / SHA-256 signature ]

The body is a series of 0xFF delimited latin-1 segments:

    [version]? [email/mobile hash status] [reference id] [name] [dob]
    [gender] [care of] [district] [landmark] [house] [location] [pincode]
    [post office] [state] [street] [sub district] [vtc] [last 4]?
    [photo bytes] [optional 32 byte e-mail hash] [optional 32 byte mobile hash]

The signature covers everything except the trailing 256 signature bytes, so it
can be checked offline against UIDAI's published production certificate (see
`certs/README.md`).  Nothing in this module talks to UIDAI or to the internet.

WHAT THE QR DOES NOT HOLD
--------------------------
* the full Aadhaar number - only the last 4 digits, inside the reference id
* the phone number and the e-mail address - only a SHA-256 hash of each

So a number typed by the operator can be *checked* against the QR, but the
number itself can never be read out of it.

The reference id also carries the moment the QR was generated, which is used
to spot an old printout.
"""

import base64
import hashlib
import io
import re
import zlib
from datetime import datetime
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.x509 import load_pem_x509_certificate

SIGNATURE_LENGTH = 256
DELIMITER = 0xFF
HASH_LENGTH = 32

CERT_DIR = Path(__file__).resolve().parent / "certs"

#: segment order of the body, after the optional leading version segment
LEGACY_FIELDS = (
	"email_mobile_status",
	"referenceid",
	"name",
	"dob",
	"gender",
	"careof",
	"district",
	"landmark",
	"house",
	"location",
	"pincode",
	"postoffice",
	"state",
	"street",
	"subdistrict",
	"vtc",
)

#: the 2022 ("V2") format adds the version segment and a trailing segment
VERSIONED_FIELDS = ("version", *LEGACY_FIELDS, "last_4_digits_mobile_no")

#: a version segment is either "V2" or a plain date such as "20260216"
VERSION_RE = re.compile(r"^(V\d+|\d{8})$")

#: how many bytes of hash are present for each e-mail/mobile status value
HASH_BYTES_BY_STATUS = {"0": 0, "1": HASH_LENGTH, "2": HASH_LENGTH, "3": 2 * HASH_LENGTH}


class AadhaarQRError(Exception):
	"""The payload is not a usable Aadhaar Secure QR."""


def digits_to_bytes(text):
	"""Decimal string -> big endian bytes.

	Python refuses `int(text)` above 4300 digits and a real Aadhaar payload is
	roughly 10000 decimal digits, so the conversion is done in 9 digit chunks
	(the limit only applies to the decimal string conversion itself).
	"""
	text = "".join((text or "").split()).lstrip("0")
	if not text:
		raise AadhaarQRError("The QR code does not carry a numeric payload")

	value = 0
	for start in range(0, len(text), 9):
		chunk = text[start : start + 9]
		value = value * (10 ** len(chunk)) + int(chunk)
	return value.to_bytes((value.bit_length() + 7) // 8, "big")


def inflate(raw):
	"""Undo the compression UIDAI applies to the payload."""
	errors = []
	# 47 = auto gzip/zlib, 31 = gzip (what UIDAI uses), 15 = zlib, -15 = raw deflate
	for wbits in (47, 31, 15, -15):
		try:
			decompressor = zlib.decompressobj(wbits)
			out = decompressor.decompress(raw)
			if not decompressor.unconsumed_tail:
				return out
		except (zlib.error, ValueError) as exc:
			errors.append(f"wbits={wbits}: {exc}")
	raise AadhaarQRError(f"The QR code payload could not be decompressed ({'; '.join(errors)})")


def decode_qr_text(text):
	"""QR text -> the decompressed envelope (body + signature)."""
	text = (text or "").strip()
	if not text:
		raise AadhaarQRError("The QR code is empty")

	if text.isdigit():
		raw = digits_to_bytes(text)
	else:
		# some tools hand out the payload base64 encoded instead of as digits
		try:
			raw = base64.b64decode(text, validate=True)
		except Exception:
			raise AadhaarQRError("The QR code does not carry an Aadhaar payload")

	return inflate(raw)


def _split_segments(body, limit=24):
	"""Split the body on the 0xFF delimiters (the photo may contain 0xFF too)."""
	segments = []
	positions = []
	start = 0
	for index, byte in enumerate(body):
		if byte == DELIMITER:
			segments.append(body[start:index])
			positions.append(index)
			start = index + 1
			if len(segments) >= limit:
				break
	return segments, positions


def _field_names(offset):
	return list(LEGACY_FIELDS) + (["last_4_digits_mobile_no"] if offset else [])


def parse_envelope(envelope):
	"""Turn the envelope into the demographics, the photo and the two hashes."""
	if len(envelope) <= SIGNATURE_LENGTH + 32:
		raise AadhaarQRError("The QR code payload is too short to be an Aadhaar Secure QR")

	body = envelope[:-SIGNATURE_LENGTH]
	segments, positions = _split_segments(body)
	if len(segments) < 5:
		raise AadhaarQRError("The QR code payload does not look like an Aadhaar Secure QR")

	first = segments[0].decode("iso-8859-1").strip()
	offset = 0
	version = "legacy"
	if VERSION_RE.match(first):
		version = first
		offset = 1

	values = {"version": version}
	for index, name in enumerate(_field_names(offset)):
		position = offset + index
		if position >= len(segments):
			break
		values[name] = segments[position].decode("iso-8859-1").strip()

	status = values.get("email_mobile_status", "0")
	if status not in HASH_BYTES_BY_STATUS:
		status = "0"
	values["email_mobile_status"] = status

	hash_bytes = HASH_BYTES_BY_STATUS[status]
	photo_end = len(body) - hash_bytes
	photo_start = _photo_start(body, positions, offset)
	photo = None
	if photo_start is not None and photo_start < photo_end:
		candidate = body[photo_start:photo_end]
		if candidate.startswith(b"\xff\xd8"):
			photo = candidate

	mobile_hash = ""
	email_hash = ""
	if status in ("2", "3"):
		mobile_hash = envelope[-SIGNATURE_LENGTH - HASH_LENGTH : -SIGNATURE_LENGTH].hex()
	if status in ("1", "3"):
		start = -SIGNATURE_LENGTH - 2 * HASH_LENGTH if status == "3" else -SIGNATURE_LENGTH - HASH_LENGTH
		email_hash = envelope[start : -SIGNATURE_LENGTH - HASH_LENGTH].hex()

	values["_photo"] = photo
	values["_mobile_hash"] = mobile_hash
	values["_email_hash"] = email_hash
	values["_body"] = body
	return values


def _photo_start(body, positions, offset):
	"""Byte offset where the embedded photo starts."""
	candidates = []
	field_count = len(_field_names(offset))
	if len(positions) >= field_count:
		candidates.append(positions[field_count - 1] + 1)
	# fall back to the JPEG start marker when the segment count is not what we expect
	marker = body.find(b"\xff\xd8\xff")
	if marker >= 0:
		candidates.append(marker)
	for start in candidates:
		if body[start : start + 3] == b"\xff\xd8\xff":
			return start
	return candidates[0] if candidates else None


def load_certificates():
	"""UIDAI's published production certificates (newest first)."""
	certificates = []
	if not CERT_DIR.exists():
		return certificates
	for path in sorted(CERT_DIR.glob("*.cer")):
		try:
			certificate = load_pem_x509_certificate(path.read_bytes())
		except Exception:
			continue
		certificates.append((path.name, certificate))
	return certificates


def verify_signature(envelope, public_keys=None):
	"""Check the UIDAI signature. Returns (verified, signer certificate name).

	``public_keys`` is a list of (name, key) pairs; it defaults to UIDAI's
	published production certificates.
	"""
	signed = envelope[:-SIGNATURE_LENGTH]
	signature = envelope[-SIGNATURE_LENGTH:]
	for name, key in public_keys or load_certificates():
		try:
			key.verify(signature, signed, padding.PKCS1v15(), hashes.SHA256())
			return True, name
		except InvalidSignature:
			continue
		except Exception:
			continue
	return False, ""


def sha256_repeat(value, repeats):
	"""The hash UIDAI puts into the QR: sha256 applied `repeats` times."""
	digest = value
	count = 1 if repeats in (0, 1) else repeats
	for _ in range(count):
		digest = hashlib.sha256(digest.encode()).hexdigest()
	return digest


def _hash_repeats(payload):
	"""The 4th digit of the reference id is the last Aadhaar digit."""
	reference_id = payload.get("referenceid") or ""
	digit = reference_id[3] if len(reference_id) > 3 else "0"
	return int(digit) if digit.isdigit() else 0


def verify_mobile_number(payload, mobile):
	"""True when the typed number is the one registered with Aadhaar."""
	stored = payload.get("_mobile_hash") or ""
	if not stored or not mobile:
		return False
	return sha256_repeat(str(mobile).strip(), _hash_repeats(payload)) == stored


def verify_email(payload, email):
	"""True when the typed e-mail is the one registered with Aadhaar."""
	stored = payload.get("_email_hash") or ""
	if not stored or not email:
		return False
	candidates = {str(email).strip(), str(email).strip().lower()}
	return any(
		sha256_repeat(candidate, _hash_repeats(payload)) == stored for candidate in candidates
	)


def parse_reference_id(reference_id):
	"""Returns (last 4 digits of the Aadhaar number, generated at or None)."""
	value = (reference_id or "").strip()
	last4 = value[:4]
	stamp = value[4:]
	signed_at = None
	if len(stamp) >= 14:
		try:
			signed_at = datetime.strptime(stamp[:14], "%Y%m%d%H%M%S")
		except ValueError:
			signed_at = None
	return last4, signed_at


def build_address(payload):
	"""The demographic segments back into one readable address."""
	order = (
		"careof",
		"house",
		"street",
		"location",
		"landmark",
		"vtc",
		"subdistrict",
		"district",
		"state",
		"pincode",
		"postoffice",
	)
	parts = []
	for key in order:
		value = (payload.get(key) or "").strip()
		if value and value not in parts:
			parts.append(value)
	return ", ".join(parts)


def decode_qr_codes_from_image(image_bytes):
	"""Every QR code found in the image, as text.

	zbar (pyzbar) is the primary decoder - it copes much better with the dense
	QR codes UIDAI prints.  OpenCV is the fallback for images zbar cannot read.
	"""
	from PIL import Image, ImageOps

	image = Image.open(io.BytesIO(image_bytes))
	image = ImageOps.exif_transpose(image).convert("RGB")

	results = []
	errors = []
	try:
		from pyzbar.pyzbar import decode as zbar_decode

		for symbol in zbar_decode(image):
			results.append(symbol.data.decode("utf-8", "replace"))
	except Exception as exc:
		errors.append(f"zbar: {exc}")

	if not results:
		try:
			import cv2
			import numpy as np

			text, _points, _straight = cv2.QRCodeDetector().detectAndDecode(np.array(image))
			if text:
				results.append(text)
			else:
				errors.append("opencv: no QR code found")
		except Exception as exc:
			errors.append(f"opencv: {exc}")

	if not results:
		raise AadhaarQRError(
			"No Aadhaar QR code could be read from the image. "
			"Take a closer, straight-on photo of the QR code only. (" + "; ".join(errors) + ")"
		)
	return results
