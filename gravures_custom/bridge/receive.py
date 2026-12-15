"""Inbound endpoints of the KG bridge.  These run on the **target** site.

The source site pushes JSON payloads to the whitelisted functions below over
HTTP.  Everything is idempotent: masters are upserted on their natural key and
Sales Orders are never overwritten.
"""

import datetime
import json

import frappe
from frappe import _

from gravures_custom.bridge import config, logbook, payload as payload_mod

ALLOWED_LIST_DOCTYPES = ("Customer", "Address", "Item", "Drawing Details", "Sales Order")

# How often a push that races with another one is retried before it gives up.
UPSERT_ATTEMPTS = 3


def _parse(raw):
	if isinstance(raw, str):
		raw = raw.strip()
		if not raw:
			frappe.throw(_("Empty bridge payload"))
		raw = json.loads(raw)
	if not isinstance(raw, dict):
		frappe.throw(_("Invalid bridge payload"))
	return raw


def _authorise(body):
	"""Reject inbound calls that do not come from the configured source."""
	if not config.is_active_target():
		frappe.throw(_("KG Bridge inbound is disabled on this site"), frappe.PermissionError)

	settings = config.get_settings()
	expected = config.get_secret(settings, "inbound_token")
	if expected and (body.get("_bridge_token") or "") != expected:
		frappe.throw(_("Invalid KG Bridge token"), frappe.AuthenticationError)

	if "System Manager" not in frappe.get_roles():
		frappe.throw(_("Not permitted to use the KG Bridge"), frappe.PermissionError)


def _guard_doctype(doctype):
	"""Only the explicitly whitelisted doctypes may ever be written."""
	if doctype in config.FORBIDDEN_DOCTYPES:
		frappe.throw(_("{0} must never be synced by the KG Bridge").format(doctype))
	if doctype not in config.ALLOWED_DOCTYPES:
		frappe.throw(_("{0} is not a KG Bridge doctype").format(doctype))


def _meta_field_map(doctype):
	return {field.fieldname: field for field in frappe.get_meta(doctype).fields}


def _normalise(value):
	"""Bring a value into a shape that can be compared with the database.

	``None`` and the empty string both mean "not set", numbers are compared
	numerically and dates as their ISO string - the database hands dates back
	as ``date`` / ``datetime`` objects while the payload carries strings.
	"""
	if value is None:
		return None
	if isinstance(value, str):
		return value.strip() or None
	if isinstance(value, bool):
		return int(value)
	if isinstance(value, (int, float)):
		return round(float(value), 6)
	if isinstance(value, datetime.datetime):
		return value.strftime("%Y-%m-%d %H:%M:%S.%f")
	if isinstance(value, datetime.date):
		return value.strftime("%Y-%m-%d")
	return value


def _writable_values(doctype, body, skip=()):
	"""Resolve a payload into the values that may be written to the target.

	Mirrors :func:`_set_fields`: a field that the target does not have, a
	Link value that does not resolve there and a Select value outside the
	target's option list are ignored, so that one site specific field can
	never break an entire sync.
	"""
	values = {}
	for fieldname, field in _meta_field_map(doctype).items():
		if fieldname in skip or fieldname not in body:
			continue
		if field.fieldtype in ("Table", "Table MultiSelect"):
			continue
		value = body[fieldname]
		if value is None:
			continue
		if field.fieldtype == "Link":
			if not frappe.db.exists(field.options, value):
				continue
		elif field.fieldtype == "Select":
			options = [option for option in (field.options or "").split("\n") if option]
			if options and value not in options:
				continue
		values[fieldname] = value
	return values


def _changed_fields(doc, values):
	"""The fields whose stored value differs from the incoming value."""
	return [
		fieldname
		for fieldname, value in values.items()
		if _normalise(doc.get(fieldname)) != _normalise(value)
	]


def _write_fields(doc, values, changed):
	"""Copy the changed values onto the document."""
	for fieldname in changed:
		doc.set(fieldname, values[fieldname])


def _refresh_snapshot():
	"""Drop the stale read view so that the next read sees the latest commit.

	MariaDB reads in REPEATABLE READ mode work on a snapshot that is fixed
	when the transaction takes its first reading.  A push that raced with
	another one therefore keeps seeing the old row - and keeps failing with
	"duplicate entry" or "has been modified after you have opened it".
	Ending the transaction starts a fresh snapshot.  (Same reason as
	``_lock_sales_order``.)
	"""
	frappe.db.commit()


def _set_fields(doc, doctype, body, skip=()):
	"""Copy the payload onto the document, honouring the *target* meta.

	Fields that do not exist on the target, Link values that cannot be resolved
	and Select values outside the target's option list are silently skipped so
	that one site specific field can never break an entire sync.
	"""
	for fieldname, value in _writable_values(doctype, body, skip=skip).items():
		doc.set(fieldname, value)


