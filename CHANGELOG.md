# Changelog

## 0.1.0 (2026-12-23)

New:

- Import from Excel, CSV, JSON, YAML or pasted cells, for every type that
  NetBox can import.
- The Import buttons and menu icons of NetBox open this plugin. The setting
  `replace_netbox_import` turns this off.
- Files from NetBox data sources, and device type files with interfaces and
  other parts.
- Columns are matched to NetBox fields by their names and values, in English,
  Finnish and NetBox's own languages.
- All rows are checked before anything is saved. A problem that affects many rows
  is shown once and corrected once.
- Suggested corrections are confirmed in one list, and missing locations are added
  together. Remarks in the wrong column can be moved to Comments.
- Missing sites, roles, device types and similar can be added with the import.
- A device or virtual machine can get its management interface, IP address and
  MAC address from the same row.
- Rows without problems can be imported first, and an import can be undone.
- Column matches and corrections are remembered for files with the same columns.
- Excel templates, and a download of the rows with problems.
- Changes wait for approval when netbox-change-approval is installed.
