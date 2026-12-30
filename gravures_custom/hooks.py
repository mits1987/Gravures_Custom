app_name = "gravures_custom"
# "Gravures" rather than "Gravures Custom": the apps screen clips a long
# title to an ellipsis, and the tile reads better short. The module keeps the
# longer name.
app_title = "Gravures"
app_publisher = "Mitesh"
app_description = "Gravure engraving production, dispatch and the Kreativ Gravures data bridge"
app_email = "info@kreativ.com"
app_license = "license"

# Override the portal route to use gravures_custom's template.
# to_route must be "portal" (not "gravures_custom/portal") because set_template_path
# looks for www/<to_route>.html in each app. The actual file is www/portal.html.
website_route_rules = [
    {"from_route": "/portal", "to_route": "portal"}
]

# The app's mark on the apps screen. A plain SVG in `public/` is served from
# `/assets/gravures_custom/` through the symlink `sites/assets/gravures_custom`
# points at, so it needs no build step.
app_logo_url = "/assets/gravures_custom/img/gravures-logo.svg"

# Where the app's tile leads: the "Gravures Custom" workspace, which lists the
# app's doctypes and its dispatch reports. The workspace is named after the
# module, so its URL segment is the shell's segment too and the address bar
# stays `/desk/gravures-custom`.
app_home = "/desk/gravures-custom"

override_whitelisted_methods = {
    "frappe.core.doctype.user.user.switch_theme": "gravures_custom.overrides.switch_theme",
    "frappe.desk.doctype.number_card.number_card.get_result": "gravures_custom.overrides.number_card_get_result",
}

# Override Sales Order controller to add QR code/barcode generation methods
override_doctype_class = {
    "Sales Order": "gravures_custom.doctype.sales_order.sales_order.SalesOrder",
}

# A naming series part that resolves to the financial year of the document as
# two two digit years without a dash ("2627" for 2026-2027).  It lets the
# bridge's own invoice numbering ("C.ABBR./.FYC./.#" -> "CKG/2627/1") roll
# over automatically when the financial year changes, without the dash that
# ERPNext's own FY / TFY variables would add.
#
# The sites' own series (".ABBR./.YY.27/.#" -> "KG/2627/976") is left exactly
# as it is - the bridge only adds its own series to the target's list, it
# never replaces the series a site already uses.
naming_series_variables = {
    "FYC": "gravures_custom.bridge.naming.parse_fiscal_year_variable",
}

fixtures = [
    {
        "dt": "Custom Field",
        "filters": [["module", "=", "Gravures Custom"]]
    },
    {
        "dt": "Client Script",
        "filters": [["module", "=", "Gravures Custom"]]
    },
    {
        "dt": "Server Script",
        "filters": [["module", "=", "Gravures Custom"]]
    },
    {
        # The naming series of Sales Invoice and Sales Order are site specific:
        # the source numbers its orders "KG2627.MM..####" while the target has
        # to use "KG316.MM..####", because the bridge copies the source's order
        # number onto the target.  A fixture file is shared by every site, so
        # these four setters must never end up in it - otherwise the last
        # site that was exported wins and a later migrate renumbers the other
        # site.  They are applied with
        # `bench --site <site> execute gravures_custom.bridge.setup_naming.apply`
        # instead (see gravures_custom/bridge/setup_naming.py).
        "dt": "Property Setter",
        "filters": [
            ["module", "=", "Gravures Custom"],
            [
                "name",
                "not in",
                [
                    "Sales Invoice-naming_series-options",
                    "Sales Invoice-naming_series-default",
                    "Sales Order-naming_series-options",
                    "Sales Order-naming_series-default",
                ],
            ],
        ]
    },
    {
        "dt": "Report",
        "filters": [["module", "=", "Gravures Custom"]]
    },
    {
        # The Job Card print format is a site record (Print Format doctype),
        # not an app file, so without this fixture it only ever exists on the
        # site it was created on and the barcode never reaches the others.
        # It is selected by name + doc_type because its module is "Selling",
        # not "Gravures Custom", so a module filter would never match it.
        "dt": "Print Format",
        "filters": [["name", "=", "JobCard"], ["doc_type", "=", "Sales Order"]],
    },
]

# doctype_js = {
#    "Delivery Note": "public/js/delivery_note.js"
# }

