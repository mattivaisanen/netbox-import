# Settings and permissions

## Settings

All settings are optional. Add the ones you want to change to
`configuration.py` and restart NetBox and its worker:

```python
PLUGINS_CONFIG = {
    'netbox_import': {
        'max_rows': 2000,
        'retention_days': 30,
    },
}
```

| Setting | Default | Meaning |
| --- | --- | --- |
| `max_upload_mb` | `10` | Maximum file size, in megabytes. |
| `max_rows` | `5000` | Maximum number of rows in a sheet. |
| `background_rows` | `50` | Files with more rows are checked and imported by the background worker. |
| `job_timeout` | `3600` | Time limit for a background check, import or undo, in seconds. |
| `retention_days` | `90` | Imports older than this are deleted, with the rows of their file. The imported objects remain in NetBox, but the import can no longer be undone. `0` keeps all imports. |
| `replace_netbox_import` | `True` | NetBox's Import buttons and menu icons open this plugin. `False` keeps the standard import pages. |

If a value is not valid, `manage.py check` shows a warning and the default is
used. If `retention_days` is not valid, no imports are deleted. If
`replace_netbox_import` is not valid, the standard import pages are used.

A check saves all rows and rolls the changes back, so it takes about as long as
the import: about a minute for 1,000 devices with IP addresses. If you increase
`max_rows`, increase `job_timeout` as well.

### Large files

The size of a file says little about the memory that it needs, so the contents are
limited as well. A file is rejected with a message when:

- a sheet has data below the row limit (`max_rows`). Blank rows with formatting do not count.
- its sheets have more than 2,000,000 cells or 20,000,000 characters together. Blank
  cells between others count as cells.
- an Excel file is larger than 200 MB when it is unpacked
- a YAML file has more than 500,000 values

These limits also apply if you increase `max_upload_mb` or `max_rows`.

## Standard import pages

When `replace_netbox_import` is on, buttons, menu icons and bookmarks for the
standard import pages open this plugin. The standard page is still used:

- for users, groups, API tokens, owners and owner groups, because the plugin
  stores the contents of each file
- for users without permission to use this plugin
- when you select the link at the bottom of **New Import**

The REST API and scripts that submit data to the standard pages are not affected.

## Permissions

The plugin follows the permissions in NetBox.

| To do this | A user needs |
| --- | --- |
| Import a file | **Add** and **view** on Import, and **add** or **change** on the objects in the file |
| Add a missing site, role, owner or device type | **Add** on that type |
| Add a device type from the library | **Add** on device types, on the templates of its parts, such as interface templates, and on manufacturers if the manufacturer is new |
| Add a missing prefix | **Add** and **view** on prefixes. **View** on sites and VLANs to select them |
| Set management addresses | **Add** and **change** on interfaces, IP addresses and devices or virtual machines. **View** on prefixes and VLANs to name interfaces after their VLAN |
| Continue or undo another user's import | **Change** on Import |
| Undo an import | **Delete** on what it added, and **change** on what it changed |
| Use saved matches | **View** on Saved Match. **Change** and **delete** to manage them |

Constraints work as usual. To let people see only their own imports, give the
Import permission the constraint `{"user": "$user"}`.

An import contains the values from its file. Grant **view** on Import only to users
who are allowed to see them.

## Approvals

With netbox-change-approval installed, all changes of an import are one batch,
so approvers can review them together. New objects are marked as pending.
Changes to existing objects wait, and the import shows how many rows are
waiting. An import can be undone when none of its changes are waiting. Users see who
rejected a request, and why, only if they may view that change request.
