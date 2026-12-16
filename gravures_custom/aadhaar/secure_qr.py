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

    [version]? [email/mobile status] [reference id] [name] [dob]
    [gender] [care of] [district] [landmark] [house] [location] [pincode]
    [post office] [state] [street] [sub district] [vtc] [mobile last 4]?
    [photo bytes] [optional 32 byte e-mail hash] [optional 32 byte mobile hash]

The old layout (no version segment) carries 16 fields and the two hashes; the
"V2" layout (2022 and later) carries the version, the same 16 fields, the last
four digits of the linked mobile number and **no hashes at all**.

The signature covers everything except the trailing 256 signature bytes, so it
can be checked offline against UIDAI's published offline public key
certificates (see `certs/README.md`).  Nothing in this module talks to UIDAI
or to the internet.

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

import frappe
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

#: the 2022 ("V2") format adds the version segment in front and the last four
#: digits of the linked mobile number at the end - and it carries NO e-mail or
#: mobile hashes any more (the hashes only exist in the old layout).
VERSIONED_FIELDS = ("version", *LEGACY_FIELDS, "mobile_last_four")

#: the version segment of the newer layout ("V2", "V3", "V5" are in use)
VERSION_RE = re.compile(r"^V\d+$")

#: how many bytes of hash are present for each e-mail/mobile status value
HASH_BYTES_BY_STATUS = {"0": 0, "1": HASH_LENGTH, "2": HASH_LENGTH, "3": 2 * HASH_LENGTH}

#: the headers a picture inside a Secure QR can start with
IMAGE_MARKERS = (
	b"\xff\xd8\xff",  # JPEG
	b"\x89PNG\r\n\x1a\n",  # PNG
	b"\x00\x00\x00\x0cjP  ",  # JPEG 2000 (jp2 container)
	b"\xff\x4f\xff\x51",  # JPEG 2000 (raw codestream)
)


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
	return list(LEGACY_FIELDS) + (["mobile_last_four"] if offset else [])


def parse_envelope(envelope):
	"""Turn the envelope into the demographics, the photo and the two hashes.

	The layout UIDAI uses:

	* the OLD layout (no version segment) carries 16 fields, then the photo,
	  then the e-mail and/or mobile hash (32 bytes each, depending on the
	  e-mail/mobile indicator in the first field),
	* the "V2" layout (and later) carries the version, the same 16 fields,
	  the last four digits of the linked mobile number, then the photo - and
	  **no hashes at all**.

	The hashes sit at the very end of the signed bytes: the e-mail hash
	first, the mobile hash last (directly in front of the signature).
	"""
	if len(envelope) <= SIGNATURE_LENGTH + 32:
		raise AadhaarQRError("The QR code payload is too short to be an Aadhaar Secure QR")

	signed = envelope[:-SIGNATURE_LENGTH]
	segments, positions = _split_segments(signed, limit=20)
	if len(segments) < 5:
		raise AadhaarQRError("The QR code payload does not look like an Aadhaar Secure QR")

	first = segments[0].decode("iso-8859-1").strip()
	offset = 1 if VERSION_RE.match(first) else 0
	version = first if offset else "legacy"

	names = _field_names(offset)
	if offset and len(segments) < offset + len(names):
		# not enough fields for the newer layout - it is the old one after all
		offset = 0
		names = _field_names(offset)

	if len(segments) < offset + len(names):
		raise AadhaarQRError(
			"The QR code payload is incomplete - it does not carry all the Aadhaar details."
		)

	values = {"version": version}
	for index, name in enumerate(names):
		values[name] = segments[offset + index].decode("iso-8859-1").strip()

	status = values.get("email_mobile_status", "0")
	if status not in HASH_BYTES_BY_STATUS:
		status = "0"
	values["email_mobile_status"] = status

	# Only the old layout carries hashes. A "V2" QR has the last four digits
	# of the mobile number instead, and its photo runs right up to the
	# signature.
	has_email = not offset and status in ("1", "3")
	has_mobile = not offset and status in ("2", "3")
	hash_bytes = (HASH_LENGTH if has_email else 0) + (HASH_LENGTH if has_mobile else 0)

	# The photo is everything between the end of the last field and the
	# hashes. It is usually JPEG 2000, so it cannot be looked for by a
	# JPEG marker - the position is known from the field count.
	photo_start = positions[offset + len(names) - 1] + 1
	photo_start = _photo_start(signed, photo_start)
	photo_end = len(signed) - hash_bytes
	photo = signed[photo_start:photo_end] if photo_start < photo_end else None

	hashes = signed[len(signed) - hash_bytes :] if hash_bytes else b""
	email_hash = hashes[:HASH_LENGTH].hex() if has_email else ""
	mobile_hash = hashes[-HASH_LENGTH:].hex() if has_mobile else ""

	values["_photo"] = photo
	values["_mobile_hash"] = mobile_hash
	values["_email_hash"] = email_hash
	values["_body"] = signed
	return values