page_template_apps = ["gravures_custom"]

# doc_events = {
#    "Sales Order": {
#        "onload": "gravures_custom.permissions.log_permission_check"
#    }
#   }

# KG bridge: master data sync + closed Sales Order -> invoice on the target site.
# The handlers are inert unless "KG Bridge Settings" enables this site as source.
doc_events = {
    "Customer": {
        "after_insert": "gravures_custom.bridge.events.on_customer_insert",
        "on_update": "gravures_custom.bridge.events.on_customer_update",
    },
    "Address": {
        "after_insert": "gravures_custom.bridge.events.on_address_insert",
        "on_update": "gravures_custom.bridge.events.on_address_update",
    },
    # Items follow the source so the item master on the target stays
    # identical. The target's tax template of a pinned item is left alone.
    "Item": {
        "on_update": "gravures_custom.bridge.events.on_item_update",
    },
    # on_change (not on_update): closing a Sales Order uses db_set() which only
    # fires before_change/on_change.
    "Sales Order": {
        "on_change": "gravures_custom.bridge.events.on_sales_order_change",
        # Stamp workflow date fields server-side. apply_workflow() always ends
        # in doc.save(), so this fires for the Desk action button and the
        # Scan App alike - one implementation instead of two.
        "on_update": "gravures_custom.workflow_events.stamp_workflow_date_fields",
    },
    # Aadhaar QR: keep the picture that is on show in step with the picture
    # the HR manager picked ("Photo Source"). Without this, changing the field
    # would leave the old picture on the employee.
    "Employee": {
        "validate": "gravures_custom.aadhaar.photos.sync_photo_source",
    },
}


# Apps
# ------------------

# required_apps = []

# Each item in the list will be shown as an app in the apps page
# add_to_apps_screen = [
# 	{
# 		"name": "gravures_custom",
# 		"logo": "/assets/gravures_custom/logo.png",
# 		"title": "Gravures Custom",
# 		"route": "/gravures_custom",
# 		"has_permission": "gravures_custom.api.permission.has_app_permission"
# 	}
# ]

# The app tile on the apps (desktop) screen and in the sidebar's app switcher.
# `logo` is read as a plain string here, unlike the `app_logo_url` hook, which
# the desk reads as a list.
add_to_apps_screen = [
	{
		"name": app_name,
		"logo": app_logo_url,
		"title": app_title,
		"route": app_home,
		# A tile that leads nowhere is worse than no tile: the check asks
		# whether this user can read anything the app opens on.
		"has_permission": "gravures_custom.api.permission.check_app_permission",
		"sequence_id": 3,
	}
]

# Includes in <head>
# ------------------

# include js, css files in header of desk.html
app_include_css = "/assets/gravures_custom/css/kreativ_theme.css"
# Cache busting: bump ?v= date when pushing JS changes through Cloudflare.
# Frappe v16 include_script() does NOT auto-append a version query, so we add it manually.
app_include_js = [
    "/assets/gravures_custom/js/kreativ_theme_toggle.js?v=20260720",
    # Renamed from kg_desk_filter.js: the old name is cached for a year at the
    # edge, so a change to it would never reach a browser that had seen it.
    "/assets/gravures_custom/js/kg_desk_filter_v2.js",
    "/assets/gravures_custom/js/print_guard.js?v=20260831",
]

# Login page environment marker: injects a "TESTING" banner on non-prod sites.
# Detection runs in gravures_custom.login_marker.update_website_context which
# keys off frappe.local.site (no DB state, restore-safe).
update_website_context = [
	"gravures_custom.login_marker.update_website_context",
]

# include js, css files in header of web template
# web_include_css = "/assets/gravures_custom/css/gravures_custom.css"
# web_include_js = "/assets/gravures_custom/js/gravures_custom.js"

# include custom scss in every website theme (without file extension ".scss")
# website_theme_scss = "gravures_custom/public/scss/website"

# include js, css files in header of web form
# webform_include_js = {"doctype": "public/js/doctype.js"}
# webform_include_css = {"doctype": "public/css/doctype.css"}

# include js in page
# page_js = {"page" : "public/js/file.js"}

