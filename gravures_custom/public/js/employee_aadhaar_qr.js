// ---------------------------------------------------------------------------
// Scan Aadhaar QR on an Employee.
//
// The operator photographs the large QR code printed on the Aadhaar letter /
// card (or on the e-Aadhaar PDF).  The picture is scaled down in the browser
// and sent to the server, which reads the QR code, checks UIDAI's signature
// and shows what it found.  Nothing is written to the Employee until the
// operator presses "Update / Verify".
//
// The phone number and the e-mail address cannot be read out of a Secure QR
// (UIDAI only stores a hash of them), so they are typed in and checked
// against that hash before they are saved.
//
// The whole feature is switched off unless "Aadhaar KYC Settings" is enabled
// on the site - `frappe.boot.aadhaar_kyc_enabled` is set by the server.
// ---------------------------------------------------------------------------

frappe.ui.form.on("Employee", {
	refresh: function (frm) {
		if (!frappe.boot.aadhaar_kyc_enabled) return;
		if (frm.is_new()) return;
		if (!frm.has_perm("write")) return;

		frm.add_custom_button(__("Scan Aadhaar QR"), function () {
			open_aadhaar_scanner(frm);
		}).addClass("btn-primary");

		frm.add_custom_button(__("Choose Photo"), function () {
			open_photo_chooser(frm);
		});

		show_photo_thumbnails(frm);

		// opened from the Employee list ("Scan Aadhaar QR" there)
		if (frappe.aadhaar_scan_employee === frm.doc.name) {
			frappe.aadhaar_scan_employee = null;
			setTimeout(function () {
				open_aadhaar_scanner(frm);
			}, 400);
		}
	},

	// the HR manager picked another picture - put it on show right away
	photo_source: function (frm) {
		if (!frappe.boot.aadhaar_kyc_enabled) return;
		if (frm.is_new()) return;

		const source = frm.doc.photo_source;
		if (!source) return;

		frappe
			.call({
				method: "gravures_custom.aadhaar.service.set_photo_source",
				args: { employee: frm.doc.name, source: source },
			})
			.then((r) => show_photo(frm, r && r.message))
			.catch(() => frm.reload_doc());
	},
});

// Put the picture the server chose on show in the form.  The form is not
// reloaded on purpose: the manager may still have other changes open, and
// reloading would throw them away.
function show_photo(frm, message) {
	if (!message) return;

	frm.doc.photo_source = message.photo_source;
	frm.doc.image = message.image;

	frm.refresh_field("image");
	swap_picture_on_show(frm, message);
	show_photo_thumbnails(frm);
}

// The picture that is on show is shown in the sidebar and as the small
// picture next to the employee's name.  Both are swapped for the picture the
// server chose.  The two pictures that are kept (the Aadhaar one and the
// device one) are left alone - they are the point of the chooser.
function swap_picture_on_show(frm, message) {
	const known = Object.values(message.available || {}).filter(Boolean);
	if (!message.image || !known.length) return;

	$(document)
		.find("img")
		.not('[data-fieldname="aadhaar_photo"] img, [data-fieldname="zkteco_photo"] img')
		.each(function () {
			const src = $(this).attr("src") || "";
			if (known.some((url) => src.indexOf(url) !== -1)) {
				$(this).attr("src", message.image);
			}
		});
}

// A read only "Attach Image" field shows nothing but the file name.  Both
// pictures of an employee are worth seeing, so they are shown as pictures.
function show_photo_thumbnails(frm) {
	for (const field of ["aadhaar_photo", "zkteco_photo"]) {
		const url = frm.doc[field];
		const wrapper = frm.fields_dict[field] && frm.fields_dict[field].$wrapper;
		if (!wrapper || !wrapper.length) continue;

		const value = wrapper.find(".control-value").first();
		if (!value.length) continue;

		if (!url) {
			value.html(`<span class="text-muted small">${__("No picture")}</span>`);
			continue;
		}
		value.html(
			`<a href="${url}" target="_blank">
				<img src="${url}" style="max-height:120px;border:1px solid var(--border-color);border-radius:6px" />
			</a>`
		);
	}
}

