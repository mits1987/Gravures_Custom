"""Source side event handlers and push flows for the KG bridge."""

import functools

import frappe

from gravures_custom.bridge import client, config, payload as payload_mod

# Guards against pushing the same master twice inside a single job run.
_PUSHED = set()


def _already(key):
	if key in _PUSHED:
		return True
	_PUSHED.add(key)
	return False


def _safe_hook(title):
	"""Make a ``doc_events`` handler fail safe.

	Frappe core dispatches ``doc_events`` handlers **without** a try/except,
	so an exception raised here would propagate through ``insert()`` /
	``save()`` and roll back the user's own document.  The bridge is a
	best-effort side channel: log the error and let the transaction continue.
	The hourly reconciler catches up with anything that was missed.
	"""

	def decorator(fn):
		@functools.wraps(fn)
		def wrapper(*args, **kwargs):
			try:
				return fn(*args, **kwargs)
			except Exception:
				try:
					frappe.log_error(title=title, message=frappe.get_traceback())
				except Exception:
					pass
				return None

		return wrapper

	return decorator


# ---------------------------------------------------------------------------
# doc_events
# ---------------------------------------------------------------------------


@_safe_hook("KG Bridge Customer Hook Failed")
def on_customer_insert(doc, method=None):
	_queue_customer(doc)


@_safe_hook("KG Bridge Customer Hook Failed")
def on_customer_update(doc, method=None):
	_queue_customer(doc)


@_safe_hook("KG Bridge Address Hook Failed")
def on_address_insert(doc, method=None):
	_queue_address(doc)


@_safe_hook("KG Bridge Address Hook Failed")
def on_address_update(doc, method=None):
	_queue_address(doc)


@_safe_hook("KG Bridge Item Hook Failed")
def on_item_update(doc, method=None):
	"""Keep the item master on the target identical to the source."""
	if not config.is_active_source():
		return
	settings = config.get_settings()
	if not config.flag(settings, "sync_items", True):
		return
	frappe.enqueue(
		"gravures_custom.bridge.events.push_item",
		queue="default",
		timeout=300,
		enqueue_after_commit=True,
		item=doc.name,
	)


@_safe_hook("KG Bridge Sales Order Hook Failed")
def on_sales_order_change(doc, method=None):
	"""Trigger the bridge when a Sales Order is marked as Closed.

	``on_change`` is used on purpose: ``set_status()`` writes the status with
	``db_set()`` which runs ``before_change``/``on_change`` only - ``on_update``
	is never fired when an order is closed.
	"""
	if not config.is_active_source():
		return
	if doc.docstatus != 1:
		return
	if doc.get("status") != "Closed":
		return
	if doc.get("custom_jobtype") not in config.get_jobtypes():
		return
	# never bridge / invoice orders that are older than the configured cutoff
	if not config.is_within_sync_window(doc.get("transaction_date")):
		return

	# only react on the transition into "Closed"
	previous = doc.get_doc_before_save()
	if previous and previous.get("status") == "Closed":
		return
	frappe.enqueue(
		"gravures_custom.bridge.events.push_closed_sales_order",
		queue="default",
		timeout=900,
		enqueue_after_commit=True,
		sales_order=doc.name,
	)


def _queue_customer(doc):
	if not config.is_active_source():
		return
	settings = config.get_settings()
	if not config.flag(settings, "sync_customers", True):
		return
	frappe.enqueue(
		"gravures_custom.bridge.events.push_customer",
		queue="default",
		timeout=300,
		enqueue_after_commit=True,
		customer=doc.name,
	)


def _queue_address(doc):
	if not config.is_active_source():
		return
	settings = config.get_settings()
	if not config.flag(settings, "sync_addresses", True):
		return
	frappe.enqueue(
		"gravures_custom.bridge.events.push_address",
		queue="default",
		timeout=300,
		enqueue_after_commit=True,
		address=doc.name,
	)


# ---------------------------------------------------------------------------
# push flows
# ---------------------------------------------------------------------------


def push_customer(customer):
	"""Push a customer, its addresses and the primary address relation."""
	if not config.is_active_source():
		return
	settings = config.get_settings()

	_push_customer_record(customer)

	if config.flag(settings, "sync_addresses", True):
		for address in _customer_addresses(customer):
			_push_address_record(address)

	primary = frappe.db.get_value("Customer", customer, "customer_primary_address")
	if primary:
		try:
			client.push_and_log(
				"set_customer_primary_address",
				payload_mod.primary_address_payload(customer, primary),
				"Customer",
				"Customer",
				customer,
			)
		except Exception:
			frappe.log_error(
				title="KG Bridge Primary Address Failed",
				message=frappe.get_traceback(),
			)


def push_address(address):
	"""Push a single address (and the customers it is linked to)."""
	if not config.is_active_source():
		return
	_push_address_record(address)


def _push_customer_record(customer):
	if not customer or _already(f"Customer:{customer}"):
		return
	doc = frappe.get_doc("Customer", customer)
	client.push_and_log(
		"upsert_customer",
		payload_mod.customer_payload(doc),
		"Customer",
		"Customer",
		doc.name,
	)