def _resolve_customer_name(name, customer_name=None):
	"""Map a source customer name onto the customer that exists on the target.

	``customer_name`` is the source's own ``customer_name`` value.  It is needed
	when the target merged the source document into a differently named
	record, because the target then has no document called ``name`` at all.
	"""
	if not name:
		return None
	if frappe.db.exists("Customer", name):
		return name
	mapped = logbook.find_mapping("Customer", name)
	if mapped and frappe.db.exists("Customer", mapped):
		return mapped
	if customer_name:
		found = frappe.db.get_value("Customer", {"customer_name": customer_name}, "name")
		if found:
			return found
	own_name = frappe.db.get_value("Customer", name, "customer_name")
	if own_name:
		found = frappe.db.get_value("Customer", {"customer_name": own_name}, "name")
		if found:
			return found
	return None


def _resolve_address_name(name, keys=None):
	"""Map a source address name onto the address that exists on the target."""
	if not name:
		return None
	if frappe.db.exists("Address", name):
		return name
	mapped = logbook.find_mapping("Address", name)
	if mapped and frappe.db.exists("Address", mapped):
		return mapped
	if keys and len(keys) == 2:
		found = frappe.db.get_value(
			"Address", {"address_title": keys[0], "address_type": keys[1]}, "name"
		)
		if found:
			return found
	return None


def _resolve_drawing_name(name):
	if not name:
		return None
	if frappe.db.exists("Drawing Details", name):
		return name
	mapped = logbook.find_mapping("Drawing Details", name)
	if mapped and frappe.db.exists("Drawing Details", mapped):
		return mapped
	return None


def _link_rows(links):
	rows = []
	for link in links or []:
		link_doctype = link.get("link_doctype")
		link_name = link.get("link_name")
		if not link_doctype or not link_name:
			continue
		if link_doctype == "Customer":
			link_name = _resolve_customer_name(link_name)
			if not link_name:
				continue
		elif not frappe.db.exists(link_doctype, link_name):
			continue
		rows.append(
			{
				"link_doctype": link_doctype,
				"link_name": link_name,
				"link_title": link.get("link_title") or link_name,
			}
		)
	return rows


def _advance_series(doc):
	"""Keep the target naming series counter ahead of bridged document numbers."""
	series = doc.get("naming_series")
	name = doc.name
	if not series or not name:
		return
	captured = {}

	def _generator(key, digits):
		captured["key"] = key
		captured["digits"] = digits
		return "0" * digits

	try:
		from frappe.model.naming import parse_naming_series

		parse_naming_series(series, doctype=doc.doctype, doc=doc, number_generator=_generator)
	except Exception:
		return

	key = captured.get("key")
	digits = captured.get("digits")
	if not key or not digits or not name.startswith(key):
		return
	number = name[len(key) :]
	if not number.isdigit():
		return
	value = int(number)
	# NB: tabSeries only has (name, current) - use plain SQL, the ORM would add
	# an "ORDER BY creation" that does not exist on this table.
	rows = frappe.db.sql("select `current` from `tabSeries` where name = %s", (key,))
	current = rows[0][0] if rows else None
	if current is None:
		frappe.db.sql("INSERT INTO `tabSeries` (`name`, `current`) VALUES (%s, %s)", (key, value))
	elif frappe.utils.cint(current) < value:
		frappe.db.sql("UPDATE `tabSeries` SET `current` = %s WHERE `name` = %s", (value, key))


def _upsert_master(doctype, body, natural_key=None):
	"""Generic create-or-update for a master doctype.

	Returns a dict with ``status`` (created/updated/skipped), ``name`` and
	``message``.

	A document that already carries the incoming data is left alone: no
	write, no version row and no change to ``modified``.  A push that
	races with another one is retried instead of failing.
	"""
	_guard_doctype(doctype)
	source_name = body.get("name")

	skip = {"name"}
	skip.update(natural_key or {})

	for _attempt in range(UPSERT_ATTEMPTS):
		existing = None
		if source_name and frappe.db.exists(doctype, source_name):
			existing = source_name
		elif natural_key:
			existing = frappe.db.get_value(doctype, natural_key, "name")

		values = _writable_values(doctype, body, skip=skip)

		if existing:
			doc = frappe.get_doc(doctype, existing)
			changed = _changed_fields(doc, values)
			if not changed:
				return {
					"status": "skipped",
					"name": doc.name,
					"source_name": source_name,
					"message": f"{doctype} on target already matches the source",
				}
			try:
				_write_fields(doc, values, changed)
				doc.flags.ignore_permissions = True
				doc.save(ignore_permissions=True)
				return {
					"status": "updated",
					"name": doc.name,
					"source_name": source_name,
					"fields": changed,
				}
			except frappe.TimestampMismatchError:
				# another push changed the document while we were saving it
				_refresh_snapshot()
				continue

		doc = frappe.get_doc({"doctype": doctype, "name": source_name})
		_set_fields(doc, doctype, body, skip=skip)
		doc.flags.ignore_permissions = True
		doc.flags.name_set = True
		try:
			doc.insert(ignore_permissions=True)
			return {"status": "created", "name": doc.name, "source_name": source_name}
		except frappe.DuplicateEntryError:
			# another push created the document first
			_refresh_snapshot()
			continue

	frappe.throw(
		_("{0} {1} is being changed by another request at the same time - please retry.").format(
			_(doctype), source_name
		)
	)