def _photo_start(signed, expected):
	"""Where the picture inside the QR begins.

	UIDAI always puts a delimiter after the last field, so the position is
	known.  Should that delimiter be missing (a hand made payload), the
	picture is looked for by its own header instead - better a photo that
	was found than none at all.
	"""
	if expected is None:
		return None
	if _is_image_header(signed[expected : expected + 16]):
		return expected

	for marker in IMAGE_MARKERS:
		found = signed.find(marker, expected)
		if found >= 0:
			return found
	return expected


def _is_image_header(data):
	return any(data.startswith(marker) for marker in IMAGE_MARKERS)


def load_certificates():
	"""UIDAI's published certificates (newest first).

	UIDAI publishes them as `.cer` files in two encodings - PEM for the
	authentication certificates and DER for the offline ones - so both are
	accepted here.
	"""
	from cryptography.x509 import load_der_x509_certificate

	certificates = []
	if not CERT_DIR.exists():
		return certificates
	for path in sorted(CERT_DIR.glob("*.cer")):
		data = path.read_bytes()
		certificate = None
		for loader in (load_pem_x509_certificate, load_der_x509_certificate):
			try:
				certificate = loader(data)
				break
			except Exception:
				continue
		if certificate is not None:
			certificates.append((path.name, certificate))
	return certificates


def verify_signature(envelope, public_keys=None):
	"""Check the UIDAI signature. Returns (verified, signer certificate name).

	``public_keys`` is a list of (name, key) pairs; it defaults to UIDAI's
	published production certificates.
	"""
	signed = envelope[:-SIGNATURE_LENGTH]
	signature = envelope[-SIGNATURE_LENGTH:]
	keys = public_keys or load_certificates()

	# UIDAI signs with PKCS#1 v1.5 padding.  Try that first for every
	# certificate, then fall back to PSS only if nothing matched.
	for padding_scheme in (padding.PKCS1v15(), padding.PSS(
		mgf=padding.MGF1(hashes.SHA256()),
		salt_length=padding.PSS.MAX_LENGTH
	)):
		for name, key in keys:
			public_key = key.public_key() if hasattr(key, "public_key") else key
			try:
				public_key.verify(signature, signed, padding_scheme, hashes.SHA256())
				return True, name
			except InvalidSignature:
				continue
			except Exception:
				continue

	try:
		frappe.logger().info(
			"Aadhaar QR: signature did not verify against any of "
			f"{len(keys)} bundled UIDAI certificates"
		)
	except Exception:
		pass
	return False, ""


def sha256_repeat(value, repeats):
	"""The hash UIDAI puts into the QR: sha256 applied `repeats` times."""
	digest = value
	count = max(1, repeats)
	for _ in range(count):
		digest = hashlib.sha256(digest.encode()).hexdigest()
	return digest


def _hash_repeats(payload):
	"""The 4th digit of the reference id is the last Aadhaar digit."""
	reference_id = payload.get("referenceid") or ""
	digit = reference_id[3] if len(reference_id) > 3 else "0"
	return int(digit) if digit.isdigit() else 0


def normalise_mobile(value):
	"""The ten digits of an Indian mobile number, or None."""
	digits = re.sub(r"\D", "", str(value or ""))
	if len(digits) == 12 and digits.startswith("91"):
		digits = digits[2:]
	elif len(digits) == 11 and digits.startswith("0"):
		digits = digits[1:]
	return digits if len(digits) == 10 else None


def verify_mobile_number(payload, mobile):
	"""True when the typed number is the one registered with Aadhaar."""
	stored = payload.get("_mobile_hash") or ""
	number = normalise_mobile(mobile)
	if not stored or not number:
		return False
	return sha256_repeat(number, _hash_repeats(payload)) == stored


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
	"""Returns (last 4 digits of the Aadhaar number, generated at or None).

	UIDAI's reference id is the last four digits of the Aadhaar number
	followed by a timestamp, e.g. "1234" + "20261215103000000".
	"""
	value = (reference_id or "").strip()
	if not re.match(r"^\d{4}\d{14,17}$", value):
		return "", None

	last4 = value[:4]
	try:
		signed_at = datetime.strptime(value[4:18], "%Y%m%d%H%M%S")
	except ValueError:
		signed_at = None
	return last4, signed_at


def photo_mime_type(data):
	"""What kind of picture the QR carries.

	UIDAI puts a **JPEG 2000** picture into the QR - no browser can show
	that, so it has to be converted before it is put on an Employee.
	"""
	if not data:
		return None
	if data.startswith(b"\xff\xd8\xff"):
		return "image/jpeg"
	if data.startswith(b"\x89PNG\r\n\x1a\n"):
		return "image/png"
	if data.startswith(b"\x00\x00\x00\x0cjP  "):
		return "image/jp2"
	if data.startswith(b"\xff\x4f\xff\x51"):
		return "image/jxl"
	return None

