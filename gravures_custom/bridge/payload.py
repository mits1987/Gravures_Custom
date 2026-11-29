"""Payload builders for the KG bridge.

Every payload is a plain JSON-serialisable dict.  Only fields that make sense
to copy across sites are included; the receiving side additionally filters the
payload against the *target* doctype meta so that site specific custom fields
never break an insert.
"""

import frappe

from gravures_custom.bridge import config

SYSTEM_FIELDS = {
	"name",
	"owner",
	"creation",
	"modified",
	"modified_by",
	"parent",
	"parentfield",
	"parenttype",
	"docstatus",
	"idx",
	"_user_tags",
	"_comments",
	"_assign",
	"_liked_by",
}

# Sales Order fields that must never be copied: either managed by the platform
# or recomputed on the target.
SO_BLOCKLIST = SYSTEM_FIELDS | {
	"amended_from",
	"status",
	"workflow_state",
	"naming_series",
	"per_billed",
	"per_picked",
	"taxes",
	"items",
	"total",
	"net_total",
	"grand_total",
	"total_taxes",
	"total_taxes_and_charges",
	"base_total",
	"base_net_total",
	"base_grand_total",
	"base_total_taxes",
	"base_total_taxes_and_charges",
	"rounded_total",
	"round_off",
	"in_words",
	"applied_advance_amount",
	"total_qty",
	"total_weighted_average",
	"cost_center",
	"conversion_rate",
	"po_no",
	"po_date",
	"incoterm",
}

# Explicit whitelist for Sales Order item rows.  Note that ``item_tax_template``,
# ``gst_treatment`` and ``item_tax_rate`` are deliberately *not* copied: the
# target derives them from its own Item Tax Template, which is how the
# krunal_test sandbox can run at 0% tax while production runs at 18%.
SO_ITEM_FIELDS = (
	"item_code",
	"item_name",
	"description",
	"qty",
	"uom",
	"stock_uom",
	"conversion_factor",
	"rate",
	"price_list",
	"price_list_rate",
	"discount_percentage",
	"discount_amount",
	"warehouse",
	"delivery_date",
	"gst_hsn_code",
)

TAX_FIELDS = (
	"charge_type",
	"row_id",
	"account_head",
	"description",
	"rate",
	"tax_amount",
	"tax_amount_after_discount_amount",
	"gst_tax_type",
	"cost_center",
	"included_in_print_rate",
	"dont_recompute_tax",
)

CUSTOMER_FIELDS = (
	"customer_name",
	"customer_type",
	# "customer_group" is deliberately NOT bridged.  It is a classification
	# and not an accounting attribute: on these sites no pricing rule, tax
	# rule, price list, payment term, credit limit or account hangs off it.
	# The target keeps it empty, which also keeps the target free of the
	# group-type ("All Customer Groups") that ERPNext refuses on a Customer.
	"territory",
	"default_currency",
	"default_price_list",
	"tax_category",
	"gst_category",
	"gstin",
	"pan",
	"payment_terms",
	"mobile_no",
	"email_id",
	"first_name",
	"last_name",
	"alias",
	"website",
	"language",
	"customer_primary_contact",
)

ADDRESS_FIELDS = (
	"address_title",
	"address_type",
	"address_line1",
	"address_line2",
	"city",
	"county",
	"state",
	"country",
	"pincode",
	"email_id",
	"phone",
	"fax",
	"tax_category",
	"gstin",
	"gst_state",
	"gst_category",
	"gst_state_number",
	"is_primary_address",
	"is_shipping_address",
	"is_your_company_address",
	"disabled",
)

ITEM_FIELDS = (
	"item_code",
	"item_name",
	"description",
	"item_group",
	"brand",
	"stock_uom",
	"is_stock_item",
	"is_sales_item",
	"is_purchase_item",
	"is_fixed_asset",
	"asset_category",
	"gst_hsn_code",
	"tax_category",
	"disabled",
	"company",
)

ITEM_TAX_FIELDS = (
	"item_tax_template",
	"tax_category",
	"valid_from",
	"minimum_net_rate",
	"maximum_net_rate",
)

DRAWING_FIELDS = (
	"party_name",
	"roller_type",
	"bore_od",
	"bore_id",
	"flange_thickness",
	"keyway_width",
	"keyway_depth",
	"keyway_type",
	"st_bore",
	"degree",
	"chamfer",
	"radius",
	"blue_match",
	"enable",
)

LAYOUT_FIELD_TYPES = {"Column Break", "Section Break", "Tab Break", "HTML", "Button"}