# ---------------------------------------------------------------------------
# whitelisted endpoints
# ---------------------------------------------------------------------------


CUSTOMER_SKIP = {"name", "customer_primary_address", "links", "customer_group"}


def _find_customer(body):
	"""The customer that already exists on the target, if any."""
	if body.get("name") and frappe.db.exists("Customer", body["name"]):
		return body["name"]
	if body.get("customer_name"):
		return frappe.db.get_value("Customer", {"customer_name": body["customer_name"]}, "name")
	return None


def _customer_values(body):
	"""The values a customer push wants to write on the target.

	The customer group is a classification, not an accounting attribute.
	On these sites nothing hangs off it - no pricing rule, tax rule, price
	list, payment term, credit limit or account - and the decision is to
	keep it empty on both sites.

	It is cleared *before* the save, so ERPNext's ``validate_customer_group``
	never sees a value.  That validation refuses a group-type (a node with
	``is_group = 1``, such as the tree root "All Customer Groups"), and a
	single unusable group would otherwise cost the whole customer.
	"""
	values = _writable_values("Customer", body, skip=CUSTOMER_SKIP)
	values["customer_group"] = None
	return values


def _upsert_customer(body):
	"""Create or update the customer on the target.

	Returns ``(doc, status, changed)``.

	The source pushes the same customer again and again - the event hook
	fires on every change, the hourly reconciler pushes whatever it finds and
	a Sales Order pushes its customer again.  Every one of those pushes used
	to write the document, which bumped ``modified`` and created a version
	row; a push that arrived while another one was still running then failed
	with "duplicate entry" or with "has been modified after you have
	opened it".

	The document is therefore compared with the payload first and is only
	written when something actually differs.  A push that carries the data
	the target already has is a no-op.
	"""
	for _attempt in range(UPSERT_ATTEMPTS):
		existing = _find_customer(body)
		values = _customer_values(body)

		if existing:
			doc = frappe.get_doc("Customer", existing)
			changed = _changed_fields(doc, values)
			if not changed:
				return doc, "skipped", changed
			try:
				_write_fields(doc, values, changed)
				doc.flags.ignore_permissions = True
				doc.save(ignore_permissions=True)
				return doc, "updated", changed
			except frappe.TimestampMismatchError:
				# another push changed the customer while we were saving it
				_refresh_snapshot()
				continue

		doc = frappe.get_doc({"doctype": "Customer", "name": body.get("name") or body.get("customer_name")})
		_write_fields(doc, values, list(values))
		doc.flags.ignore_permissions = True
		doc.flags.name_set = True
		try:
			doc.insert(ignore_permissions=True)
			return doc, "created", list(values)
		except frappe.DuplicateEntryError:
			# another push created the customer first
			_refresh_snapshot()
			continue

	frappe.throw(
		_("Customer {0} is being changed by another request at the same time - please retry.").format(
			body.get("customer_name")
		)
	)


@frappe.whitelist()
def upsert_customer(payload=None):
	body = _parse(payload)
	_authorise(body)
	_guard_doctype("Customer")

	customer_name = body.get("customer_name")
	if not customer_name:
		frappe.throw(_("customer_name is required"))

	doc, status, changed = _upsert_customer(body)

	logbook.log_sync(
		entity="Customer",
		source_doctype="Customer",
		source_docname=body.get("name") or customer_name,
		target_doctype="Customer",
		target_docname=doc.name,
		status="Success",
		details={"status": status, "fields": changed},
		source_site=body.get("_source_site"),
	)
	return {
		"status": status,
		"name": doc.name,
		"source_name": body.get("name"),
		"fields": changed,
	}


ADDRESS_SKIP = {"name", "links"}


def _find_address(body):
	"""The address that already exists on the target, if any."""
	if body.get("name") and frappe.db.exists("Address", body["name"]):
		return body["name"]
	title = body.get("address_title")
	address_type = body.get("address_type")
	if title and address_type:
		return frappe.db.get_value(
			"Address", {"address_title": title, "address_type": address_type}, "name"
		)
	return None


def _link_keys(rows):
	return {(row.get("link_doctype"), row.get("link_name")) for row in rows or []}