def photo_as_jpeg(data):
	"""The photo as a JPEG every browser can show, or None.

	Returns the bytes unchanged when they already are a JPEG.
	"""
	if not data:
		return None

	mime = photo_mime_type(data)
	if mime == "image/jpeg":
		return data
	if mime is None:
		return None

	# PIL can read JPEG and PNG but NOT JPEG 2000 - which is what UIDAI puts
	# into the Secure QR.  Fall back to OpenCV (built with OpenJPEG) for that.
	try:
		from PIL import Image

		image = Image.open(io.BytesIO(data))
		image.load()
		if image.mode not in ("RGB", "L"):
			image = image.convert("RGB")
		buffer = io.BytesIO()
		image.save(buffer, format="JPEG", quality=90)
		return buffer.getvalue()
	except Exception:
		pass

	try:
		import cv2
		import numpy as np

		nparr = np.frombuffer(data, np.uint8)
		image = cv2.imdecode(nparr, cv2.IMREAD_COLOR)
		if image is None:
			return None
		success, encoded = cv2.imencode(
			".jpg", image, [int(cv2.IMWRITE_JPEG_QUALITY), 90]
		)
		if not success:
			return None
		return encoded.tobytes()
	except Exception:
		return None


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


def _image_variants(image):
	"""Different renderings of the picture, to try the decoders on.

	The Aadhaar QR is very dense (177x177 modules), so what makes it readable
	depends on the photo: a tilted code often only comes out of the grey,
	blown up picture, a faint one only out of the binarised picture.
	"""
	variants = [("colour", image)]

	grey = image.convert("L")
	variants.append(("grey", grey))

	try:
		import cv2
		import numpy as np
		from PIL import Image
	except ImportError:
		return variants

	grey_array = np.array(grey)
	# a QR that is small in the frame needs more pixels per module
	scale = 2 if max(grey_array.shape) <= 2400 else 1
	if scale == 2:
		big = cv2.resize(grey_array, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
		variants.append(("grey 2x", Image.fromarray(big)))

		otsu = cv2.threshold(big, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)[1]
		variants.append(("otsu 2x", Image.fromarray(otsu)))

		adaptive = cv2.adaptiveThreshold(
			big, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 41, 10
		)
		variants.append(("adaptive 2x", Image.fromarray(adaptive)))

	return variants


def _decode_with_zxing(variant):
	"""zxing-cpp - the best reader for the dense Aadhaar QR."""
	try:
		import zxingcpp
	except ImportError:
		return []

	try:
		results = zxingcpp.read_barcodes(
			variant,
			try_rotate=True,
			try_downscale=True,
			try_invert=True,
			formats=zxingcpp.BarcodeFormat.QRCode,
		)
	except Exception:
		return []

	return [result.text for result in results if getattr(result, "valid", True) and result.text]


def _decode_with_zbar(variant):
	"""zbar - kept as a fallback."""
	try:
		from pyzbar.pyzbar import decode as zbar_decode
	except ImportError:
		return []

	try:
		return [symbol.data.decode("utf-8", "replace") for symbol in zbar_decode(variant)]
	except Exception:
		return []


def _decode_with_opencv(variant):
	"""OpenCV - the last fallback."""
	try:
		import cv2
		import numpy as np
	except ImportError:
		return []

	try:
		array = np.array(variant.convert("RGB"))
		detector = cv2.QRCodeDetector()
		texts = []
		text, _points, _straight = detector.detectAndDecode(array)
		if text:
			texts.append(text)
		else:
			ok, many, _points, _straight = detector.detectAndDecodeMulti(array)
			if ok:
				texts.extend(many)
		return texts
	except Exception:
		return []


def decode_qr_codes_from_image(image_bytes):
	"""Every QR code found in the image, as text.

	The Aadhaar Secure QR is a numeric code of thousands of digits (the QR
	version 40, 177x177 modules), and reading it out of a phone photo is the
	hard part of the whole feature:

	* **zxing-cpp** is the primary decoder - it reads the dense Aadhaar code
	  out of a photo where zbar and OpenCV simply find nothing,
	* it is tried on several renderings of the picture (colour, grey, grey
	  blown up, binarised), because a tilted QR is often only readable after
	  that,
	* **zbar** and **OpenCV** stay as the fallbacks.
	"""
	from PIL import Image, ImageOps

	image = Image.open(io.BytesIO(image_bytes))
	image = ImageOps.exif_transpose(image).convert("RGB")

	variants = _image_variants(image)

	results = []
	for decoder in (_decode_with_zxing, _decode_with_zbar, _decode_with_opencv):
		for _name, variant in variants:
			texts = decoder(variant)
			if texts:
				results.extend(texts)
		if results:
			break

	unique = []
	for text in results:
		if text and text not in unique:
			unique.append(text)

	if not unique:
		raise AadhaarQRError(
			"No Aadhaar QR code could be read from that picture. "
			"Take the photo again with the QR code filling most of the frame, "
			"straight on, in good light and without glare - a small or blurry "
			"QR cannot be read."
		)
	return unique
