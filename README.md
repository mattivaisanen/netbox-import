# netbox-import

A NetBox plugin for importing spreadsheets. Add an Excel or CSV file with
devices, virtual machines, IP addresses or other objects. The plugin matches the
columns to NetBox fields, shows all problems before anything is saved, and helps
you correct them. It is for anyone who needs to move existing lists into NetBox
without reformatting them first.

![The Check Rows page, with the problems above the list of rows](docs/images/check-rows.png)

## What it does

- **Replaces the standard import.** The Import buttons and menu icons in NetBox
  open this plugin, with the correct object type selected.
- **Reads files in their original layout:** Excel, CSV, JSON, YAML, cells pasted
  from a spreadsheet, or a file from a NetBox data source. It finds the header
  row and leaves out titles, blank rows and totals.
- **Matches columns** to NetBox fields in English, Finnish and the languages
  that NetBox supports. You can change every match.
- **Checks all rows before saving**, with NetBox's own validation. A problem that
  affects many rows is shown once and corrected once.
- **Suggests corrections**, such as a similar name, an equivalent status or an
  available rack unit. Nothing is changed until you confirm.
- **Handles untidy lists.** Different spellings are corrected together, remarks in
  the wrong column are moved to Comments, and MAC addresses are read in all
  common formats.
- **Cleans up names and serial numbers.** Domains can be removed from device names,
  and names, serial numbers and similar values can be changed to uppercase or
  lowercase.
- **Creates missing objects**, such as sites, roles, manufacturers, device types
  and IP prefixes, as part of the import.
- **Includes the NetBox device type library.** New device types are found by model
  or part number and added with their ports. No internet access is needed.
- **Updates existing objects.** Old and new values are shown first. Blank cells
  do not clear values, and no objects are deleted.
- **Creates the management interface, IP address, DNS name and MAC address** of a
  device or virtual machine from the same row. An address without a mask uses the mask of
  the matching prefix.
- **Imports hardware lifecycle dates**, such as the end of support, from a list of
  models or from columns in a list of devices. This requires the
  [NetBox Lifecycle](https://github.com/DanSheps/netbox-lifecycle) plugin.
- **Supports partial imports.** Rows without problems can be imported first.
- **Can undo an import**, unless the objects have been changed since.
- **Remembers** column matches and corrections for files with the same columns.

All suggestions are based on fixed rules and the data in your NetBox. No data is
sent to other services.

## Requirements

- NetBox 4.7 or later (tested on 4.7.0 and 4.7.8). On an older NetBox the
  plugin is skipped with a warning and NetBox starts without it.
- NetBox's background worker (`manage.py rqworker`) for files with more than 50
  rows, and to undo larger imports.
- Optional: with
  [netbox-change-approval](https://github.com/mattivaisanen/netbox-change-approval)
  installed, imported changes wait for approval like any other change.
- Optional: [NetBox Lifecycle](https://github.com/DanSheps/netbox-lifecycle) for
  hardware lifecycle dates (tested with 1.1.11).

## Installation

In NetBox's Python environment:

```bash
pip install git+https://github.com/mattivaisanen/netbox-import.git@v0.13.0
```

Add it to `configuration.py`:

```python
PLUGINS = ['netbox_import']
```

Then create its tables, collect its static files and restart NetBox and its
worker:

```bash
cd /opt/netbox/netbox
python manage.py migrate
python manage.py collectstatic --no-input
```

Add the same `pip install` line to `local_requirements.txt`, so that a NetBox
upgrade installs the plugin again.

Users who are not superusers need permission to add and view imports, and the
usual NetBox permissions for the objects that they import. See
[Permissions](docs/configuration.md#permissions).

## Upgrading

Back up the database and install the new release tag with `pip install --upgrade`.
Then run these commands, and restart NetBox and its worker:

```bash
cd /opt/netbox/netbox
python manage.py migrate
python manage.py collectstatic --no-input
```

Without `collectstatic`, the pages keep the old stylesheet and can look wrong. The
[changelog](CHANGELOG.md) lists what changes.

## Uninstalling

Imported objects remain in NetBox. The list of imports and the saved matches are
removed, and imports can no longer be undone.

1. While the plugin is still installed, run
   `python manage.py prepare_import_uninstall`. Add `--dry-run` to list what
   it would remove.
2. Run `python manage.py migrate netbox_import zero`.
3. Remove `netbox_import` from `PLUGINS`, restart NetBox and its worker, and
   run `pip uninstall netbox-import`.

## Documentation

- [Using the plugin](docs/usage.md)
- [Settings and permissions](docs/configuration.md)
- [Changelog](CHANGELOG.md)
- [Developer guide](DEVELOPER.md)

## License

[Apache 2.0](LICENSE)
