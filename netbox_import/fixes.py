"""
Fixes made in Check Rows.

A fix answers a whole group of problems. Fixes are kept as a list on the
import and are applied to the rows again at every check, so each one can be
taken back alone. Fixes made with one click share a `bundle` and are listed as one. Kinds:

- value:   a value in the file means something else. {field, value, scope, to: {field: text}}
- add:     a missing object is created with the import. As value, with {type, data, yaml}. `nested` is set for one
  that another new object needs, such as the group of a new owner. No value of the file means that one
- default: a value for every row where a required field is blank. {to: {field: text}}. With {field, scope}, only for
  rows with that scope: a device type is asked for each manufacturer
- clear:   leave a field blank in some rows. {field, rows}
- edit:    a value for the rows that were selected in the list. {rows, to: {field: text}}
- skip:    leave rows out. {rows}
- allow:   the same serial number twice is right. {}
- order:   how to read dates such as 03/04/2026. {order}
- long:    what to do with a description that is too long. {field, how}
- remark:  remarks in the wrong column. {field, values, how: comments, blank or keep}
- rack_location: use the location that the rack has in NetBox. {}
- lifecycle: the value for a device type that has several in the file. {field, type: [manufacturer, model], value}
- prefix:  a missing prefix is created with the import. {prefix, vrf, site, vlan, masks, replace}: names,
  the ID of the VLAN, the lengths of the masks in the file, and whether the mask of the prefix replaces them
- mask:    the mask of addresses without one and without a prefix. {ipv4, ipv6}
"""
import uuid

from .models import SavedMatch


def make(kind, key='', text='', rows=0, **details):
    return {'id': uuid.uuid4().hex[:12], 'kind': kind, 'key': key, 'text': str(text), 'rows': rows, **details}


class Fixes:
    """The fixes of an import, sorted for looking them up row by row."""

    def __init__(self, fixes):
        self.all = fixes
        self.values = {}
        self.defaults, self.long, self.clear = {}, {}, {}
        #: {(field, scope): {field: text}}
        self.scoped_defaults = {}
        #: {row number: {field: text}}
        self.edits = {}
        self.skipped, self.allowed = set(), set()
        self.order, self.masks = None, {}
        #: {(field, text): what to do with it}
        self.remarks = {}
        self.rack_location = False
        #: {(field, manufacturer, model): value}
        self.lifecycle = {}
        self.additions, self.prefixes = [], []
        for fix in fixes:
            kind = fix['kind']
            if kind in ('value', 'add'):
                if not fix.get('nested'):
                    self.values[(fix['field'], fix['value'], tuple(fix.get('scope') or ()))] = fix['to']
                if kind == 'add':
                    self.additions.append(fix)
            elif kind == 'default':
                if 'scope' in fix:
                    self.scoped_defaults[(fix['field'], tuple(fix['scope']))] = fix['to']
                else:
                    self.defaults.update(fix['to'])
            elif kind == 'clear':
                self.clear.setdefault(fix['field'], set()).update(fix['rows'])
            elif kind == 'edit':
                for number in fix['rows']:
                    self.edits.setdefault(number, {}).update(fix['to'])
                for name in fix['to']:
                    # The field may have been left blank before. The latest answer counts.
                    self.clear.get(name, set()).difference_update(fix['rows'])
            elif kind == 'skip':
                self.skipped.update(fix['rows'])
            elif kind == 'allow':
                self.allowed.add(fix['key'])
            elif kind == 'order':
                self.order = fix['order']
            elif kind == 'long':
                self.long[fix['field']] = fix['how']
            elif kind == 'remark':
                self.remarks.update({(fix['field'], text): fix['how'] for text in fix['values']})
            elif kind == 'rack_location':
                self.rack_location = True
            elif kind == 'lifecycle':
                self.lifecycle[(fix['field'], *fix['type'])] = fix['value']
            elif kind == 'prefix':
                self.prefixes.append(fix)
            elif kind == 'mask':
                self.masks.update({4: fix.get('ipv4'), 6: fix.get('ipv6')})

    def for_value(self, field, value, scope):
        """What a value of the file was changed to, or None. A fix without a scope holds everywhere."""
        return self.values.get((field, value, tuple(scope))) or self.values.get((field, value, ()))


def take_out(all_fixes, number, names):
    """
    Before these fields of one row are edited on their own: end what was set for
    them together with other rows. Returns the fixes that are left, and the
    values that the row must keep because they were set by the same fixes.
    """
    kept = {}
    for fix in all_fixes:
        fields = fix['to'] if fix['kind'] == 'edit' else [fix['field']] if fix['kind'] == 'clear' else ()
        if number in (fix['rows'] if fields else ()) and not names.isdisjoint(fields):
            fix['rows'] = [other for other in fix['rows'] if other != number]
            if fix['kind'] == 'edit':
                kept.update({name: text for name, text in fix['to'].items() if name not in names})
    return [fix for fix in all_fixes if fix['kind'] not in ('edit', 'clear') or fix['rows']], kept


def _says_nothing(fix):
    """True for a new object with the name that the file uses: the next file finds it without help."""
    return set(fix['to'].values()) <= {fix['value'], *(fix.get('scope') or [])}


def remember(import_, saved):
    """Keep the value fixes of this import for the next file. New objects exist by then, so they count too."""
    known = {(item['field'], item['value'], tuple(item.get('scope') or ())): item for item in saved.values}
    for fix in import_.fixes:
        if fix['kind'] in ('value', 'add') and fix['value'] and not fix.get('nested') and not _says_nothing(fix):
            known[(fix['field'], fix['value'], tuple(fix.get('scope') or ()))] = {
                'field': fix['field'], 'value': fix['value'], 'scope': fix.get('scope') or [], 'to': fix['to'],
            }
    values = list(known.values())
    if values != saved.values:
        SavedMatch.objects.filter(pk=saved.pk).update(values=values)
