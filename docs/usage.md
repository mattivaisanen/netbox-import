# Using the plugin

Open **Import > New Import**, or select **Import** on a list in NetBox. An import
has four steps. You can leave the page at any time and continue later from
**Import > Imports**.

## 1. Add File

Select the object type first, for example **Devices**. It sets which NetBox fields
the columns can be matched to. The Import buttons on NetBox's own lists select it
for you.

Then add a file, or paste cells that you have copied from a spreadsheet. If NetBox
has data sources, you can also select one of their files. The plugin suggests the
sheet and the header row. Change them if they are not correct.

Each sheet of an Excel file is imported separately, with its own object type and
columns. After the import, the other sheets are listed on the result page. Select
**Import Sheet** to continue with one of them. Its object type is suggested based on
the column names.

You can also download an Excel template for the selected object type. It has a column for each NetBox field,
with required fields first, and lists of allowed values.

When the file is read:

- Blank rows, totals, and headings between the rows are left out. Their row
  numbers are listed in step 3.
- The value of a merged cell is used in all of its rows. Hidden rows are
  included.
- Columns with passwords or keys are not imported or saved.
- Numbers that Excel has shortened, such as `1.23E+11`, are reported because the
  missing digits are not in the file.

## 2. Match Columns

Each column is shown with sample values and the NetBox field that it is matched
to.

| Label | Meaning |
| --- | --- |
| Matched | The column name identifies the field. |
| Remembered | The match comes from a previous file with the same columns. |
| Needs Review | The column name is ambiguous or misspelled, the match is based on the values only, or the values do not fit the column name. |
| To Comments | The column does not fit another field, so its values are added to Comments. |
| Not Imported | The column is not used. |

All fields of the object type are in the list. If a field is missing, select
**Change Object Type**.

Columns that do not fit a field are added to Comments, with the column name before
each value. Select **Do not import** to leave a column out. Columns that only
number the rows, and columns without values, are not imported. Some types, such as
interfaces, have no comments. Their unmatched columns are not imported.

If the values clearly belong to another field than the column name suggests, such
as MAC addresses in a column called "Serial", the plugin suggests that field and
shows a warning. Check these columns before you continue.

### Clean up names and serial numbers

Select the button with the gear next to a field to change its values. The selected
changes are listed below the sample values. They are remembered
together with the matches.