def _upsert_address(body):
	"""Create or update the address on the target.

	Returns ``(doc, status, changed)``.

	Like the customer, an address that already carries the incoming data is
	left alone: the repeated pushes that come with every invoice must not
	write the document, because that would bump its ``modified`` and would
	race with the push that is running at the same time.
	"""
	for _attempt in range(UPSERT_ATTEMPTS):
		existing = _find_address(body)
		links = _link_rows(body.get("links"))
		matched_by_name = bool(existing) and body.get("name") == existing

		skip = set(ADDRESS_SKIP)
		if existing and not matched_by_name:
			# The target address was found by (address_title, address_type) and not
			# by name, so it is a *different* document that merely shares the
			# natural key (the source has duplicate addresses with the same
			# title/type).  Overwriting its links would silently unlink another
			# customer, so the links are merged and the target keeps its own
			# is_primary_address flag.
			skip.add("is_primary_address")

		values = _writable_values("Address", body, skip=skip)

		if existing:
			doc = frappe.get_doc("Address", existing)
			changed = _changed_fields(doc, values)

			current_links = _link_keys(doc.get("links") or [])
			incoming_links = _link_keys(links)
			if matched_by_name:
				links_changed = current_links != incoming_links
			else:
				links_changed = not incoming_links.issubset(current_links)
			if links_changed:
				changed.append("links")

			if not changed:
				return doc, "skipped", changed

			try:
				_write_fields(doc, values, [f for f in changed if f != "links"])
				if links_changed:
					if matched_by_name:
						doc.links = []
						for link in links:
							doc.append("links", link)
					else:
						have = _link_keys(doc.get("links") or [])
						for link in links:
							if (link["link_doctype"], link["link_name"]) in have:
								continue
							doc.append("links", link)
				doc.flags.ignore_permissions = True
				doc.save(ignore_permissions=True)
				return doc, "updated", changed
			except frappe.TimestampMismatchError:
				# another push changed the address while we were saving it
				_refresh_snapshot()
				continue

		doc = frappe.get_doc({"doctype": "Address", "name": body.get("name")})
		_write_fields(doc, values, list(values))
		doc.flags.ignore_permissions = True
		doc.flags.name_set = True
		for link in links:
			doc.append("links", link)
		try:
			doc.insert(ignore_permissions=True)
			return doc, "created", list(values) + ["links"]
		except frappe.DuplicateEntryError:
			# another push created the address first
			_refresh_snapshot()
			continue

	frappe.throw(
		_("Address {0} is being changed by another request at the same time - please retry.").format(
			body.get("name")
		)
	)


@frappe.whitelist()
def upsert_address(payload=None):
	body = _parse(payload)
	_authorise(body)
	_guard_doctype("Address")

	doc, status, changed = _upsert_address(body)

	# Keep the customer -> primary address relation in sync, but never replace a
	# primary address the target already has: the source pushes the
	# authoritative relation through ``set_customer_primary_address``.
	if doc.get("is_primary_address"):
		for link in doc.links or []:
			if link.link_doctype != "Customer":
				continue
			if not frappe.db.exists("Customer", link.link_name):
				continue
			if frappe.db.get_value("Customer", link.link_name, "customer_primary_address"):
				continue
			frappe.db.set_value(
				"Customer",
				link.link_name,
				"customer_primary_address",
				doc.name,
				update_modified=False,
			)

	logbook.log_sync(
		entity="Address",
		source_doctype="Address",
		source_docname=body.get("name"),
		target_doctype="Address",
		target_docname=doc.name,
		status="Success",
		details={"status": status, "fields": changed},
		source_site=body.get("_source_site"),
	)
	return {
		"status": status,
		"name": doc.name,
		"source_name": body.get("name"),
		"fields": changed,
	}


@frappe.whitelist()
def set_customer_primary_address(payload=None):
	body = _parse(payload)
	_authorise(body)

	customer = _resolve_customer_name(body.get("customer"), body.get("customer_name"))
	address = _resolve_address_name(body.get("address"), body.get("address_keys"))
	if not customer or not address:
		return {"status": "skipped", "message": "Customer or Address not found on target"}
	if not frappe.db.exists("Address", address):
		return {"status": "skipped", "message": f"Address {address} not found on target"}

	if frappe.db.get_value("Customer", customer, "customer_primary_address") == address:
		return {
			"status": "skipped",
			"name": customer,
			"message": f"primary address -> {address}",
		}

	# ``update_modified=False``: the relation is written by the bridge, not by
	# a person, and a bumped timestamp would make an open customer form
	# stale for no reason.
	frappe.db.set_value(
		"Customer",
		customer,
		"customer_primary_address",
		address,
		update_modified=False,
	)
	return {"status": "updated", "name": customer, "message": f"primary address -> {address}"}


