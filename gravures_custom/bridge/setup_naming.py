"""Apply the KG bridge naming series to a site.

The naming series of a doctype live in the database (Document Naming Settings
-> Property Setter on ``naming_series``), not in the app, so a fresh site or a
restored backup starts without them.  This module puts them back, and it is
the only supported way to change them - the series are deliberately **not**
exported as a fixture, because a fixture file is shared by every site while
the series differ from site to site.

Two series are in play:

``the site's own series``
    ``.ABBR./.YY.27/.#`` -> ``KG/2627/976``.  This is the series the site
    used long before the bridge existed and it is left exactly as it is: the
    bridge never replaces it.

``the bridge series``
    ``C.ABBR./.FYC./.#`` -> ``CKG/2627/1``.  Only the target gets it and only
    as an **extra entry** in the list, so it can be picked by hand; the
    bridge sets it on every invoice it creates.  The ``C`` makes a bridged
    invoice unmistakable next to one of the site's own.

Usage::

    bench --site kreativ216 execute gravures_custom.bridge.setup_naming.apply
    bench --site kreativ316 execute gravures_custom.bridge.setup_naming.apply

The script is idempotent - it writes nothing when the values already match -
and it never runs on its own (there is no migrate hook for it), so it can
never change a site that nobody asked it to change.

The counter is not affected by any of this: Frappe keys ``tabSeries`` on the
*resolved* prefix, and both ``.ABBR./.YY.27/.#`` and ``.ABBR./.FYC./.#``
resolve to ``KG/2627/``, so swapping one for the other does not restart the
numbering.  The bridge series resolves to ``CKG/2627/`` and has its own
counter.
"""

import frappe
from frappe.custom.doctype.property_setter.property_setter import make_property_setter

# The site's own invoice series, exactly as it was before the bridge work.
BASE_OPTIONS = [
	"SINV-.YY.-",
	"SRET-.YY.-",
	"ACC-SINV-.YYYY.-",
	"ACC-SINV-RET-.YYYY.-",
	".ABBR./.YY.27/.#",
	"KG/2526/.#",
]
BASE_DEFAULT = ".ABBR./.YY.27/.#"

# The bridge's own invoice series.  The FYC part is the naming series variable
# that resolves to the financial year as two two digit years ("2627"), so the
# number rolls over on its own when the year changes.
BRIDGE_SERIES = "C.ABBR./.FYC./.#"

# The Sales Order series is site specific: the bridge copies the source's
# order number onto the target, so the target must never generate an order
# name inside the source's numbering space.
SOURCE_ORDER_SERIES = "KG2627.MM..####"
TARGET_ORDER_SERIES = "KG316.MM..####"

# site name -> (add the bridge series to the invoice options, order series)
SITE_SERIES = {
	"kreativ216": (False, SOURCE_ORDER_SERIES),
	"kreativ316": (True, TARGET_ORDER_SERIES),
}


def set_series(doctype, options, default):
	"""Set the options and the default of a doctype's naming series.

	The default has to be valid while the options are replaced, so the old
	default is kept in the list first and only then is the old option
	dropped.  Nothing is written when the values already match.

	Returns True when something was written.
	"""
	field = frappe.get_meta(doctype).get_field("naming_series")
	current_options = (field.options or "").split("\n")
	current_default = field.default or ""

	if current_options == options and current_default == default:
		return False

	if current_default and current_default not in options:
		make_property_setter(
			doctype, "naming_series", "options", "\n".join([current_default, *options]), "Text"
		)
	make_property_setter(doctype, "naming_series", "default", default, "Text")
	make_property_setter(doctype, "naming_series", "options", "\n".join(options), "Text")
	frappe.clear_cache(doctype=doctype)
	return True


def invoice_options(with_bridge_series):
	"""The site's own invoice options, with the bridge series added on top."""
	options = list(BASE_OPTIONS)
	if with_bridge_series and BRIDGE_SERIES not in options:
		options.insert(options.index(BASE_DEFAULT) + 1, BRIDGE_SERIES)
	return options


def apply():
	"""Apply the series of the current site.  Entry point for `bench execute`."""
	site = frappe.local.site
	setting = SITE_SERIES.get(site)

	if not setting:
		print(f"{site}: no series configured for this site - nothing was changed.")
		print(f"       add it to SITE_SERIES in gravures_custom/bridge/setup_naming.py")
		return

	with_bridge_series, order_series = setting

	changed_invoice = set_series("Sales Invoice", invoice_options(with_bridge_series), BASE_DEFAULT)
	changed_order = set_series("Sales Order", [order_series], order_series)

	frappe.db.commit()
	frappe.clear_cache()

	meta_invoice = frappe.get_meta("Sales Invoice")
	meta_order = frappe.get_meta("Sales Order")
	print(f"{site}:")
	print(f"   Sales Invoice options : {meta_invoice.get_naming_series_options()}")
	print(f"   Sales Invoice default : {meta_invoice.get_field('naming_series').default}")
	print(f"   Sales Order   options : {meta_order.get_naming_series_options()}")
	print(f"   Sales Order   default : {meta_order.get_field('naming_series').default}")
	print(f"   changed: Sales Invoice={changed_invoice}  Sales Order={changed_order}")