def _push_address_record(address, _drawing_passed=False):
	if not address or _already(f"Address:{address}"):
		return
	doc = frappe.get_doc("Address", address)

	for link in doc.get("links") or []:
		if link.get("link_doctype") == "Customer" and link.get("link_name"):
			_push_customer_record(link.link_name)

	client.push_and_log(
		"upsert_address",
		payload_mod.address_payload(doc),
		"Address",
		"Address",
		doc.name,
	)

	# ``custom_drawingref`` is a Link to Drawing Details.  The drawing is pushed
	# afterwards and the address is pushed once more so the link resolves.
	# The second pass has to be bounded: the address drops itself from the
	# "already pushed" set before recursing, so an unbounded recursion re-enters
	# with a clean slate every time and only stops at Python's recursion limit.
	drawing = doc.get("custom_drawingref")
	if drawing and not _drawing_passed:
		_push_drawing_record(drawing)
		_PUSHED.discard(f"Address:{address}")
		_push_address_record(address, _drawing_passed=True)


def push_item(item):
	"""Push a single item to the target."""
	if not config.is_active_source():
		return
	_push_item_record(item)


def _push_item_record(item_code):
	if not item_code or _already(f"Item:{item_code}"):
		return
	if not frappe.db.exists("Item", item_code):
		return
	doc = frappe.get_doc("Item", item_code)
	client.push_and_log(
		"upsert_item",
		payload_mod.item_payload(doc),
		"Item",
		"Item",
		doc.name,
	)


def _push_drawing_record(drawing):
	if not drawing or _already(f"Drawing Details:{drawing}"):
		return
	if not frappe.db.exists("Drawing Details", drawing):
		return
	doc = frappe.get_doc("Drawing Details", drawing)
	client.push_and_log(
		"upsert_drawing_details",
		payload_mod.drawing_details_payload(doc),
		"Drawing Details",
		"Drawing Details",
		doc.name,
	)


def push_closed_sales_order(sales_order):
	"""Sync a closed Sales Order to the target and raise the invoice there.

	Only one push per Sales Order runs at a time.  The target refuses to
	raise a second invoice for the same order even without this lock, but
	serialising the pushes keeps a retry, the hourly reconciler and the
	event hook from doing the same work twice at the same time.
	"""
	if not config.is_active_source():
		return

	if not _acquire_push_lock(sales_order):
		return {
			"status": "skipped",
			"message": f"another push for Sales Order {sales_order} is still running",
		}
	try:
		return _push_closed_sales_order(sales_order)
	finally:
		_release_push_lock(sales_order)


def _acquire_push_lock(sales_order, timeout=300):
	"""Take a short lived lock for one Sales Order.

	Best effort: if Redis is unavailable the push goes ahead, because the
	target is the one that guards against a duplicate invoice.
	"""
	lock_key = frappe.cache.make_key(f"kg-bridge-push:{sales_order}")
	try:
		return bool(frappe.cache.set(name=lock_key, value="1", nx=True, ex=timeout))
	except Exception:
		return True


def _release_push_lock(sales_order):
	lock_key = frappe.cache.make_key(f"kg-bridge-push:{sales_order}")
	try:
		frappe.cache.delete(lock_key)
	except Exception:
		pass


def _push_closed_sales_order(sales_order):
	"""Do the actual work of :func:`push_closed_sales_order`."""
	settings = config.get_settings()
	doc = frappe.get_doc("Sales Order", sales_order)

	# hard cutoff: orders dated before the configured date are never bridged
	if not config.is_within_sync_window(doc.get("transaction_date")):
		return {
			"status": "skipped",
			"message": f"Sales Order {doc.name} is dated before the sync cutoff "
			f"({config.get_sync_from_date()})",
		}

	if config.flag(settings, "sync_customers", True):
		_push_customer_record(doc.customer)
	if config.flag(settings, "sync_addresses", True):
		for address in _sales_order_addresses(doc):
			_push_address_record(address)
	if config.flag(settings, "sync_items", True):
		for item_code in sorted({row.item_code for row in doc.items if row.item_code}):
			_push_item_record(item_code)
	if config.flag(settings, "sync_drawing_details", True):
		for drawing in _sales_order_drawings(doc):
			_push_drawing_record(drawing)

	if not config.flag(settings, "push_sales_order", True):
		return None

	result = client.push_and_log(
		"upsert_sales_order",
		payload_mod.sales_order_payload(doc),
		"Sales Order",
		"Sales Order",
		doc.name,
	)

	if result.get("status") == "mismatch":
		return result
	if not config.flag(settings, "auto_create_invoice", True):
		return result

	expected = {
		"net_total": doc.net_total,
		"item_codes": sorted({row.item_code for row in doc.items if row.item_code}),
	}
	target_so = result.get("name") or doc.name

	return client.push_and_log(
		"create_invoice_from_sales_order",
		{
			"sales_order": target_so,
			"source_sales_order": doc.name,
			"expected": expected,
		},
		"Sales Invoice",
		"Sales Order",
		doc.name,
		target_doctype="Sales Invoice",
	)


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _customer_addresses(customer):
	rows = frappe.db.sql(
		"""
		select parent from `tabDynamic Link`
		where parenttype = 'Address'
		  and link_doctype = 'Customer'
		  and link_name = %s
		""",
		(customer,),
	)
	return [row[0] for row in rows]


def _sales_order_addresses(doc):
	addresses = []
	for fieldname in ("customer_address", "shipping_address_name"):
		value = doc.get(fieldname)
		if value and value not in addresses:
			addresses.append(value)
	return addresses


def _sales_order_drawings(doc):
	drawings = []
	for fieldname in ("custom_drawing_id_number", "custom_drawing_party_name"):
		value = doc.get(fieldname)
		if value and value not in drawings:
			drawings.append(value)
	return drawings