@frappe.whitelist()
def upsert_item(payload=None):
	"""Create or update an item on the target.

	The source stays authoritative for the item master, so an item that
	drifted on the target is brought back in line.  The tax template of a
	*pinned* item is never overwritten: the target's nil-rated tax
	configuration on the engraving items is deliberate and must survive an
	item sync.
	"""
	body = _parse(payload)
	_authorise(body)
	_guard_doctype("Item")

	item_code = body.get("item_code") or body.get("name")
	if not item_code:
		frappe.throw(_("item_code is required"))

	for _attempt in range(UPSERT_ATTEMPTS):
		if frappe.db.exists("Item", item_code):
			return _update_existing_item(item_code, body)

		# ``item_code`` is the naming field of an Item.  It must be copied
		# explicitly: ``flags.name_set`` skips the autonamer, so ``Item.autoname()``
		# never gets the chance to derive ``item_code`` from the name.
		skip = {"name", "taxes"}
		doc = frappe.get_doc({"doctype": "Item", "name": item_code})
		_set_fields(doc, "Item", body, skip=skip)
		doc.flags.ignore_permissions = True
		doc.flags.name_set = True
		for row in body.get("taxes") or []:
			doc.append("taxes", {k: v for k, v in row.items() if k in payload_mod.ITEM_TAX_FIELDS})
		try:
			doc.insert(ignore_permissions=True)
		except frappe.DuplicateEntryError:
			# another push created the item first
			_refresh_snapshot()
			continue

		logbook.log_sync(
			entity="Item",
			source_doctype="Item",
			source_docname=body.get("name") or item_code,
			target_doctype="Item",
			target_docname=doc.name,
			status="Success",
			source_site=body.get("_source_site"),
		)
		return {"status": "created", "name": doc.name, "source_name": body.get("name")}

	frappe.throw(
		_("Item {0} is being changed by another request at the same time - please retry.").format(
			item_code
		)
	)


def _update_existing_item(item_code, body):
	"""Bring an existing target item back in line with the source."""
	settings = config.get_settings()

	if not config.flag(settings, "update_existing_items", True):
		return {
			"status": "skipped",
			"name": item_code,
			"message": "Item already exists on target and item updates are switched off",
		}

	pinned = item_code in config.get_pinned_tax_items()

	for _attempt in range(UPSERT_ATTEMPTS):
		doc = frappe.get_doc("Item", item_code)
		changed = []

		# The target's meta decides what may be written: a field the target does
		# not have, a Link that does not resolve there and a Select value outside
		# the target's options are all skipped, exactly as on creation.
		for fieldname, field in _meta_field_map("Item").items():
			if fieldname in ("name", "item_code", "company"):
				continue
			if field.fieldtype in ("Table", "Table MultiSelect"):
				continue
			if fieldname not in body:
				continue
			value = body[fieldname]
			if value is None:
				continue
			if field.fieldtype == "Link":
				if not frappe.db.exists(field.options, value):
					continue
			elif field.fieldtype == "Select":
				options = [option for option in (field.options or "").split("\n") if option]
				if options and value not in options:
					continue
			if doc.get(fieldname) != value:
				changed.append(fieldname)
				doc.set(fieldname, value)

		# The tax rows live in the Item Tax child table.
		incoming = body.get("taxes") or []
		if incoming and not pinned:
			current = {(row.item_tax_template, row.tax_category): row for row in doc.taxes}
			wanted = {(row.get("item_tax_template"), row.get("tax_category")): row for row in incoming}
			if set(current) != set(wanted):
				changed.append("taxes")
				for row in list(doc.taxes):
					doc.remove(row)
				for row in incoming:
					doc.append("taxes", {k: v for k, v in row.items() if k in payload_mod.ITEM_TAX_FIELDS})

		if not changed:
			return {
				"status": "skipped",
				"name": item_code,
				"message": "Item on target already matches the source",
			}

		try:
			doc.flags.ignore_permissions = True
			doc.save(ignore_permissions=True)
		except frappe.TimestampMismatchError:
			# another push changed the item while we were saving it
			_refresh_snapshot()
			continue

		logbook.log_sync(
			entity="Item",
			source_doctype="Item",
			source_docname=body.get("name") or item_code,
			target_doctype="Item",
			target_docname=doc.name,
			status="Success",
			details={"updated": changed, "tax_template_pinned": pinned},
			source_site=body.get("_source_site"),
		)
		return {"status": "updated", "name": doc.name, "fields": changed}

	frappe.throw(
		_("Item {0} is being changed by another request at the same time - please retry.").format(
			item_code
		)
	)


@frappe.whitelist()
def upsert_drawing_details(payload=None):
	body = _parse(payload)
	_authorise(body)
	_guard_doctype("Drawing Details")

	name = body.get("name")
	if not name:
		frappe.throw(_("Drawing Details name is required"))

	party = body.get("party_name")
	if party and not frappe.db.exists("Address", party):
		resolved = _resolve_address_name(party)
		if not resolved:
			return {
				"status": "skipped",
				"name": name,
				"message": f"Address {party} does not exist on target",
			}
		party = resolved
		body = dict(body)
		body["party_name"] = party

	result = _upsert_master("Drawing Details", body)
	logbook.log_sync(
		entity="Drawing Details",
		source_doctype="Drawing Details",
		source_docname=name,
		target_doctype="Drawing Details",
		target_docname=result.get("name"),
		status="Success",
		source_site=body.get("_source_site"),
	)
	result["source_name"] = name
	return result