// Both pictures of an employee are kept - the Aadhaar one and the one the
// attendance device has.  This shows them side by side and lets the HR
// manager decide which one is the official picture.
function open_photo_chooser(frm) {
	const doc = frm.doc;
	const candidates = [
		{ source: "Aadhaar", label: __("Aadhaar photo"), url: doc.aadhaar_photo || "" },
		{ source: "ZKTeco", label: __("Device photo (ZKTeco)"), url: doc.zkteco_photo || "" },
	];

	let html = `<p class="text-muted small">${__(
		"Both pictures are kept. Choose the one that should be shown for this employee."
	)}</p><div class="row">`;

	for (const candidate of candidates) {
		html += `<div class="col-sm-6 text-center" style="margin-bottom:12px">
			<div style="font-weight:600;margin-bottom:6px">${frappe.utils.escape_html(candidate.label)}</div>`;
		if (candidate.url) {
			html += `<img src="${candidate.url}" style="max-height:220px;border:1px solid var(--border-color);border-radius:6px" />`;
		} else {
			html += `<div class="text-muted" style="padding:40px 10px;border:1px dashed var(--border-color);border-radius:6px">${__(
				"No picture"
			)}</div>`;
		}
		html += `<div style="margin-top:8px">
			<button type="button" class="btn btn-sm btn-default aadhaar-pick-photo"
				data-source="${candidate.source}" ${candidate.url ? "" : "disabled"}>${__("Use this one")}</button>
		</div></div>`;
	}
	html += "</div>";

	const dialog = new frappe.ui.Dialog({
		title: __("Choose the employee's photo"),
		size: "large",
		fields: [{ fieldtype: "HTML", fieldname: "pictures", options: html }],
		primary_action_label: __("Close"),
		primary_action: () => dialog.hide(),
	});

	dialog.show();

	dialog.fields_dict.pictures.$wrapper.find(".aadhaar-pick-photo").on("click", function () {
		const source = this.dataset.source;
		frappe
			.call({
				method: "gravures_custom.aadhaar.service.set_photo_source",
				args: { employee: doc.name, source: source },
			})
			.then((r) => {
				dialog.hide();
				frappe.msgprint({
					title: __("Photo"),
					indicator: "green",
					message: __("The photo was changed."),
				});
				show_photo(frm, r && r.message);
			})
			.catch(() => {});
	});
}

function open_aadhaar_scanner(frm) {
	const dialog = new frappe.ui.Dialog({
		title: __("Scan Aadhaar QR"),
		fields: [
			{
				fieldtype: "HTML",
				fieldname: "intro",
				options: `
					<p>${__("Take a photo of the large QR code on the Aadhaar letter or card, or choose a picture of it.")}</p>
					<p class="text-muted small">${__("The QR code must fill most of the photo, straight on and in good light. The QR code is read and checked on this server. Nothing is sent to UIDAI, and nothing is saved yet.")}</p>
					<div>
						<button type="button" class="btn btn-primary" id="aadhaar-qr-take-photo">${__("Take a photo")}</button>
						<button type="button" class="btn btn-default" id="aadhaar-qr-choose-picture">${__("Choose a picture")}</button>
					</div>
					<input type="file" id="aadhaar-qr-camera" accept="image/*" capture="environment" style="position:absolute;left:-9999px;width:1px;height:1px;opacity:0;" />
					<input type="file" id="aadhaar-qr-file" accept="image/*" style="position:absolute;left:-9999px;width:1px;height:1px;opacity:0;" />
					<div id="aadhaar-qr-preview" style="margin-top:10px"></div>
					<div id="aadhaar-qr-status" class="small text-muted" style="margin-top:8px"></div>`,
			},
		],
		primary_action_label: __("Close"),
		primary_action: () => dialog.hide(),
	});

	dialog.show();

	const wrapper = dialog.fields_dict.intro.$wrapper;
	// two inputs: one opens the camera straight away, the other opens the
	// gallery / file list - on Android the "capture" attribute hides the
	// gallery, so the operator must have both
	wrapper.find("#aadhaar-qr-take-photo").on("click", () => wrapper.find("#aadhaar-qr-camera").trigger("click"));
	wrapper.find("#aadhaar-qr-choose-picture").on("click", () => wrapper.find("#aadhaar-qr-file").trigger("click"));

	wrapper.find("#aadhaar-qr-camera, #aadhaar-qr-file").on("change", function () {
		const file = this.files && this.files[0];
		if (file) read_aadhaar_qr(frm, dialog, file);
	});
}

