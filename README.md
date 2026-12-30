# Gravures Custom

Custom business logic and extensions for Kreativ Gravures ERPNext.

## Overview

Core customizations and business logic for Kreativ Gravures operations.

## Features

- Custom Sales Order workflow (7-state)
- Fabrication date stamping (native + fallback hook)
- Shop-floor workflow permissions
- Customer portal (Order Status)
- Job Card barcode print format
- Dashboard status filters
- Sidebar icon fixes
- Workspace role restrictions
- Bank accounts (KOTAK, AU Small Finance)

## Key Customizations

### Sales Order Workflow
- 7 states: Draft → Artwork → Fabrication → Engraving → Proofing → Dispatch → Completed
- Custom actions with native date stamping
- Shop-floor permissions (Address read + Item read required)

### Shop-floor Integration
- Scan App integration (camera + PWA)
- Workflow transitions via mobile
- Real-time status updates

### Customer Portal
- Order Status page (6-month Insights dashboard)
- Customer role permissions (Sales Order permlevel 5/7)
- Wide layout option per site

## Installation

```bash
bench get-app gravures_custom
bench --site <site> install-app gravures_custom
bench --site <site> migrate
```

## Key Files

| File | Purpose |
|------|---------|
| `gravures_custom/hooks.py` | App hooks, overrides, scheduler |
| `gravures_custom/patches/` | Data patches, migrations |
| `gravures_custom/overrides/` | DocType overrides |
| `gravures_custom/public/` | Public assets |
| `gravures_custom/www/` | Web pages (customer portal) |

## Key Patches

- `ensure_shopfloor_role_perms.py` - Shop-floor permissions (Address + Item read)
- `ensure_bank_statement_import_perms.py` - Bank statement import perms
- `fix_blank_icons.py` - Sidebar icon fixes
- `fix_dashboard_status_filters.py` - Dashboard filter fixes
- `fix_workspace_icons.py` - Workspace icon fixes
- `ensure_report_default_print_formats.py` - Report print formats

## Key DocTypes

- **Sales Order** - Custom workflow, date stamping
- **Customer** - Portal permissions
- **Sales Invoice** - Custom fields
- **Job Card** - Barcode print format
- **Work Order** - Custom fields

## Integration

- **OpenWA** (WhatsApp) via `kreativ_notification`
- **Scan App** (shop-floor scanning)
- **ZKTeco** (attendance via `kreativ_attendance`)
- **OpenWA** for WhatsApp notifications

## Development

```bash
bench get-app gravures_custom https://github.com/kreativgravures/gravures_custom
bench --site <site> install-app gravures_custom
bench --site <site> migrate
bench --site <site> clear-cache
bench restart
```

## Key Repositories

- Main: https://github.com/kreativgravures/Gravures_Custom
- Issues: GitHub Issues

---

*Last updated: 2026-12-16*