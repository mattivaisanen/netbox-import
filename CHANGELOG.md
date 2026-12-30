# Changelog

## 0.13.0 (2026-12-30)

New:

- With netbox-change-approval, the result page and Check Rows say when rows were rejected,
  by whom and why. Rejected rows cannot be sent again.
- Rows that were sent back for changes can be corrected with **Revise Rows**. Importing them
  sends a new request, which replaces the one that was sent back. Withdrawn rows can be
  corrected too.
- **Show Requests** on the result page opens the change requests of the import.

Changed:

- The result page has a separate count for objects that are waiting for approval.
- **Undo Import** is shown when none of the changes are waiting for approval.

Fixed:

- Rows that are waiting for approval are no longer counted as imported.
- Rejected rows are no longer described as rows with problems, and objects that were removed
  by a rejection are no longer listed as added.
- An import can be undone when some of its rows were rejected.
- Adding a config template on Check Rows caused a server error on NetBox 4.7.0 and 4.7.1.

## 0.12.0 (2026-12-30)

New:

- Every object that a device refers to can be added on Check Rows with the permission for it.
  Tags, parent devices, device bays, clusters without an existing cluster type and config
  templates could not be added before.
- The form for a new object has all its fields, such as the group, description and users of
  an owner. Fields that are seldom needed are under "Additional fields".
- An object that a new object refers to can be added in the same form by its name, for
  example a new group for a new owner.
- **Add With Details** gives many missing objects the same values, for example one group for
  all new owners.
- The name of a new object can be entered in Edit Row, Edit Rows and "Add Values to Every
  Row". It can then be added on Check Rows.

Fixed:

- Names of three or more words were reported as other text for tenants, sites, roles,
  platforms and other objects, and could not be added. For locations and racks, such a text
  can now be used as the name.

## 0.11.0 (2026-12-30)

New:

- The size of a missing prefix can be corrected in the list on Check Rows. The IP addresses
  in the file can get the mask of the prefix instead of their own.
- A prefix that was added on Check Rows can be edited until the first rows are imported.

## 0.10.0 (2026-12-30)

New:

- Prefixes that NetBox does not have for the IP addresses in a file can be added on
  Check Rows. The size comes from the mask in the file, and the site is suggested when
  all rows have the same one. The VLAN can be selected too, so that new management
  interfaces are named after it.
- Owners that NetBox does not have can be added on Check Rows.
- Check Rows notices changes in NetBox. When you add a missing site in another tab and
  return, the rows are checked again.

Changed:

- Rows are checked again automatically after every correction, also in large files. The
  **Check Again** button is no longer needed. You can continue to work during the check.
- Corrections update the Check Rows page in place instead of loading it again.
- Excel files are read with much less memory. A file with many sheets, many blank
  formatted cells or large merged areas could use all memory of the server.
