# Developer guide

How the plugin works and why, for anyone changing it.

## From file to NetBox

1. `readers.py` turns a file into sheets of text cells. Columns with passwords
   are emptied here, before anything is stored.
2. `import_types.py` lists what can be imported. Every type with a
   `bulk_import` view in NetBox's registry is there, with the fields of that
   view's form. So required fields and validation are NetBox's own.
3. `columns.py` matches column names to fields, with `words.py` and NetBox's
   translation files. Values decide between several meanings.
4. `rowdata.py` builds the values of a row: cells, edits, values for every row,
   fixes, defaults. Reading numbers, dates and addresses comes last.
5. `runner.py` saves the rows, each in its own savepoint.
6. `groups.py` turns the errors into groups of equal problems. `bulk.py` puts long
   lists of suggestions and missing objects behind one button.

## A check is a rehearsal

A check saves every row as an import would and rolls everything back. A row that
is shown as ready can really be saved, also when it depends on another row.
Events are dropped, so a check sends no webhooks and leaves no change log.

Saving is slow, so a later check goes through the rows that had a problem or
whose values have changed (`Runner._not_checked_yet`). Rows in the same rack are
checked together. After 30 minutes, everything is checked again.

An import saves the rows once more and does not trust the check. A row that
fails after all stays in the import with its problem.

## Fixes

A fix answers a group of problems. The list on the import is applied to the
rows at every check (`fixes.py`), so each fix can be taken back alone. New
objects are fixes too and are created with the import (`additions.py`).

## Undo

`undo.py` follows the change log entries of the import, newest first. It stops
when an object differs from what the import left, or when deleting one would
delete something the import did not add.

## The plugin's own models

They are plain Django models, not `NetBoxModel`. They are records of work, not
network data, and an approval plugin must not hold them back.

## In place of NetBox's import pages

`middleware.py` sends a visit to a `BulkImportView` to New Import, with the type
in the address. It looks at the view and not at the address, so types of other
plugins work too. Only visits are caught: data sent to the page still reaches
NetBox. `?netbox=1` opens the original page.

## Private NetBox functions

| Function | Used in | Why |
| --- | --- | --- |
| `BulkImportView._save_object` | `additions.py`, `runner.py` | Saves the parts of an object, such as the interfaces of a device type, as NetBox's own import page does |

Everything else is NetBox's public code, such as `BulkImportView.save_object`
and the import forms. Check `_save_object` with every NetBox minor version.

## Working with netbox-change-approval

`approvals.py` uses only `netbox_change_approval.public` and the
`ChangeRequest` model. A held-back change makes the form invalid, so the runner
asks if a request was stored before it reports an error.

## Tests

```bash
cd /opt/netbox/netbox
python manage.py test netbox_import
```

GitHub runs them for pull requests on the newest supported NetBox. Run the
workflow by hand before a release to include the oldest one.
