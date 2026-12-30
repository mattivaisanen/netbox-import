# Developer guide

How the plugin works and why, for anyone changing it.

## From file to NetBox

1. `readers.py` turns a file into sheets of text cells. Columns with passwords
   are emptied here, before anything is stored.
   `excel.py` reads Excel files, see [Memory](#memory).
2. `import_types.py` lists what can be imported. Every type with a
   `bulk_import` view in NetBox's registry is there, with the fields of that
   view's form. So required fields and validation are NetBox's own. A view that
   only knows its model per request, such as the one of NetBox Custom Objects, is
   left out.
3. `columns.py` matches column names to fields, with `words.py` and NetBox's
   translation files. Values decide between several meanings.
4. `rowdata.py` builds the values of a row: cells, edits, clean-up (`cleanup.py`),
   values for every row, fixes, defaults. Reading numbers, dates and addresses comes last.
5. `runner.py` saves the rows, each in its own savepoint.
6. `groups.py` turns the errors into groups of equal problems. `bulk.py` puts long
   lists of suggestions and missing objects behind one button.

`places.py` compares street addresses with the physical addresses of sites. An
address without a street and a number is never compared.

The filter above the rows is in `rowfilter.py`. It compares the stored previews,
which the page shows. The search also looks at the cells of the file.

## A check is a rehearsal

A check saves every row as an import would and rolls everything back. A row that
is shown as ready can really be saved, also when it depends on another row.
Events are dropped, so a check sends no webhooks and leaves no change log.

Saving is slow, so a later check goes through the rows that had a problem or
whose values have changed (`Runner._not_checked_yet`). Rows in the same rack are
checked together. Everything is checked again when an object that the rows refer to was
changed or deleted, or when the last check of all rows is older than 30 minutes.

### Checks that start by themselves

`import.js` asks `CheckAgainView` for a check when Check Rows is opened, shortly after a
change, and when the window gets the focus back. `jobs.check_again` decides if one is
needed: after a change to the import, or when `freshness.py` finds a newer entry in the
change log about a type that the import uses. After a failed check, nothing starts until
the user selects **Try Again** or changes something.

A large file is checked by a job while the user keeps working. `Import.job` says which
check is wanted. `Import.save_change()` removes it, and then a running check stops within
about a second without storing anything. So an import never has more than one check at
work, and an old check never replaces newer values. Use `save_change()` for everything
that a check must see.

An import saves the rows once more and does not trust the check. A row that
fails after all stays in the import with its problem.

## Speed

NetBox validates and saves one object at a time. On its own, it asks the
database about 100 questions for a device with an interface, an IP address and
a MAC address. The answer to most of them is already known: the import has just
read the site, or has just created the device that is asked about.

- `known.py` remembers this during one check or import. It follows every
  statement that writes, so that it only answers what cannot have changed. It
  also writes the change log, counters, search index and config contexts for
  many objects at once.
- `hooks.py` lets Django and NetBox use it. Outside a check or an import, the
  functions in it do nothing.
- `taken.py` asks for many rows at once which names and IP addresses exist
  already. Other users keep working during an import, so this is asked again
  every 5 seconds and when a row fails.

NetBox's own validation still runs for every new or changed object. Two parts are
left out because their answer is known:

- If NetBox has no such name, NetBox does not search for it again. The database
  still rejects a second one.
- A new device that is saved again with its primary IP address has just been
  validated, so only the address is.

When you change something here, import the same file with NetBox's own page and
with the plugin, and compare all tables. Include device types with interfaces
and ports, and a user whose permissions have conditions.

## Memory

A web process that uses all memory takes NetBox down for everyone, so what one file
can use has a limit.

openpyxl keeps an object for every cell, also for blank ones, and creates the cells
that are missing in a merged area. A workbook of 1 MB with 12 sheets needed 2.7 GB. `excel.py`
reads the XML as a stream instead and keeps only text. openpyxl still converts dates
and number formats. `Budget` counts everything that is kept, and stops at the limits
in `readers.py`. When you keep something new from a file, count it there.

`Import.sheets` holds the whole file. Load it only on pages that show or copy it, and use
`defer('sheets')` elsewhere.

## Fixes

A fix answers a group of problems. The list on the import is applied to the
rows at every check (`fixes.py`), so each fix can be taken back alone. New
objects are fixes too and are created with the import (`additions.py`). Owners can be
added this way (`import_types.addable_type`), although a file of owners is not imported here.

The form for a new object has the fields of NetBox's import form (`additions.all_fields`).
An object that is entered there by its name is an `add` fix of its own, marked `nested`. It
comes before the object that needs it, and no value of the file is matched to it.
`additions.used_by` follows these references, so an import creates only what its rows need.

Missing prefixes (`prefixes.py`) are `prefix` fixes. No field of a row names a prefix, so
they are not problems but notes. `masks.py` counts them before they are saved. If one
cannot be saved, the rows with its addresses get a problem.

Edit Rows (`views/edit_rows.py`) makes one `edit` fix for each field, so it can be undone
like any other. These values come after `ImportRow.edits`. When one of the rows is
edited on its own later, `take_out` ends the fix for that row first. So the latest answer
always counts.

## Device type library

`device_type_library.zip` is a packed copy of the NetBox device type library
(public domain, CC0), without its pictures. It is part of the plugin, so servers
without internet access can use it and no data leaves NetBox. `library.py` matches
and searches it. A definition is read only when its device type is added.

Update it before a release:

```bash
git clone --depth 1 https://github.com/netbox-community/devicetype-library
python scripts/build_library.py devicetype-library
```

## Hardware lifecycle

`lifecycle.py` works with netbox-lifecycle, which is optional and never imported.
Its fields are read from its import form, so a list of devices offers the same
fields as its own import. `get_type(label, user)` leaves them out for users who may
not change lifecycles, and saving checks the permission again.

Many devices share one lifecycle. `LifecycleWriter.prepare` compares the rows before
any of them is saved, and `write` compares with the values from before the import.
So every row that has a new date is shown as a change, not only the first one.

Its import form raises `ValueError` for a wrong combination of fields. The runner
turns that into a normal validation error for the forms of all plugins
(`_report_value_errors`).

## Undo

`undo.py` follows the change log entries of the import, newest first. It stops
when an object differs from what the import left, or when deleting one would
delete something the import did not add.

NetBox keeps no change log for owners. `Import.request_ids` remembers the ones that an
import added, with their data (`undo.unlogged`).

## The plugin's own models

They are plain Django models, not `NetBoxModel`. They are records of work, not
network data, and an approval plugin must not hold them back.

## In place of NetBox's import pages

`middleware.py` sends a visit to a `BulkImportView` to New Import, with the type
in the address. It looks at the view and not at the address, so types of other
plugins work too. Only visits are caught: data sent to the page still reaches
NetBox. `?netbox=1` opens the original page.

## Private and replaced functions

The plugin uses this private function of NetBox:

| Function | Used in | Why |
| --- | --- | --- |
| `BulkImportView._save_object` | `additions.py`, `runner.py` | Saves the parts of an object, such as the interfaces of a device type, as NetBox's own import page does |

`hooks.py` replaces these functions. Each one calls the original when no check or
import is running. If its parameters have changed, the original stays in place,
a warning is logged, and imports take longer.

| Function | What changes during an import |
| --- | --- |
| Django: `ForeignKey.validate` | Asks only once if an object exists |
| Django: `QuerySet._fetch_all`, `exists`, `iterator` | Do not ask for what is known |
| Django: `Model._do_insert` | Collects change log entries, and returns all columns of a new object |
| NetBox: `extras.signals.invalidate_config_context_for_objects` | New objects are handled together at the end |
| NetBox: `utilities.counters.update_counter`, `_flush_counter_updates` | Counters of new objects are written together |

`known.py` also reads `run_on_commit` of Django's database connection and the mark
`_netbox_search_flush_batch` that `netbox.search.deferred` sets there. Without the
mark, the search index is updated once for each row.

Check these with every NetBox minor version: run the tests, and look for the
warning "is not the expected function" in the log.

## Working with netbox-change-approval

`approvals.py` uses only `netbox_change_approval.public` and the
`ChangeRequest` model. A held-back change makes the form invalid, so the runner
asks if a request was stored before it reports an error.

Each row keeps the IDs of its requests in `ImportRow.requests`. `follow()` uses them
to set the state of the row after the decision. `revise()` calls `retract()` of the
`ChangeRequest` model, because the public interface has no way to withdraw a request. `outcome.py` counts the objects for
the result page. The parts of a new device have no request of their own there, so they
are counted together with the device.

## Tests

```bash
cd /opt/netbox/netbox
python manage.py test netbox_import
```

The tests in `test_lifecycle.py` are skipped unless `netbox_lifecycle` is in
`PLUGINS`, and those in `test_approvals.py` unless `netbox_change_approval` is. Run
them locally when you change the code for it.

GitHub runs the tests for pull requests on the newest supported NetBox. Run the
workflow by hand before a release to include the oldest one.