@frappe.whitelist()
def upsert_sales_order(payload=None):
	body = _parse(payload)
	_authorise(body)
	_guard_doctype("Sales Order")

	name = body.get("name")
	if not name:
		frappe.throw(_("Sales Order name is required"))

	# safety net: make sure mandatory linked masters exist on the target
	for drawing in body.get("_drawing_details") or []:
		if not frappe.db.exists("Drawing Details", drawing.get("name")):
			upsert_drawing_details(dict(drawing, _bridge_token=body.get("_bridge_token")))

	if frappe.db.exists("Sales Order", name):
		return {
			"status": "skipped",
			"name": name,
			"message": "Sales Order already exists on target (orders are never overwritten)",
		}

	address_keys = body.get("_address_keys") or {}
	skip = {
		"name",
		"naming_series",
		"status",
		"workflow_state",
		"items",
		"taxes",
		"customer",
		"customer_address",
		"shipping_address_name",
		"custom_drawing_id_number",
	}

	doc = frappe.get_doc({"doctype": "Sales Order", "name": name})
	doc.flags.name_set = True
	doc.flags.ignore_permissions = True
	_set_fields(doc, "Sales Order", body, skip=skip)

	customer = _resolve_customer_name(body.get("customer"))
	if customer:
		doc.set("customer", customer)
	for fieldname in ("customer_address", "shipping_address_name"):
		value = body.get(fieldname)
		if not value:
			continue
		resolved = _resolve_address_name(value, address_keys.get(fieldname))
		if resolved:
			doc.set(fieldname, resolved)
	drawing = _resolve_drawing_name(body.get("custom_drawing_id_number"))
	if drawing:
		doc.set("custom_drawing_id_number", drawing)

	for row in body.get("taxes") or []:
		doc.append("taxes", {k: v for k, v in row.items() if k in payload_mod.TAX_FIELDS})
	for row in body.get("items") or []:
		doc.append("items", {k: v for k, v in row.items() if k in payload_mod.SO_ITEM_FIELDS})
	for row in body.get("custom_color_details") or []:
		doc.append("custom_color_details", dict(row))

	# The row's tax template is what decides whether the row is taxed: ERPNext
	# builds the tax amounts from it, and derives it from the Item when the
	# row does not carry one.  Pinning it here makes the target's 0% invoice
	# a property of the bridge rather than of the target's item master.
	zero_tax_template = config.get_zero_tax_template()
	if zero_tax_template:
		for row in doc.items:
			row.item_tax_template = zero_tax_template

	try:
		doc.insert(ignore_permissions=True)
	except frappe.DuplicateEntryError:
		# another push created the order first - orders are never overwritten,
		# so the order that is already there is the answer
		_refresh_snapshot()
		return {
			"status": "skipped",
			"name": name,
			"message": "Sales Order already exists on target (orders are never overwritten)",
		}
	_advance_series(doc)
	doc.submit()

	logbook.log_sync(
		entity="Sales Order",
		source_doctype="Sales Order",
		source_docname=name,
		target_doctype="Sales Order",
		target_docname=doc.name,
		status="Success",
		details={"net_total": doc.net_total, "grand_total": doc.grand_total},
		source_site=body.get("_source_site"),
	)
	return {
		"status": "created",
		"name": doc.name,
		"net_total": doc.net_total,
		"grand_total": doc.grand_total,
	}


def _find_invoices(sales_order):
	"""Return every invoice that already belongs to a Sales Order.

	Two links are inspected, because either one can be missing:

	* ``Sales Invoice Item.sales_order`` - set by ERPNext whenever an invoice
	  is made from an order.  It survives the deletion of the order itself.
	* ``Sales Invoice Item.so_detail`` -> ``Sales Order Item.parent`` - the
	  row level link.  It is lost when the order and its rows are deleted.

	A draft, a submitted *and* a cancelled invoice all count as "already
	invoiced": the bridge never raises a second invoice for the same order.
	"""
	rows = frappe.db.sql(
		"""
		select distinct si.name, si.docstatus, si.grand_total
		from `tabSales Invoice` si
		join `tabSales Invoice Item` sii on sii.parent = si.name
		where sii.sales_order = %s
		   or sii.so_detail in (
				select name from `tabSales Order Item` where parent = %s
		   )
		order by si.creation asc
		""",
		(sales_order, sales_order),
		as_dict=True,
	)
	return rows


def _find_invoice(sales_order):
	"""Return the invoice that already belongs to a Sales Order, if any.

	The lookup is by ERPNext's own link: the bridge creates the order on the
	target first and then makes the invoice from that local order, so the
	invoice points back at it (``Sales Invoice Item.sales_order`` and the row
	level ``so_detail``).  An invoice that was created by hand on the target
	is found the same way, so the bridge never adds a second one.
	"""
	rows = _find_invoices(sales_order)
	return rows[0] if rows else None


