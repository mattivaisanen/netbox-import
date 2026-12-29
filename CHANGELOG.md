# Changelog

## Unreleased

New:

- The rows on Check Rows can be searched, and filtered by values such as site,
  role and status.
- **Show Rows** is available for every problem, also when it affects only a few
  rows.
- The filter is kept when a row is edited or a problem is corrected.

Changed:

- Check Rows has a **Skip Row** button on every row, next to the pencil. Skipped
  rows are gray and have **Include Row** instead.

- Columns that do not fit a NetBox field are added to Comments, with the column
  name before each value. You can change this for each column. Columns that only
  number the rows are not imported.

Changed:

- New Import asks for the object type first. The Excel template uses the same
  selection.
- Match Columns shows the object type, with a link to change it.
- Interfaces of devices and of virtual machines have different names in the list
  of object types.

Fixed:

- The list of NetBox fields on Match Columns is no longer cut off at the end of
  the table.
- Lists of devices with few columns are no longer suggested as virtual machines.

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