- A file that contains too much data to be read safely is rejected with a message. This also
  applies to CSV, JSON and YAML files. See [Large files](docs/configuration.md#large-files).
- If a sheet has too many rows, the message shows the number of a row that is beyond the limit.
- Check Rows, the background worker and the download of rows with problems use less memory.

Fixed:

- A CSV file with a very long line caused a server error.
- An owner with a name of three or more words was reported as other text.
- Check Rows no longer says that a permission is missing when a type cannot be added
  there for another reason.

## 0.9.0 (2026-12-29)

New:

- On Match Columns, names, serial numbers, asset tags and other short texts can be
  changed to uppercase or lowercase.
- The domain can be removed from the names of devices and virtual machines. The full
  name can be saved as the DNS name.

## 0.8.0 (2026-12-29)

Changed:

- "Values For All Rows" on Match Columns is now a card of its own below the columns,
  called "Add Values to Every Row". **Add Field** adds a line with a field and its
  value. Each line shows which rows get the value.
- If the file has a column for the selected field, the value is used for the blank
  cells. Existing objects keep the value that they have in NetBox.

Fixed:

- Selecting a field under "Values For All Rows" had no effect, because the field for
  the value did not appear.
- A value for every row no longer replaces a field that was cleared in Edit Row.

## 0.7.0 (2026-12-29)

New:

- Several rows can be edited together on Check Rows. Select the rows, or all rows that
  the filter finds, and set the site, device type, role or other fields for all of them.
  Fields that are not changed keep the value of each row.

Fixed:

- A value that is entered in Edit Row is used, also when the field was left blank for
  that row before.

## 0.6.0 (2026-12-29)

New:

- A new management interface is named after the VLAN of the prefix that contains its
  IP address, such as Vlan100, and has the type Virtual. Check Rows shows the name. A
  name in the file is always used first. To keep one name for all rows, select
  "Always use the default name" on Match Columns.

## 0.5.0 (2026-12-29)

New:

- The arrow next to the row number on Check Rows shows all columns of the row as they
  are in the file, including columns that are not imported. The row stays open when
  the list is updated. **Edit Row** has the same list under **All columns in the file**.

## 0.4.1 (2026-12-29)

Fixed:

- Files with more than 50 rows no longer fail with "'NetBoxFakeRequest' object has no
  attribute 'content_type'" when another plugin reads the content type of the request.

## 0.4.0 (2026-12-29)

New:

- A list of devices or virtual machines can have a column with DNS names. The name
  is saved on the management IP address of the same row. Rows without an IP address
  use the primary IP address in NetBox. If there is none, the name is added to
  Comments.

## 0.3.3 (2026-12-29)

Changed:

- A row that is skipped or included stays in the list until another tab or page is
  opened, also under Problems. The rows below it no longer move up.

Fixed:

- Nothing flickers when a row is skipped or included. The button and the columns keep
  their width, and the rest of the page is not drawn again.
- In files with more than 50 rows, rows that are skipped from the list of problems are
  shown as skipped at once.
- A value that was typed or selected in another problem is kept when a row is skipped.

## 0.3.2 (2026-12-29)

New:

- A new device type can be added from Edit Row. If the device type library has it,
  it is in the list. Otherwise, **Save Row And Add Device Type** opens the form with
  the search.
- If a new object already exists, it can be used for the rows with one button.
- The device type library is also searched when a device type in the file starts with
  the full name of the manufacturer.

Fixed:

- **Cancel** works when the form to add or select an object is on its own page, for
  example after an error.
- The form to add an object does not select the first manufacturer in the list when
  the file has none.
- The first click on Save Row works after a value is selected in a list. The button
  moved, so the click was lost.
- Enter in a field of Edit Row saves the row. It skipped the row before.

## 0.3.1 (2026-12-29)

Changed:

- Skipping, including or editing a row on Check Rows updates the list in place.
  The page does not load again, and the list keeps its position, also sideways.
- Rows without a device type are shown separately for each manufacturer.
- A new site, role or other required object can also be added for rows that have none.

Fixed:

- Sites, roles, device types and other objects that are added in Check Rows can be
  selected for the rows that have none, and in Edit Row.
- The first click on Use For Rows works. The button moved to another line when a value
  was selected, so the click was lost.
- A device type that is selected or added for rows without one is also used when
  the rows have another manufacturer or a different spelling of it.

## 0.3.0 (2026-12-29)

New:

- The filter on Check Rows also finds values in columns that are not imported.
- All rows that the filter finds can be skipped with one button. This can be
  undone.
- A street address in the Site or Location column is compared with the physical
  addresses of the sites in NetBox, and the site is suggested.
- With the NetBox Lifecycle plugin installed, a list of devices can have columns
  with hardware lifecycle dates, such as the end of sale and the end of support.
  They are saved on the device type. If the file has different dates for the same
  device type, you select one.

Changed:

- Hardware lifecycles can be matched to existing ones and updated. The
  manufacturer can be a column too, for models that several manufacturers have.
- A changed value is always visible in the list on Check Rows.
- A date that is not valid is shown with its value, and can be left blank when the
  field is optional.

Fixed:

- The filter on Check Rows takes up one line on a normal screen, and its fields
  are no longer below each other when the browser uses an old stylesheet.
- Browsers load the new stylesheet and script after an upgrade.
- Problems with single fields of a hardware lifecycle, such as a device type that
  does not exist, are shown and can be corrected.

## 0.2.0 (2026-12-29)

New:

- The plugin includes the NetBox device type library. Missing device types that it
  has are confirmed in one list and added with their ports. Others can be found
  with a search. No internet access is needed.
- The rows on Check Rows can be searched, and filtered by values such as site,
  role and status. The filter is kept when a row is edited or a problem is
  corrected.
- **Show Rows** is available for every problem, also when it affects only a few
  rows.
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