# include js in doctype views
# doctype_js = {"doctype" : "public/js/doctype.js"}
# doctype_list_js = {"doctype" : "public/js/doctype_list.js"}
# doctype_tree_js = {"doctype" : "public/js/doctype_tree.js"}
# doctype_calendar_js = {"doctype" : "public/js/doctype_calendar.js"}

# Aadhaar QR: read the QR code on the Aadhaar letter / card and fill the
# Employee from it. The button only shows where "Aadhaar KYC Settings" is
# enabled, and both files are loaded for the Employee doctype only - a site
# without HR never loads them.
doctype_js = {
	"Employee": "public/js/employee_aadhaar_qr.js",
}
doctype_list_js = {
	"Employee": "public/js/employee_aadhaar_qr_list.js",
}

# Aadhaar QR: keep the picture that is on show in step with the picture the
# HR manager picked ("Photo Source"). Without this, changing the field would
# leave the old picture on the employee.
# (the Employee hook lives in the doc_events block above - a second
# doc_events assignment would replace the whole dict and drop the others)

# Svg Icons
# ------------------
# include app icons in desk
# app_include_icons = "gravures_custom/public/icons.svg"

# Home Pages
# ----------

# application home page (will override Website Settings)
# home_page = "login"

# website user home page (by Role)
# role_home_page = {
# 	"Role": "home_page"
# }

# Generators
# ----------

# automatically create page for each record of this doctype
# website_generators = ["Web Page"]

# Jinja
# ----------

# add methods and filters to jinja environment
# jinja = {
# 	"methods": "gravures_custom.utils.jinja_methods",
# 	"filters": "gravures_custom.utils.jinja_filters"
# }

# Installation
# ------------

# before_install = "gravures_custom.install.before_install"
# after_install = "gravures_custom.install.after_install"
#
# `tabPatch Log` looks like a log but it is the record of which patches have
# already been applied - an empty one makes Frappe treat every patch in
# every installed app as pending again (1047 of them on production). The
# Patch Log was cleared during a log cleanup on 2026-12-13, so this hook
# puts it back from an on-disk backup BEFORE the patch runner looks at it.
# See gravures_custom/patch_log_guard.py.
before_migrate = ["gravures_custom.patch_log_guard.restore_if_missing"]
after_migrate = [
    "gravures_custom.patches.pdf_generator_patch.apply_patch",
    "gravures_custom.patches.ensure_shopfloor_role_perms.ensure",
    "gravures_custom.patches.ensure_employee_checkin_allow_copy.ensure",
    # upstream ERPNext ships the bank statement import doctypes as
    # System Manager only, so the Accounts team cannot upload a PDF statement
    "gravures_custom.patches.ensure_bank_statement_import_perms.ensure",
    # every standard workspace ships with an empty roles list, which means
    # "visible to everyone"; restrict them to the functional roles
    "gravures_custom.patches.ensure_workspace_role_restrictions.ensure",
    # must run before cleanup_orphan_print_formats so the referenced print
    # format is already linked from Report.default_print_format
    "gravures_custom.patches.ensure_report_default_print_formats.execute",
    "gravures_custom.patches.cleanup_orphan_print_formats.execute",
    "gravures_custom.patches.fix_print_designer_null_settings.execute",
    # a null inside a Select filter ("status in [..., null]") makes the desk
    # raise '"" is not a valid Status.' when the card is clicked
    "gravures_custom.patches.fix_dashboard_status_filters.execute",
    # an icon name that is in none of the loaded sprites paints an empty svg
    # (the standard rows are re-imported by every migrate, so re-assert them)
    "gravures_custom.patches.fix_blank_icons.execute",
    # the Employee fields of the Aadhaar QR feature - only on a site where
    # "Aadhaar KYC Settings" is enabled
    "gravures_custom.patches.ensure_aadhaar_kyc_fields.ensure",
]

# Tell the desk whether the Aadhaar QR button may be shown on this site.
boot_session = ["gravures_custom.aadhaar.service.set_boot_flags"]

# Uninstallation
# ------------

# before_uninstall = "gravures_custom.uninstall.before_uninstall"
# after_uninstall = "gravures_custom.uninstall.after_uninstall"

# Integration Setup
# ------------------
# To set up dependencies/integrations with other apps
# Name of the app being installed is passed as an argument

# before_app_install = "gravures_custom.utils.before_app_install"
# after_app_install = "gravures_custom.utils.after_app_install"

