// ---------------------------------------------------------------------------
// "Scan Aadhaar QR" on the Employee list.
//
// The list picks the employee and opens that employee's form with the scanner
// already waiting, so the actual work happens in one place
// (public/js/employee_aadhaar_qr.js).
//
// The hook is registered for the Employee list only, so a site without the
// Employee doctype never loads this file and can never fail on it.
// ---------------------------------------------------------------------------

(function () {
	if (!frappe.listview_settings) {
		frappe.listview_settings = {};
	}

	// do not throw away what another app has set for the Employee list
	const settings = (frappe.listview_settings["Employee"] = frappe.listview_settings["Employee"] || {});
	const previous_onload = settings.onload;

	settings.onload = function (list_view) {
		if (previous_onload) {
			previous_onload.call(this, list_view);
		}

		if (!frappe.boot.aadhaar_kyc_enabled) return;

		list_view.page.add_inner_button(__("Scan Aadhaar QR"), function () {
			const dialog = new frappe.ui.Dialog({
				title: __("Scan Aadhaar QR"),
				fields: [
					{
						fieldname: "employee",
						fieldtype: "Link",
						label: __("Employee"),
						options: "Employee",
						reqd: 1,
					},
				],
				primary_action_label: __("Open"),
				primary_action: () => {
					const employee = dialog.get_value("employee");
					if (!employee) return;
					dialog.hide();
					frappe.aadhaar_scan_employee = employee;
					frappe.set_route("Form", "Employee", employee);
				},
			});
			dialog.show();
		});
	};
})();