function read_aadhaar_qr(frm, dialog, file) {
	const wrapper = dialog.fields_dict.intro.$wrapper;
	const status = wrapper.find("#aadhaar-qr-status");
	status.html(`<span class="text-muted">${__("Reading the QR code...")}</span>`);

	downscale_image(file)
		.then((data_url) => {
			// show the operator what was actually captured
			wrapper
				.find("#aadhaar-qr-preview")
				.html(
					`<img src="${data_url}" style="max-height:140px;border:1px solid var(--border-color);border-radius:6px" />`
				);
			return frappe.call({
				method: "gravures_custom.aadhaar.service.scan_qr",
				args: {
					image_base64: data_url,
					employee: frm.doc.name,
				},
			});
		})
		.then((response) => {
			const result = response.message || {};
			if (!result.ok) {
				show_scan_error(status, result.error);
				return;
			}
			dialog.hide();
			show_aadhaar_preview(frm, result);
		})
		.catch((error) => {
			show_scan_error(status, (error && error.message) || __("The QR code could not be read."));
		});
}

function show_scan_error(status, message) {
	status.html(
		`<span class="text-danger">${frappe.utils.escape_html(message || __("The QR code could not be read."))}</span>`
	);
}

function show_aadhaar_preview(frm, result) {
	const preview = result.preview || {};
	const doc = frm.doc;

	const rows = [
		[__("Name on Aadhaar"), preview.name, doc.employee_name],
		[__("Date of Birth"), preview.dob, doc.date_of_birth],
		[__("Gender"), preview.gender, doc.gender],
		[__("Address"), preview.address, doc.current_address],
		[__("Aadhaar (last 4)"), preview.aadhaar_last4, ""],
	];

	let html = `<table class="table table-bordered" style="margin-bottom:0">
		<thead><tr><th style="width:32%"></th><th>${__("On the Aadhaar")}</th><th>${__("On file")}</th></tr></thead><tbody>`;
	for (const row of rows) {
		html += `<tr><td><strong>${frappe.utils.escape_html(row[0] || "")}</strong></td>
			<td>${frappe.utils.escape_html(row[1] || "-")}</td>
			<td class="text-muted">${frappe.utils.escape_html(row[2] || "-")}</td></tr>`;
	}
	html += "</tbody></table>";

	html += `<div class="small text-muted" style="margin-top:8px">`;
	html += preview.verified
		? `${__("Signature checked against UIDAI's certificate")} (${frappe.utils.escape_html(preview.signer || "")})`
		: `<span class="text-warning">${__("This QR code carries no valid UIDAI signature")}</span>`;
	if (preview.signed_at) {
		html += ` &middot; ${__("QR generated on")} ${frappe.utils.escape_html(preview.signed_at)}`;
	}
	html += `</div>`;

	if (preview.photo) {
		html += `<div style="margin-top:10px;text-align:center">
			<img src="${preview.photo}" style="max-height:140px;border:1px solid var(--border-color);border-radius:6px" />
		</div>`;
	} else {
		html += `<div class="small text-muted" style="margin-top:8px">${__("This QR code does not carry a photo.")}</div>`;
	}

	const phone_hint = preview.mobile_hash_present
		? __("Type the number of the employee. It is checked against the Aadhaar record before it is saved.")
		: __("This Aadhaar has no registered mobile number, so the number cannot be checked.");
	const email_hint = preview.email_hash_present
		? __("Type the e-mail address of the employee. It is checked against the Aadhaar record before it is saved.")
		: __("This Aadhaar has no registered e-mail address, so the address cannot be checked.");

	const dialog = new frappe.ui.Dialog({
		title: __("Aadhaar Details"),
		size: "large",
		fields: [
			{ fieldtype: "HTML", fieldname: "preview", options: html },
			{ fieldtype: "Section Break", label: __("Contact details") },
			{
				fieldname: "phone",
				fieldtype: "Data",
				label: __("Mobile"),
				default: doc.cell_number || "",
				description: phone_hint,
			},
			{
				fieldname: "email",
				fieldtype: "Data",
				label: __("Personal Email"),
				options: "Email",
				default: doc.personal_email || "",
				description: email_hint,
			},
		],
		primary_action_label: __("Update / Verify"),
		primary_action: (args) => {
			frappe
				.call({
					method: "gravures_custom.aadhaar.service.update_employee",
					args: {
						employee: doc.name,
						token: result.token,
						phone: args.phone,
						email: args.email,
					},
				})
				.then((response) => {
					const out = response.message || {};
					dialog.hide();
					frappe.msgprint({
						title: __("Aadhaar QR"),
						indicator: "green",
						message: build_update_message(out),
					});
					frm.reload_doc();
				});
		},
	});

	dialog.show();
}

