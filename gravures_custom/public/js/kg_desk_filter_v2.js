/* KG Desk — hide icons the factory floor doesn't need.
 *
 * This filter belongs to the retired "Desktop Icons" grid: that grid showed a
 * tile for every module in the desk, and the shop floor only ever needs
 * Frappe HR (Attendance), so everything else was hidden.
 *
 * The v16 "Apps" screen shows one tile per app instead, and it already leaves
 * out the apps a user cannot open -- `add_to_apps_screen` carries a
 * `has_permission` hook, and the desk drops the tile when it says no. So there
 * is nothing left for this script to decide there, and leaving it in place
 * only took tiles away from users who could legitimately use them.
 *
 * Worse, its selector was every `/desk/` link in the main area, which on a
 * workspace page is that workspace's own cards. The Gravures app's landing
 * page lost its links to it.
 *
 * So the filter runs on the icon grid only, and only on that grid's tiles.
 * The apps screen is left to the desk, which knows who may open what.
 */

(function () {
	/* Kept on the icon grid: the shop floor's own entries. */
	const ALLOWED_IDS = [
		"frappe hr",
		"attendance",
		"kreativ attendance",
		"home",
		"gravures",
	];

	function icon_grid_mode() {
		return (
			typeof frappe !== "undefined" &&
			frappe.boot &&
			frappe.boot.desktop_page === "Desktop Icons"
		);
	}

	function hideTiles() {
		if (!icon_grid_mode()) return;

		/* The icon grid's tiles carry the label in `data-id`. The apps screen's
		   tiles do not, so this cannot reach them. */
		var tiles = document.querySelectorAll(".desktop-icon[data-id]");
		if (!tiles.length) return;

		tiles.forEach(function (tile) {
			var label = (tile.getAttribute("data-id") || "").trim().toLowerCase();

			var keep = ALLOWED_IDS.some(function (a) {
				return label.indexOf(a) !== -1;
			});

			if (keep) return;

			tile.style.display = "none";
		});
	}

	function schedule() {
		setTimeout(hideTiles, 500);
	}

	if (document.readyState === "loading") {
		document.addEventListener("DOMContentLoaded", schedule);
	} else {
		schedule();
	}

	/* The desk is an SPA: the grid is rendered after the first timer fires,
	   and a route change renders it again. */
	if (typeof frappe !== "undefined" && frappe.router && frappe.router.on) {
		frappe.router.on("change", schedule);
	}
})();