def _bridge_naming_series(invoice):
	"""Put the invoice on the bridge's own naming series.

	The bridge invoices are numbered with a series of their own - the default
	``C.ABBR./.FYC./.#`` produces ``CKG/2627/1`` while the site's own series
	produces ``KG/2627/1``.  The C in front makes it obvious that the
	invoice belongs to a CFAB / CSUP / CFOC order that came over the bridge.

	The series is applied even when the site does not offer it in the
	``naming_series`` dropdown: Frappe does not validate that field, so the
	number is still correct, and an invoice that is quietly named like one
	of the site's own invoices would be worse than a blank dropdown.  The
	missing option is reported in the sync log so that it can be added to
	``Document Naming Settings``.
	"""
	series = config.get_invoice_naming_series()
	if not series:
		return None

	invoice.naming_series = series

	options = frappe.get_meta("Sales Invoice").get_naming_series_options()
	if series not in options:
		logbook.log_sync(
			entity="Sales Invoice",
			source_doctype="Sales Order",
			source_docname=invoice.get("sales_order") or "",
			target_doctype="Sales Invoice",
			target_docname="",
			status="Skipped",
			error=(
				f"naming series {series!r} is not offered on this site - add it to "
				f"Document Naming Settings so that it shows in the dropdown."
			),
		)

	return series


def _lock_sales_order(sales_order):
	"""Serialise the invoice creation of one Sales Order.

	``SELECT ... FOR UPDATE`` takes a row lock on the target order and holds
	it until the request commits.  Two concurrent pushes (for example the
	event hook and the hourly reconciler) block here until the first one has
	finished, so the second one sees the invoice the first one created and
	does not create a second one.

	The transaction that is open so far is closed before the lock is taken.
	That matters: MariaDB reads in REPEATABLE READ mode work on a snapshot
	that is fixed when the transaction takes its first reading, so without
	the commit the lookup that follows the lock would still look at the world
	as it was before the other push had committed - and the invoice it had
	just created would stay invisible.
	"""
	frappe.db.commit()
	frappe.db.sql(
		"select name from `tabSales Order` where name = %s for update",
		(sales_order,),
	)


def _tax_mismatch(invoice):
	"""Return a reason when the invoice carries tax, else ``None``."""
	# ``total_taxes_and_charges`` is the only tax total a v16 Sales Invoice
	# carries.  The row amounts are looked at as well, so that a tax row that
	# was not rolled up cannot slip through unnoticed - but only the larger
	# of the two is used, because a mapped invoice can carry the same tax row
	# twice (once from the order and once from its own calculation).
	rolled_up = frappe.utils.flt(invoice.total_taxes_and_charges)
	rows_total = sum(frappe.utils.flt(row.tax_amount) for row in invoice.get("taxes") or [])
	charged = max(rolled_up, rows_total)
	if abs(charged) <= 0.01:
		return None

	# Name the rows that carry the tax.  A row whose tax template is not
	# valid for its item is put back to the item's own template by ERPNext,
	# so the operator is told exactly which item has to be pinned on the
	# target.
	templates = config.get_zero_tax_template()
	offenders = []
	for row in invoice.get("items") or []:
		template = row.get("item_tax_template")
		if template and template != templates:
			offenders.append(f"{row.get('item_code')} ({template})")
	hint = ""
	if offenders:
		hint = (
			f" Items that could not be pinned to {templates or 'the nil-rated template'}: "
			f"{', '.join(offenders)}."
		)

	return (
		f"target invoice carries {charged} of tax - refusing to submit. "
		f"Check the zero tax template ({templates or 'not set'}) "
		f"and the item tax templates on the target.{hint}"
	)


def _reuse_invoice(existing, sales_order, source_sales_order, source_site, settings, submit_invoice, body):
	"""Handle a Sales Order that already has an invoice.

	Never a second invoice: a draft is submitted, a submitted invoice is left
	alone and a cancelled one is reported for a human to look at.
	"""
	if existing.docstatus == 0 and submit_invoice:
		doc = frappe.get_doc("Sales Invoice", existing.name)
		doc.flags.ignore_permissions = True

		# the tax guard applies to a draft exactly as it does to a new one
		reason = _tax_mismatch(doc)
		if reason:
			# the draft was never submitted, so it is removed: a later retry
			# can then start over with a clean invoice
			frappe.delete_doc("Sales Invoice", doc.name, force=True, ignore_permissions=True)
			logbook.log_sync(
				entity="Sales Invoice",
				source_doctype="Sales Order",
				source_docname=sales_order,
				target_doctype="Sales Invoice",
				target_docname=existing.name,
				status="Mismatch",
				error=reason,
				source_site=source_site,
			)
			return {"status": "mismatch", "name": existing.name, "message": reason}

		doc.submit()
		return {
			"status": "updated",
			"name": doc.name,
			"grand_total": doc.grand_total,
			"message": "Existing draft invoice submitted",
		}

	if existing.docstatus == 2:
		# A cancelled invoice is not replaced automatically: that would put a
		# second invoice document in front of a reviewer.  It is reported so
		# that a human can decide.
		message = (
			f"Invoice {existing.name} for this Sales Order was cancelled on the target - "
			f"no second invoice was raised. Delete the cancelled invoice on the target "
			f"if a new one is needed."
		)
		logbook.log_sync(
			entity="Sales Invoice",
			source_doctype="Sales Order",
			source_docname=sales_order,
			target_doctype="Sales Invoice",
			target_docname=existing.name,
			status="Skipped",
			error=message,
			source_site=source_site,
		)
		return {"status": "skipped", "name": existing.name, "message": message}

	return {
		"status": "skipped",
		"name": existing.name,
		"message": "Invoice already exists for this Sales Order",
	}


