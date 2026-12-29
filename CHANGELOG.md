# Changelog

## Unreleased

New:

- The plugin includes the NetBox device type library. Missing device types that it
  has are confirmed in one list and added with their ports. Others can be found
  with a search. No internet access is needed.

Fixed:

- Add Device Type is also available when rows have no device type, when the file
  has no such column, and when the name has several words and no number.
- Many new device types can be added together when their manufacturer is new too.
- A similar device type is no longer selected in advance when only a letter differs,
  because it is usually another model.
- A message is shown when a new device type needs a manufacturer that you do not
  have permission to add.

## 0.1.1 (2026-12-29)

Fixed:

- New Import opens when another plugin has one import page for several types,
  such as NetBox Custom Objects. Those types keep the import page of their own
  plugin.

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
- Misspelled column names are recognized, and a warning is shown when the values
  of a column do not fit its name.
- The sheets of an Excel file can be imported one after another, each with its own
  object type and columns.
- All rows are checked before anything is saved. A problem that affects many rows
  is shown once and corrected once.
- Suggested corrections are confirmed in one list, and missing locations are added
  together. Remarks in the wrong column can be moved to Comments.
- Missing sites, roles, device types and similar can be added with the import.
- A device or virtual machine can get its management interface, IP address and
  MAC address from the same row.
- Rows without problems can be imported first, and an import can be undone.
- The progress of a check, an import and an undo is shown while it runs.
- Column matches and corrections are remembered for files with the same columns.
- Excel templates, and a download of the rows with problems.
- Changes wait for approval when netbox-change-approval is installed.
