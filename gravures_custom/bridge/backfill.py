"""Manual master data backfill.

Run on the **source** site::

    bench --site kreativ316 execute gravures_custom.bridge.backfill.backfill_master_data

Only records that are missing on the target are pushed.  ``update_existing``
can be used to refresh masters that already exist there (the source stays
authoritative).  Items follow the source as well, except for the tax
template of an item that is pinned on the target.
"""

import frappe

from gravures_custom.bridge import client, config, payload as payload_mod

ENTITIES = ("Customer", "Address", "Item", "Drawing Details")


def _target_names(entity):
	result = client.push("get_existing_names", {"doctype": entity})
	return set(result.get("names") or [])


def backfill_master_data(update_existing=False, entities=None):
	"""Push missing master data from this site to the bridge target."""
	if not config.is_active_source():
		raise frappe.ValidationError("KG Bridge is not active as a source on this site")

	entities = tuple(entities or ENTITIES)
	report = {}

	for entity in entities:
		existing = _target_names(entity)
		names = frappe.get_all(entity, pluck="name")
		sent = 0
		skipped = 0
		failed = 0
		errors = []

		for name in names:
			if entity == "Item":
				# An item that already exists on the target is only pushed
				# when the caller asked for an update; the receiver keeps the
				# tax template of a pinned item untouched.
				if name in existing and not update_existing:
					skipped += 1
					continue
			elif not update_existing and name in existing:
				skipped += 1
				continue

			try:
				if entity == "Customer":
					doc = frappe.get_doc("Customer", name)
					client.push_and_log(
						"upsert_customer",
						payload_mod.customer_payload(doc),
						"Customer",
						"Customer",
						name,
					)
				elif entity == "Address":
					doc = frappe.get_doc("Address", name)
					for link in doc.get("links") or []:
						if link.get("link_doctype") == "Customer" and link.get("link_name"):
							linked = frappe.get_doc("Customer", link.link_name)
							client.push_and_log(
								"upsert_customer",
								payload_mod.customer_payload(linked),
								"Customer",
								"Customer",
								linked.name,
							)
					client.push_and_log(
						"upsert_address",
						payload_mod.address_payload(doc),
						"Address",
						"Address",
						name,
					)
				elif entity == "Item":
					doc = frappe.get_doc("Item", name)
					client.push_and_log(
						"upsert_item",
						payload_mod.item_payload(doc),
						"Item",
						"Item",
						name,
					)
				elif entity == "Drawing Details":
					doc = frappe.get_doc("Drawing Details", name)
					client.push_and_log(
						"upsert_drawing_details",
						payload_mod.drawing_details_payload(doc),
						"Drawing Details",
						"Drawing Details",
						name,
					)
				sent += 1
			except Exception as exc:
				failed += 1
				errors.append(f"{name}: {exc}")

		report[entity] = {
			"source_total": len(names),
			"target_before": len(existing),
			"sent": sent,
			"skipped": skipped,
			"failed": failed,
			"errors": errors[:20],
		}

	# The order in which the masters are pushed leaves the Customer/Address
	# link graph incomplete (an Address can arrive before its Customer), so the
	# relationships are re-synced once at the end.
	report["relationships"] = sync_master_relationships()

	return report


def sync_master_relationships():
	"""Re-sync the Customer/Address graph and the primary-address relation.

	The plain backfill creates masters in whatever order they happen to be
	pushed.  An Address that reaches the target before its Customer exists
	loses that link, and a Customer that reaches the target before its Address
	exists cannot point at it - so the first pass alone leaves an incomplete
	link graph.

	This routine is deterministic and always runs in the same order:

	1. every Customer (so that addresses can resolve their customer links),
	2. every Address (the links are refreshed from the source),
	3. the authoritative ``customer_primary_address`` relation of every
	   Customer that has one.

	Only masters are touched - no accounting document is ever created.
	"""
	if not config.is_active_source():
		raise frappe.ValidationError("KG Bridge is not active as a source on this site")

	report = {"customers": 0, "addresses": 0, "primary_addresses": 0, "failed": 0, "errors": []}

	# 1. every customer first
	for name in frappe.get_all("Customer", pluck="name"):
		try:
			doc = frappe.get_doc("Customer", name)
			client.push_and_log(
				"upsert_customer",
				payload_mod.customer_payload(doc),
				"Customer",
				"Customer",
				name,
			)
			report["customers"] += 1
		except Exception as exc:
			report["failed"] += 1
			report["errors"].append(f"Customer {name}: {exc}")

	# 2. every address - the customer links are refreshed from the source
	for name in frappe.get_all("Address", pluck="name"):
		try:
			doc = frappe.get_doc("Address", name)
			client.push_and_log(
				"upsert_address",
				payload_mod.address_payload(doc),
				"Address",
				"Address",
				name,
			)
			report["addresses"] += 1
		except Exception as exc:
			report["failed"] += 1
			report["errors"].append(f"Address {name}: {exc}")

	# 3. the authoritative customer -> primary address relation
	for name, address in frappe.db.sql(
		"select name, customer_primary_address from `tabCustomer` "
		"where customer_primary_address is not null and customer_primary_address != ''"
	):
		try:
			client.push_and_log(
				"set_customer_primary_address",
				payload_mod.primary_address_payload(name, address),
				"Customer",
				"Customer",
				name,
			)
			report["primary_addresses"] += 1
		except Exception as exc:
			report["failed"] += 1
			report["errors"].append(f"Primary address {name} -> {address}: {exc}")

	return report


def compare_master_data():
	"""Compare master data counts between this site and the bridge target."""
	if not config.is_active_source():
		raise frappe.ValidationError("KG Bridge is not active as a source on this site")

	report = {}
	for entity in ENTITIES:
		target = _target_names(entity)
		source = set(frappe.get_all(entity, pluck="name"))
		report[entity] = {
			"source_total": len(source),
			"target_total": len(target),
			"missing_on_target": len(source - target),
			"only_on_target": len(target - source),
			"missing_names": sorted(source - target)[:50],
		}
	return report
