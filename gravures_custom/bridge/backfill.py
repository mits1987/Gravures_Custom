"""Manual master data backfill.

Run on the **source** site::

    bench --site kreativ316 execute gravures_custom.bridge.backfill.backfill_master_data

Only records that are missing on the target are pushed.  ``update_existing``
can be used to refresh masters that already exist there (the source stays
authoritative).  Items are never updated on the target - that would undo the
deliberate 0% tax configuration of the krunal_test sandbox.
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
				# items are never overwritten on the target
				if name in existing:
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