def _custom_fields(doc):
	"""Return the ``custom_*`` value fields of a doctype (master data)."""
	out = {}
	for field in doc.meta.fields:
		name = field.fieldname
		if not name.startswith("custom_"):
			continue
		if field.fieldtype in LAYOUT_FIELD_TYPES or field.fieldtype == "Table":
			continue
		value = doc.get(name)
		if value is None:
			continue
		out[name] = value
	return out


def _child_rows(doc, fieldname, fields=None):
	"""Serialise a child table, dropping system columns."""
	rows = []
	for row in doc.get(fieldname) or []:
		if fields:
			data = {key: row.get(key) for key in fields if row.get(key) is not None}
		else:
			data = {
				key: value
				for key, value in row.as_dict().items()
				if key not in SYSTEM_FIELDS and value is not None
			}
		if data:
			rows.append(data)
	return rows


def customer_payload(doc):
	config.assert_syncable("Customer")
	data = {"doctype": "Customer", "name": doc.name}
	for field in CUSTOMER_FIELDS:
		value = doc.get(field)
		if value is not None:
			data[field] = value
	data.update(_custom_fields(doc))
	# the primary address is set explicitly once the address itself exists
	data.pop("customer_primary_address", None)
	return data


def address_payload(doc):
	config.assert_syncable("Address")
	data = {"doctype": "Address", "name": doc.name}
	for field in ADDRESS_FIELDS:
		value = doc.get(field)
		if value is not None:
			data[field] = value
	data.update(_custom_fields(doc))
	data["links"] = [
		{
			"link_doctype": link.get("link_doctype"),
			"link_name": link.get("link_name"),
			"link_title": link.get("link_title") or link.get("link_name"),
		}
		for link in (doc.get("links") or [])
		if link.get("link_doctype") and link.get("link_name")
	]
	return data


def primary_address_payload(customer, address):
	"""Payload for the authoritative ``Customer.customer_primary_address`` relation.

	The target may have merged the source address into a differently named
	document (same ``address_title`` + ``address_type``) and the source
	customer into a differently named document (same ``customer_name``), so the
	natural keys travel with the payload and the receiver can resolve the
	target records on its own.
	"""
	config.assert_syncable("Customer")
	data = {"customer": customer, "address": address}
	if address and frappe.db.exists("Address", address):
		address_doc = frappe.get_doc("Address", address)
		data["address_keys"] = [address_doc.address_title, address_doc.address_type]
	if customer and frappe.db.exists("Customer", customer):
		data["customer_name"] = frappe.db.get_value("Customer", customer, "customer_name")
	return data


def item_payload(doc):
	config.assert_syncable("Item")
	data = {"doctype": "Item", "name": doc.name}
	for field in ITEM_FIELDS:
		value = doc.get(field)
		if value is not None:
			data[field] = value
	data.update(_custom_fields(doc))
	data["taxes"] = _child_rows(doc, "taxes", ITEM_TAX_FIELDS)
	return data


def drawing_details_payload(doc):
	config.assert_syncable("Drawing Details")
	data = {"doctype": "Drawing Details", "name": doc.name}
	for field in DRAWING_FIELDS:
		value = doc.get(field)
		if value is not None:
			data[field] = value
	data.update(_custom_fields(doc))
	return data


def sales_order_payload(doc):
	config.assert_syncable("Sales Order")
	data = {"doctype": "Sales Order", "name": doc.name}
	for key, value in doc.as_dict().items():
		if key in SO_BLOCKLIST or value is None:
			continue
		if isinstance(value, (list, tuple, dict)):
			continue
		data[key] = value

	data["items"] = []
	for row in doc.get("items") or []:
		item = {key: row.get(key) for key in SO_ITEM_FIELDS if row.get(key) is not None}
		if item:
			data["items"].append(item)

	data["taxes"] = _child_rows(doc, "taxes", TAX_FIELDS)
	data["custom_color_details"] = _child_rows(doc, "custom_color_details")

	# Safety net for the receiver: the mandatory ``custom_drawing_id_number``
	# link must resolve on the target, so the drawing is embedded.
	data["_drawing_details"] = []
	seen = set()
	for fieldname in ("custom_drawing_id_number", "custom_drawing_party_name"):
		drawing = doc.get(fieldname)
		if not drawing or drawing in seen:
			continue
		seen.add(drawing)
		if not frappe.db.exists("Drawing Details", drawing):
			continue
		data["_drawing_details"].append(drawing_details_payload(frappe.get_doc("Drawing Details", drawing)))

	# Hint that lets the target resolve an address that was renamed there.
	data["_address_keys"] = {}
	for fieldname in ("customer_address", "shipping_address_name"):
		address = doc.get(fieldname)
		if not address or not frappe.db.exists("Address", address):
			continue
		address_doc = frappe.get_doc("Address", address)
		data["_address_keys"][fieldname] = [address_doc.address_title, address_doc.address_type]

	return data