# Integration Cleanup
# -------------------
# To clean up dependencies/integrations with other apps
# Name of the app being uninstalled is passed as an argument

# before_app_uninstall = "gravures_custom.utils.before_app_uninstall"
# after_app_uninstall = "gravures_custom.utils.after_app_uninstall"

# Desk Notifications
# ------------------
# See frappe.core.notifications.get_notification_config

# notification_config = "gravures_custom.notifications.get_notification_config"

# Permissions
# -----------
# Permissions evaluated in scripted ways

# permission_query_conditions = {
# 	"Event": "frappe.desk.doctype.event.event.get_permission_query_conditions",
# }
#
# has_permission = {
# 	"Event": "frappe.desk.doctype.event.event.has_permission",
# }

# DocType Class
# ---------------
# Override standard doctype classes

# override_doctype_class = {
# 	"ToDo": "custom_app.overrides.CustomToDo"
# }

# Document Events
# ---------------
# Hook on document methods and events

# doc_events = {
# 	"*": {
# 		"on_update": "method",
# 		"on_cancel": "method",
# 		"on_trash": "method"
# 	}
# }

# Scheduled Tasks
# ---------------

scheduler_events = {
	"hourly": [
		"gravures_custom.api.e_invoice_recovery.recover_all_missing_logs",
		"gravures_custom.bridge.reconcile.reconcile_bridge",
	],
	# Trashes offsite backups older than the retention window in the site's
	# own Google Drive folder.  The external Apps Script that used to do
	# this only knows kreativ216's folder, and it cannot be edited from this
	# bench (the OAuth token lacks the drive.scripts scope).  See
	# gravures_custom/drive_backup_retention.py.
	"daily": [
		"gravures_custom.drive_backup_retention.prune_old_backups",
		# Prunes the "Deleted Document" archive with a per-doctype window:
		# system artefacts after 30 days, business documents after 5 years.
		# It never touches tabVersion (the what/who/when-changed history)
		# or tabComment.  See gravures_custom/deleted_document_retention.py.
		"gravures_custom.deleted_document_retention.prune_deleted_documents",
	],
}

# Testing
# -------

# before_tests = "gravures_custom.install.before_tests"

# Overriding Methods
# ------------------------------
#
# override_whitelisted_methods = {
# 	"frappe.desk.doctype.event.event.get_events": "gravures_custom.event.get_events"
# }
#
# each overriding function accepts a `data` argument;
# generated from the base implementation of the doctype dashboard,
# along with any modifications made in other Frappe apps
# override_doctype_dashboards = {
# 	"Task": "gravures_custom.task.get_dashboard_data"
# }

# exempt linked doctypes from being automatically cancelled
#
# auto_cancel_exempted_doctypes = ["Auto Repeat"]

# Ignore links to specified DocTypes when deleting documents
# -----------------------------------------------------------

# ignore_links_on_delete = ["Communication", "ToDo"]

# Request Events
# ----------------
# before_request = ["gravures_custom.utils.before_request"]
# after_request = ["gravures_custom.utils.after_request"]

# Job Events
# ----------
# before_job = ["gravures_custom.utils.before_job"]
# after_job = ["gravures_custom.utils.after_job"]

# User Data Protection
# --------------------

# user_data_fields = [
# 	{
# 		"doctype": "{doctype_1}",
# 		"filter_by": "{filter_by}",
# 		"redact_fields": ["{field_1}", "{field_2}"],
# 		"partial": 1,
# 	},
# 	{
# 		"doctype": "{doctype_2}",
# 		"filter_by": "{filter_by}",
# 		"partial": 1,
# 	},
# 	{
# 		"doctype": "{doctype_3}",
# 		"strict": False,
# 	},
# 	{
# 		"doctype": "{doctype_4}"
# 	}
# ]

# Authentication and authorization
# --------------------------------

# auth_hooks = [
# 	"gravures_custom.auth.validate"
# ]

# Automatically update python controller files with type annotations for this app.
# export_python_type_annotations = True

# default_log_clearing_doctypes = {
# 	"Logging DocType Name": 30  # days to retain logs
# }


#doc_events = {
#    "Email Queue": {
#        "before_insert": "gravures_custom.overrides.email_queue.after_insert_email"
#    }
#}