function build_update_message(out) {
	let message = __("The Employee was updated from the Aadhaar QR.");
	if (out.updated && out.updated.length) {
		message += `<br><br><strong>${__("Updated")}:</strong> ${frappe.utils.escape_html(out.updated.join(", "))}`;
	}
	if (out.skipped && out.skipped.length) {
		message += `<br><br><strong>${__("Not saved")}:</strong><br>${out.skipped
			.map((line) => `&bull; ${frappe.utils.escape_html(line)}`)
			.join("<br>")}`;
	}
	if (out.warnings && out.warnings.length) {
		message += `<br><br><strong>${__("Please note")}:</strong><br>${out.warnings
			.map((line) => `&bull; ${frappe.utils.escape_html(line)}`)
			.join("<br>")}`;
	}
	return message;
}

// Scale the photo down in the browser: a full size phone picture is several
// megabytes and the QR code itself is never more than a few centimetres.
// The Aadhaar QR is very dense (177x177 modules), so the picture must not be
// shrunk too much - 2400 px still reads every module of a phone photo.
function downscale_image(file, max_size, quality) {
	max_size = max_size || 2400;
	quality = quality || 0.9;

	return load_image_source(file).then((source) => {
		const width = source.width || source.naturalWidth;
		const height = source.height || source.naturalHeight;
		const scale = Math.min(1, max_size / Math.max(width, height));
		const canvas = document.createElement("canvas");
		canvas.width = Math.round(width * scale);
		canvas.height = Math.round(height * scale);
		canvas.getContext("2d").drawImage(source, 0, 0, canvas.width, canvas.height);
		return canvas.toDataURL("image/jpeg", quality);
	});
}

function load_image_source(file) {
	// createImageBitmap with "from-image" applies the rotation the phone
	// camera stored in the EXIF data, which the server cannot do any more
	// once the picture has been re-encoded here.
	if (window.createImageBitmap) {
		return createImageBitmap(file, { imageOrientation: "from-image" })
			.catch(() => load_image_element(file))
			.then((bitmap) => {
				if (bitmap && bitmap.width) return bitmap;
				return load_image_element(file);
			});
	}
	return load_image_element(file);
}

function load_image_element(file) {
	return new Promise((resolve, reject) => {
		const reader = new FileReader();
		reader.onload = () => {
			const image = new Image();
			image.onload = () => resolve(image);
			image.onerror = () => reject(new Error(__("The image could not be read.")));
			image.src = reader.result;
		};
		reader.onerror = () => reject(new Error(__("The image could not be read.")));
		reader.readAsDataURL(file);
	});
}