def _compare_expected(doc, expected):
	"""Guard against invoicing a stale / diverging Sales Order on the target."""
	if not expected:
		return None
	expected_net = expected.get("net_total")
	if expected_net is not None:
		if abs(frappe.utils.flt(doc.net_total) - frappe.utils.flt(expected_net)) > 0.01:
			return f"net_total mismatch: target={doc.net_total} source={expected_net}"
	expected_items = expected.get("item_codes")
	if expected_items:
		target_items = sorted({row.item_code for row in doc.items if row.item_code})
		if sorted(expected_items) != target_items:
			return f"item codes mismatch: target={target_items} source={sorted(expected_items)}"
	return None


@frappe.whitelist()
def create_invoice_from_sales_order(payload=None):
	body = _parse(payload)
	_authorise(body)
	_guard_doctype("Sales Invoice")

	sales_order = body.get("sales_order") or body.get("name")
	if not sales_order:
		frappe.throw(_("sales_order is required"))
	if not frappe.db.exists("Sales Order", sales_order):
		return {"status": "skipped", "message": f"Sales Order {sales_order} not found on target"}

	settings = config.get_settings()
	submit_invoice = config.flag(settings, "submit_invoice", True)
	source_sales_order = body.get("source_sales_order") or sales_order
	source_site = body.get("_source_site") or ""

	# Take the row lock *before* looking for an existing invoice.  Two
	# concurrent pushes (the event hook and the hourly reconciler, or a retry
	# racing the first attempt) block here until the first one has committed,
	# so the second one sees the invoice the first one created.
	_lock_sales_order(sales_order)

	existing = _find_invoice(sales_order)
	if existing:
		return _reuse_invoice(existing, sales_order, source_sales_order, source_site, settings, submit_invoice, body)

	doc = frappe.get_doc("Sales Order", sales_order)
	mismatch = _compare_expected(doc, body.get("expected") or {})
	if mismatch:
		logbook.log_sync(
			entity="Sales Invoice",
			source_doctype="Sales Order",
			source_docname=sales_order,
			target_doctype="Sales Invoice",
			target_docname="",
			status="Mismatch",
			error=mismatch,
			source_site=body.get("_source_site"),
		)
		return {"status": "mismatch", "name": sales_order, "message": mismatch}

	from erpnext.selling.doctype.sales_order.sales_order import make_sales_invoice

	invoice = frappe.get_doc(make_sales_invoice(source_name=sales_order))
	invoice.flags.ignore_permissions = True

	# The bridge invoices get a naming series of their own ("CKG/2627/1"
	# instead of the site's own "KG/2627/1"), so that a bridge invoice can
	# never be mistaken for a manual one and the job type it belongs to is
	# visible in the number.
	_bridge_naming_series(invoice)

	# The target's invoices are nil-rated.  A taxed invoice is never submitted:
	# it would be a real tax liability on the wrong entity, so the run stops
	# here and the reason is written to the sync log for a human to look at.
	require_zero_tax = config.flag(settings, "target_require_zero_tax", True)
	if require_zero_tax:
		reason = _tax_mismatch(invoice)
		if reason:
			logbook.log_sync(
				entity="Sales Invoice",
				source_doctype="Sales Order",
				source_docname=sales_order,
				target_doctype="Sales Invoice",
				target_docname=invoice.name,
				status="Mismatch",
				error=reason,
				source_site=body.get("_source_site"),
			)
			return {"status": "mismatch", "name": invoice.name, "message": reason}

	if submit_invoice:
		invoice.submit()

	logbook.log_sync(
		entity="Sales Invoice",
		source_doctype="Sales Order",
		source_docname=sales_order,
		target_doctype="Sales Invoice",
		target_docname=invoice.name,
		status="Success",
		details={"grand_total": invoice.grand_total, "docstatus": invoice.docstatus},
		source_site=body.get("_source_site"),
	)
	return {
		"status": "created",
		"name": invoice.name,
		"grand_total": invoice.grand_total,
		"docstatus": invoice.docstatus,
	}


@frappe.whitelist()
def get_existing_names(payload=None):
	"""Return every document name of a doctype that exists on the target."""
	body = _parse(payload)
	_authorise(body)

	doctype = body.get("doctype")
	if doctype not in ALLOWED_LIST_DOCTYPES:
		frappe.throw(_("Unsupported doctype for listing"))

	names = frappe.db.sql(f"select name from `tab{doctype}`")
	return {"names": [row[0] for row in names]}
