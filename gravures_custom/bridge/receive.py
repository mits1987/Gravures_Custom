"""Inbound endpoints of the KG bridge.  These run on the **target** site.

The source site pushes JSON payloads to the whitelisted functions below over
HTTP.  Everything is idempotent: masters are upserted on their natural key and
Sales Orders are never overwritten.
"""

import json

import frappe
from frappe import _

from gravures_custom.bridge import config, logbook, payload as payload_mod

ALLOWED_LIST_DOCTYPES = ("Customer", "Address", "Item", "Drawing Details", "Sales Order")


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


def _set_fields(doc, doctype, body, skip=()):
	"""Copy the payload onto the document, honouring the *target* meta.

	Fields that do not exist on the target, Link values that cannot be resolved
	and Select values outside the target's option list are silently skipped so
	that one site specific field can never break an entire sync.
	"""
	field_map = _meta_field_map(doctype)
	for fieldname, field in field_map.items():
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
	"""
	_guard_doctype(doctype)
	source_name = body.get("name")
	existing = None

	if source_name and frappe.db.exists(doctype, source_name):
		existing = source_name
	elif natural_key:
		existing = frappe.db.get_value(doctype, natural_key, "name")

	skip = {"name"}
	skip.update(natural_key or {})

	if existing:
		doc = frappe.get_doc(doctype, existing)
		_set_fields(doc, doctype, body, skip=skip)
		doc.flags.ignore_permissions = True
		doc.save(ignore_permissions=True)
		return {"status": "updated", "name": doc.name, "source_name": source_name}

	doc = frappe.get_doc({"doctype": doctype, "name": source_name})
	_set_fields(doc, doctype, body, skip=skip)
	doc.flags.ignore_permissions = True
	doc.flags.name_set = True
	doc.insert(ignore_permissions=True)
	return {"status": "created", "name": doc.name, "source_name": source_name}


# ---------------------------------------------------------------------------
# whitelisted endpoints
# ---------------------------------------------------------------------------


@frappe.whitelist()
def upsert_customer(payload=None):
	body = _parse(payload)
	_authorise(body)
	_guard_doctype("Customer")

	customer_name = body.get("customer_name")
	if not customer_name:
		frappe.throw(_("customer_name is required"))

	existing = None
	if body.get("name") and frappe.db.exists("Customer", body.get("name")):
		existing = body.get("name")
	elif customer_name:
		existing = frappe.db.get_value("Customer", {"customer_name": customer_name}, "name")

	skip = {"name", "customer_primary_address", "links"}
	if existing:
		doc = frappe.get_doc("Customer", existing)
		_set_fields(doc, "Customer", body, skip=skip)
		doc.flags.ignore_permissions = True
		doc.save(ignore_permissions=True)
		status = "updated"
	else:
		doc = frappe.get_doc({"doctype": "Customer", "name": body.get("name") or customer_name})
		_set_fields(doc, "Customer", body, skip=skip)
		doc.flags.ignore_permissions = True
		doc.flags.name_set = True
		doc.insert(ignore_permissions=True)
		status = "created"

	logbook.log_sync(
		entity="Customer",
		source_doctype="Customer",
		source_docname=body.get("name") or customer_name,
		target_doctype="Customer",
		target_docname=doc.name,
		status="Success",
		source_site=body.get("_source_site"),
	)
	return {"status": status, "name": doc.name, "source_name": body.get("name")}


@frappe.whitelist()
def upsert_address(payload=None):
	body = _parse(payload)
	_authorise(body)
	_guard_doctype("Address")

	title = body.get("address_title")
	address_type = body.get("address_type")

	existing = None
	if body.get("name") and frappe.db.exists("Address", body.get("name")):
		existing = body.get("name")
	elif title and address_type:
		existing = frappe.db.get_value(
			"Address", {"address_title": title, "address_type": address_type}, "name"
		)

	skip = {"name", "links"}
	links = _link_rows(body.get("links"))

	if existing:
		doc = frappe.get_doc("Address", existing)
		matched_by_name = body.get("name") == existing
		if not matched_by_name:
			# The target address was found by (address_title, address_type) and not
			# by name, so it is a *different* document that merely shares the
			# natural key (the source has duplicate addresses with the same
			# title/type).  Overwriting its links would silently unlink another
			# customer, so the links are merged and the target keeps its own
			# is_primary_address flag.
			skip.add("is_primary_address")
		_set_fields(doc, "Address", body, skip=skip)
		doc.flags.ignore_permissions = True
		if matched_by_name:
			doc.links = []
			for link in links:
				doc.append("links", link)
		else:
			have = {(row.link_doctype, row.link_name) for row in (doc.get("links") or [])}
			for link in links:
				if (link["link_doctype"], link["link_name"]) in have:
					continue
				doc.append("links", link)
		doc.save(ignore_permissions=True)
		status = "updated"
	else:
		doc = frappe.get_doc({"doctype": "Address", "name": body.get("name")})
		_set_fields(doc, "Address", body, skip=skip)
		doc.flags.ignore_permissions = True
		doc.flags.name_set = True
		for link in links:
			doc.append("links", link)
		doc.insert(ignore_permissions=True)
		status = "created"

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
				"Customer", link.link_name, "customer_primary_address", doc.name
			)

	logbook.log_sync(
		entity="Address",
		source_doctype="Address",
		source_docname=body.get("name"),
		target_doctype="Address",
		target_docname=doc.name,
		status="Success",
		source_site=body.get("_source_site"),
	)
	return {"status": status, "name": doc.name, "source_name": body.get("name")}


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

	frappe.db.set_value("Customer", customer, "customer_primary_address", address)
	return {"status": "updated", "name": customer, "message": f"primary address -> {address}"}


@frappe.whitelist()
def upsert_item(payload=None):
	"""Create an item on the target.  Existing items are never modified.

	Items carry the tax template, so updating them would undo the deliberate
	0% tax configuration of the krunal_test sandbox.
	"""
	body = _parse(payload)
	_authorise(body)
	_guard_doctype("Item")

	item_code = body.get("item_code") or body.get("name")
	if not item_code:
		frappe.throw(_("item_code is required"))

	if frappe.db.exists("Item", item_code):
		return {
			"status": "skipped",
			"name": item_code,
			"message": "Item already exists on target (items are never overwritten)",
		}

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
	doc.insert(ignore_permissions=True)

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

	doc.insert(ignore_permissions=True)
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


def _existing_invoice(sales_order):
	"""Return the invoice (draft or submitted) already linked to a Sales Order."""
	rows = frappe.db.sql(
		"""
		select distinct si.name, si.docstatus
		from `tabSales Invoice` si
		join `tabSales Invoice Item` sii on sii.parent = si.name
		join `tabSales Order Item` soi on soi.name = sii.so_detail
		where soi.parent = %s
		""",
		(sales_order,),
		as_dict=True,
	)
	if not rows:
		return None
	return rows[0]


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

	existing = _existing_invoice(sales_order)
	settings = config.get_settings()
	submit_invoice = config.flag(settings, "submit_invoice", True)

	if existing:
		if existing.docstatus == 0 and submit_invoice:
			doc = frappe.get_doc("Sales Invoice", existing.name)
			doc.flags.ignore_permissions = True
			doc.submit()
			return {
				"status": "updated",
				"name": doc.name,
				"grand_total": doc.grand_total,
				"message": "Existing draft invoice submitted",
			}
		return {
			"status": "skipped",
			"name": existing.name,
			"message": "Invoice already exists for this Sales Order",
		}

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