| Setting | Fields | Result |
| --- | --- | --- |
| Change to uppercase, Change to lowercase | Names, serial numbers, asset tags and other short texts | `sw-1` becomes `SW-1` |
| Remove the domain | Names of devices and virtual machines, if the column has names with a domain | `sw-1.example.com` becomes `sw-1` |
| Save the full name as the DNS name | The same, if no column is matched to the DNS name | See [DNS names](#dns-names) |

- Check Rows shows the values after the change. A value that you enter in **Edit Row**
  or **Edit Selected Rows** is used as you type it.
- Devices in NetBox are found also when their name has the domain, or differs only in
  uppercase and lowercase. They are then renamed. Check Rows shows an asterisk after the
  new name. Point to it to see the name in NetBox.
- If two rows have the same name after the change, they are listed as a problem with
  their names in the file.
- IP addresses and names without a domain are not shortened.

### Add values to every row

**Add Values to Every Row** is for information that is not in the file, such as one
status for all rows. Select **Add Field**, then a field and its value. **Applies To**
shows which rows get the value:

- **All rows**: the file has no column for the field. Existing objects that are
  updated get the value too.
- **Blank cells**: the file has a column for the field. Existing objects keep the
  value that they have in NetBox.

A row that was changed in **Edit Row** keeps the changed value, also when it is blank.

### Other settings

- **Existing Devices**, or the name of the type that you import, sets how
  existing objects are matched, and whether they are updated or skipped.
- **Management IP Address** sets the interface that the address is assigned to. A
  DNS name is saved on this address. See [Management interfaces](#management-interfaces).
- **Names** creates a name from two columns when the file has no names.
- **Comments** adds the new text to the existing comments, or replaces them. If
  several columns are matched to Comments, each text starts with the column name.

## 3. Check Rows

Nothing is saved in this step. Each problem is shown once, with all rows that it
affects.

Values with a suggested correction are in one list at the top. Clear the
suggestions that are not correct, and apply the others together. To answer one
of them differently, select **Other Options**. A similar name with another number
is not in the list. It is always confirmed separately. The same applies to device
types with a similar but not identical name, because they are usually other models.

| Problem | Options |
| --- | --- |
| Device types do not exist, but are in the device type library | Add the selected device types |
| An object does not exist in NetBox | Use a similar object, add it, select another, or leave the field blank |
| A site or location is a street address | Use the site that has this physical address in NetBox |
| Many objects of one type do not exist, such as locations | Add all of them, add them with details that they share, or leave the field blank |
| A column contains other text, such as a remark in the IP address column | Move the text to Comments, or remove it. For a location or a rack, it can also be used as the name |
| A rack is in another location than the device | Use the location of the rack, or leave the rack blank |
| A value is not valid | Use the suggested value or select another |
| A required value is missing | Set one value for all affected rows, or skip them |
| Two rows describe the same object | Import only the first row, or allow duplicates where NetBox supports them |
| A rack unit is occupied | Edit the row. The nearest available unit is suggested |
| An IP address is assigned to another object | Import the row without the address, or edit it. Assigned addresses are never moved |
| Devices of the same type have different lifecycle dates | Use one of the dates, or leave the field blank |
| A DNS name is not valid | Use the suggested name if there is one, edit the row, or leave the field blank |
| A date format is ambiguous | Select day/month/year or month/day/year |
| A description is longer than 200 characters | Move it to Comments or shorten it |

Every correction can be undone.

The rows are checked again automatically after every correction. They are also checked
when you return to the page and something that the file uses was changed in NetBox, for
example after you added a missing site in another tab. The page is updated in place, so
what you have typed, selected or opened stays.

Files with more than 50 rows are checked in the background. The first check takes about
20 seconds for 500 devices with IP addresses. Later checks are shorter, because only the
rows that can have a different result are checked. You can continue with the next problem
in the meantime. **Import** is available when the check is complete.

To see only the rows of one problem, select **Show Rows** next to it. The list of
rows can also be filtered:

- **Search** finds a row number, or text in any value of a row. Fields without
  their own column are included.
- The next fields list the values of the most common columns, for example sites
  and statuses. **Blank** finds rows without a value.
- **Other column** lists the values of all other columns in the file, also those
  that are not imported. Columns with many different values, such as names, are not
  in the list. Use the search for them.
- The tabs show how many of the filtered rows are new or have problems.

The filter only changes what is shown. **Import** always includes all rows that
are ready. To leave out all rows that the filter finds, select **Skip Rows** above
the list. The button shows the number of rows, including those on other pages of the
list. This can be undone under **Problems**.

Select the arrow next to a row number to see all columns of the row as they are in the
file, before any correction. Columns that are not imported are included, except
passwords. This helps when a value is missing, for example the site, and another column
shows where the device is. The same list is in **Edit Row**, under **All columns in the
file**, with the columns that have no field of their own first.

Select the pencil at the end of a row to edit its values. Select **Skip Row** next
to it to leave the row out of the import, and **Include Row** to import it after
all. The row stays in the list until you open another tab or page, so nothing moves
while you go through the rows.

### Edit several rows together

1. Select the check boxes of the rows. Hold Shift to select all rows between two check
   boxes. The check box in the heading selects the page. If the list has more pages,
   **Select All Rows** next to it includes them. With a filter, only the rows that it
   finds are selected.
2. Select **Edit Selected Rows**, and set one or more fields. Each field shows the
   current value, or how many different values the rows have. Fields that you do not
   change keep the value of each row.
3. Select **Save Rows**. The button shows the number of rows.

Racks and locations are listed for the site that is selected in the form, or that all
of the rows have. Objects that you have added in this step are in the lists too. Names,
serial numbers, rack positions and addresses are different for each row, so they are
only in Edit Row.

**Leave blank** removes the value from the rows. As with blank cells, an existing object
keeps its value in NetBox.

The change is listed under **Problems** and can be undone there. If you edit one of the
rows again, the latest value is used.

### Existing objects

Existing objects are matched by the fields selected in step 2. They are shown as
**Change**, with the old and new values. Blank cells do not clear values in
NetBox. A value that you set for rows with a missing value is not applied to
existing objects that already have one.

Files exported from NetBox have an **ID** column. If the IDs and names in the
file match NetBox, the ID identifies the object. Other columns named ID are not
used, unless you match them yourself.

### Street addresses instead of names

If a value in the Site or Location column is a street address, it is compared with
the **Physical address** of the sites in NetBox. Locations do not have an address in
NetBox, so an address always leads to a site. If it was in the Location column, the
location is left blank.

- Capitals, punctuation and line breaks do not matter. The postal code, city or
  country can be missing.
- An address that differs in spelling or in the entrance, such as "12 B" instead of
  "12", is not in the list of suggested corrections. It is always confirmed
  separately. Another house number is not suggested.
- If several sites have the same address, select the correct one.
- If the row already has a site and the address belongs to another one, nothing is
  suggested, and the problem names the other site.

### New objects

Everything that a row refers to can be added on Check Rows, for example a site, role,
tenant, owner, cluster or tag. You need the permission to add objects of that type.
Nothing is created until you import the rows, and only what the imported rows use.

- The form shows the required and the most common fields. The others are under
  **Additional fields**.
- If the new object refers to something that does not exist either, select **Add new** in
  that list and enter a name. For example, a new owner can get a new owner group. It is
  added with its name only, so add other details in NetBox later.
- **Add With Details** is shown when many objects of one type are missing. The values that
  you enter apply to all of them.
- To use a new object for rows that do not have it in the file, select **Add new** in
  **Edit Row**, **Edit Rows** or **Add Values to Every Row** and enter its name. It is then
  listed under Problems, where you add it.

A new parent device needs a device type with device bays.

### New device types

Devices get their ports from the device type when they are created. Ports that
are added to a device type later are not added to existing devices.

The plugin includes the [NetBox device type
library](https://github.com/netbox-community/devicetype-library). Missing device
types are compared with it by model and part number:

- If the library has the device type, confirm it with **Add From Library**. Several
  device types are shown in one list and added together.
- If there is no match, select **Add Device Type** and search the library by a part
  of the manufacturer, model or part number.
- If the library does not have it, enter the device type in the form below the
  search. To include the ports, paste or upload a definition (YAML).

Device types from the library are added with their interfaces and other ports. If
NetBox already has the manufacturer, its name in NetBox is used. Module bay types
that do not exist in NetBox are left out. Pictures are not included. The library is
updated with new versions of the plugin, and the search shows its date.

If rows have no device type, select one or add a new one for them. You are asked once
for each manufacturer. Objects that you add in this step, such as device types, sites
and roles, are marked as new and can be selected for other rows, also in **Edit Row**.

**Edit Row** can also add a missing device type. If the library has it, select it in the
list. If not, select **Save Row And Add Device Type** to search the library or enter it.

If the object that you add already exists, select **Use Existing** to use it for the rows.

You can also import device types from a YAML or JSON file, including their
interfaces and other components. Components are created for new device types only.

### Hardware lifecycle dates

These are available when the
[NetBox Lifecycle](https://github.com/DanSheps/netbox-lifecycle) plugin is
installed and you have permission to add or change hardware lifecycles. There are
two ways to import them:

- **A list of models.** Select the object type **Hardware Lifecycles**. Each row has
  one device type or module type and its dates. A manufacturer column is needed
  only when several manufacturers have the same model. Existing lifecycles are
  updated.
- **Columns in a list of devices.** On Match Columns, the fields are listed under
  **Hardware Lifecycle Of The Device Type**. Columns with names such as "End of
  Support" are matched automatically. "EOL" and "EOS" have more than one meaning,
  so they are marked **Needs Review**.

The dates belong to the device type, so they apply to all of its devices, including
devices that are not in the file. If the file has different dates for the same
device type, Check Rows lists them. Select the correct date, or leave the field
blank to keep the date in NetBox.

### IP addresses without a mask

The plugin uses the mask of the smallest prefix that contains the address. If no
prefix contains it, `/32` is used, or `/128` for IPv6, unless you add the prefix or set
another mask for all of these addresses.

If the cell contains `DHCP`, no address is assigned.

### Missing prefixes

When IP addresses are in no prefix, **Notes** on Check Rows lists their networks. This
includes addresses that have a mask in the file. A prefix that is only a container does
not count.

- Correct the size in the list if it is wrong. Listed prefixes that are within a corrected
  one are not added.
- **Replace** gives the addresses the mask of the prefix instead of the one in the file. It
  is not selected when the file has only `/32` or `/128`, which can be right.
- **Add Selected Prefixes** adds the prefixes as they are listed.
- **Set Site And VLAN** opens a form with the site and the VLAN of the prefix.

Added prefixes are listed under **Problems**. **Edit** changes one of them until the first
rows are imported.

The mask in the file gives the size of a prefix. Without a mask, `/24` is suggested, or
`/64` for IPv6, so check the size before you add it. The site is suggested only when all
rows of the network have the same one.

New prefixes are saved with the import and have the status Active. The addresses in them
use their mask, and new management interfaces are named after their VLAN. Undoing the
import deletes them. If a prefix cannot be saved, its rows are not imported.

### Management interfaces

In a list of devices or virtual machines, each IP address is assigned to an interface.
Check Rows shows the name of the interface below the address. The first of these that
applies is used:

1. The interface that has the address in NetBox already
2. The interface name in the file
3. The interface for the VLAN of the smallest prefix that contains the address, such as
   `Vlan100`
4. The management interface of the device type, or the default name on Match Columns

For step 3, a device that has a primary IP address keeps the interface of that address,
unless the interface is named after another VLAN. An existing interface with a similar
name, such as `VLAN 100` or `vl100`, is used instead of adding a second one. If the
smallest prefix has no VLAN, larger prefixes around it are not searched. If the addresses
of a row are in different VLANs, none of them is used.

New VLAN interfaces have the type Virtual. To use the default name for all rows, select
**Always use the default name** on Match Columns.

### DNS names

NetBox saves DNS names on IP addresses, not on devices or interfaces. In a list of
devices or virtual machines, a DNS name is saved on the management IP address of the
same row.

| Row | Result |
| --- | --- |
| The address has another DNS name in NetBox | The name is replaced. Check Rows shows the old and new name |
| No IP address, but the object has a primary IP address in NetBox | The name is saved on the primary IP address |
| No IP address in the row or in NetBox, or `DHCP` | The name is added to Comments |
| Several addresses | The name is saved on the first IPv4 address and the first IPv6 address |
| No DNS name | The name in NetBox is kept |

Columns called "DNS name" or "FQDN" are matched automatically. "Hostname" is matched
to the name of the device. If the file has a separate column for the device name, and
the values under "Hostname" include a domain, such as `sw-1.example.com`, the column
is matched to the DNS name and marked **Needs Review**.

Names are saved in lower case, without a period at the end. If the cell contains a web
address, the name in it is suggested.

### MAC addresses

All common formats are read, also without separators or without the first zero of
a part, such as `2:1a:2b:0:1:ef`. If the letter O was entered instead of a zero,
the correct address is suggested.

### Devices without a name or rack

The name and rack are optional. Devices without a name are matched by serial
number, asset tag, MAC address or IP address. A rack face is used only for rows
with a rack position.

## 4. Result

The result shows the objects that were added and changed, with links to the
change log. To continue with rows that have problems, select **Fix Remaining
Rows**.

**Undo Import** deletes the added objects and restores the previous values of
changed objects. If any of these objects has been changed since the import,
nothing is undone and the changed objects are listed.

Importing 2,000 devices takes one to two minutes, and undoing the import takes
longer. You can leave the page and return to it from **Import > Imports**.

### With netbox-change-approval

The result page shows each row according to its change request:

| Request | Result page |
| --- | --- |
| Waiting | The row is waiting for approval. New objects are marked as pending in NetBox. Changes to existing objects are applied after they are approved |
| Approved | The row is imported |
| Sent back for changes | Shows who sent it back and why. Select **Revise Rows** to correct the row |
| Rejected or expired | The row is not imported and cannot be sent again. Shows who rejected it and why |
| Withdrawn | The row is not imported. Select **Correct Withdrawn Rows** to correct it |

**Revise Rows** opens Check Rows with the comment of the approver. The request that
was sent back is withdrawn, and importing the corrected rows sends a new one. Use
this instead of **Revise and Resubmit** in the change request: that form contains
only the device, without its management address or a site that is added with it.

A management address that could not be assigned before the change to its device
was approved can be imported after the approval.

## Saved Matches

**Import > Saved Matches** lists the column matches and corrections from previous
imports. You can rename or delete a saved match, and remove single corrections.
