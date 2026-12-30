"""
From the cells of a row to the values NetBox's import form gets.

The order matters: cells, then what was typed in Edit Row or Edit Rows, then the
clean-up of cells, then values for blank fields, then fixes. Reading numbers, dates and addresses comes last.
"""
import dataclasses
from dataclasses import dataclass

from django.core.exceptions import ValidationError
from django.utils.text import slugify
from django.utils.translation import gettext as _

from . import cleanup, values
from .import_types import SCOPES
from .masks import REPLACED
from .values import ValueProblem

#: Longest description NetBox accepts.
DESCRIPTION_LENGTH = 200


@dataclass
class Problem:
    """Something that keeps a row from being imported. Equal problems of several rows form one group."""
    kind: str
    field: str = ''
    value: str = ''
    scope: tuple = ()
    message: str = ''
    details: dict = dataclasses.field(default_factory=dict)


@dataclass
class RowData:
    row: object
    #: {field: text}, only fields with a value.
    record: dict = dataclasses.field(default_factory=dict)
    #: {field: value before any fix}
    original: dict = dataclasses.field(default_factory=dict)
    #: {field: values of the fields it is searched within}, when its fix was looked up
    scopes: dict = dataclasses.field(default_factory=dict)
    #: True when the rack face is the same for every row, instead of in the file.
    filled_face: bool = False
    #: {field: value in the file}, only fields that the clean-up of step 2 has changed.
    uncleaned: dict = dataclasses.field(default_factory=dict)
    #: Fields with a value from Edit Row or Edit Rows, which the clean-up leaves alone.
    edited: set = dataclasses.field(default_factory=set)
    #: Fields that were blank and got the value given for all rows without one.
    defaulted: set = dataclasses.field(default_factory=set)
    #: Fields with a text that looks like a remark, but was confirmed as the value.
    kept: set = dataclasses.field(default_factory=set)
    #: {field: short remark for the list of rows}
    notes: dict = dataclasses.field(default_factory=dict)
    problems: list = dataclasses.field(default_factory=list)
    #: Management addresses: [(IPNetwork, mask was in the file or replaces that one)].
    addresses: list = dataclasses.field(default_factory=list)
    #: Lists of parts: {'interfaces': [{...}]}.
    parts: dict = dataclasses.field(default_factory=dict)
    #: Name of the VRF that the addresses are looked up in. Blank for the global table.
    vrf: str = ''
    #: Name for a new management interface, from the VLAN of the prefix. Blank without one.
    vlan_name: str = ''
    #: Name of the interface that got the management address.
    interface_name: str = ''
    dhcp: bool = False
    #: True when the row is imported without the address that it has in the file.
    address_left_out: bool = False
    #: DNS names that this row replaces in NetBox.
    old_dns: list = dataclasses.field(default_factory=list)
    #: False when the mask of `address` was added here.
    has_mask: bool = True
    #: The long texts for comments, without the ones NetBox already has.
    comments: list = dataclasses.field(default_factory=list)

    def problem_fields(self):
        return {problem.field for problem in self.problems}


def remark_problem(name, text):
    """A remark in a column for something else. All remarks of a column are one problem."""
    return Problem('remark', name, details={'texts': [text]})


def ordered(names):
    """Fields that narrow others first, so that a scope has its final value when it is used."""
    return sorted(names, key=lambda name: len(SCOPES.get(name, ())))


def scope_of(name, record):
    return tuple(record.get(other, '') for other in SCOPES.get(name, ()))


def file_columns(import_, import_type, row):
    """
    Every column of a row, with the text from the file before any correction:
    [{'name', 'text', 'use', 'has_field'}]. `use` says what the column is matched
    to, unless its name says that already. `has_field` is False for comments too.
    """
    fields = import_.options.get('columns', [])
    secrets = import_.options.get('sheet_notes', {}).get('secrets', [])
    found = []
    for index, name in enumerate(import_.headers):
        info = import_type.fields.get(fields[index]) if index < len(fields) else None
        if name in secrets:
            use = _('not imported or saved')
        elif info is None:
            use = _('not imported')
        else:
            use = '' if str(info.label).lower() == name.strip().lower() else info.label
        found.append({'name': name, 'text': row.values[index] if index < len(row.values) else '', 'use': use,
                      'has_field': info is not None and info.name != 'comments'})
    return found


class RowBuilder:
    def __init__(self, import_, import_type, fixes, masks):
        self.type = import_type
        self.options = import_.options
        self.headers = import_.headers
        self.fixes = fixes
        self.masks = masks
        self.cell_notes = import_.options.get('cell_note_texts', {}) if import_.options.get('cell_notes') else {}
        self.columns = [(index, name) for index, name in enumerate(self.options.get('columns', []))
                        if name in import_type.fields]
        #: {field: name of its column in the file}
        self.names = {name: self.headers[index] for index, name in self.columns if index < len(self.headers)}
        comment_columns = [index for index, name in self.columns if name == 'comments']
        #: Comments get the column's name in front, unless the only column is one for comments anyway.
        self.label_comments = len(comment_columns) > 1 or any(
            index not in self.options.get('comment_columns', []) for index in comment_columns)

    def build(self, row):
        data = RowData(row)
        self._read_cells(data)
        self._read_edits(data)
        self._move_remarks(data)
        self._clean_up(data)
        in_blank_cells = self._add_constants(data)
        self._apply_fixes(data)
        filled = set(data.record)
        given = self._scoped_defaults(data)
        self._fill(data, self.fixes.defaults)
        data.defaulted = (set(data.record) - filled) | given
        for name in ordered(data.defaulted):
            # The value that was given can be missing in NetBox too, and then has a fix of its own.
            data.scopes[name] = scope_of(name, data.record)
            data.record.update(self.fixes.for_value(name, data.record[name], data.scopes[name]) or {})
        data.defaulted |= in_blank_cells
        self._finish(data)
        for name in list(data.record):
            self._convert(data, name)
        for name, numbers in self.fixes.clear.items():
            if row.number in numbers:
                data.record.pop(name, None)
                data.original.pop(name, None)
                data.problems = [problem for problem in data.problems if problem.field != name]
                if name == 'rack':
                    # A rack unit means nothing without its rack.
                    for other in ('position', 'face'):
                        data.record.pop(other, None)
                if name == 'comments':
                    data.comments = []
                if name == 'mgmt_ip':
                    data.address_left_out = bool(data.addresses)
                    data.addresses = []
                    data.vlan_name = ''
        return data

    # Where the values come from

    def _read_cells(self, data):
        cells = data.row.values
        for index, name in self.columns:
            text = cells[index] if index < len(cells) else ''
            if values.is_blank(text):
                continue
            if name == 'comments':
                data.comments.append(f'{self.headers[index]}: {text}' if self.label_comments else text)
            else:
                data.original[name] = text
        if note := self.cell_notes.get(str(data.row.number)):
            data.comments.append(note)

    def _read_edits(self, data):
        """Values from Edit Row replace those of the file, also with nothing. Those from Edit Rows come after them."""
        edits = {**data.row.edits, **self.fixes.edits.get(data.row.number, {})}
        data.edited = set(edits)
        for name, text in edits.items():
            if name == 'comments':
                data.comments = [text] if text else []
            elif name in self.type.fields:
                data.original.pop(name, None)
                if text:
                    data.original[name] = text

    def _move_remarks(self, data):
        """Take remarks out of the columns that they do not belong to."""
        for name, text in list(data.original.items()):
            how = self.fixes.remarks.get((name, text))
            if how is None:
                continue
            if how == 'keep':
                data.kept.add(name)
                continue
            value, remark = values.split_remark(self.type.fields[name], text) or ('', text)
            if value:
                data.original[name] = value
            else:
                del data.original[name]
                if name == 'rack':
                    data.original.pop('position', None)  # means nothing without a rack
                    data.original.pop('face', None)
            if how == 'comments' and not any(remark in comment for comment in data.comments):
                data.comments.append(f'{self.names.get(name) or self.type.fields[name].label}: {remark}')

    def _clean_up(self, data):
        """Remove domains and change capitals, as selected in step 2. Values that were entered stay as they are."""
        for name, rule in self.options.get('cleanup', {}).items():
            text = data.original.get(name)
            if not text or name not in self.type.fields or name in data.edited:
                continue
            if name not in data.kept and values.split_remark(self.type.fields[name], text):
                continue  # a remark is reported as it is in the file
            cleaned = cleanup.clean(rule, text)
            if cleaned != text:
                data.original[name], data.uncleaned[name] = cleaned, text
        self._keep_full_name(data)

    def _keep_full_name(self, data):
        """The name with its domain becomes the DNS name, also when another name was entered."""
        if not self.options.get('cleanup', {}).get('name', {}).get('dns') or 'mgmt_dns' in data.edited:
            return
        index = next((index for index, name in self.columns if name == 'name'), None)
        text = data.row.values[index] if index is not None and index < len(data.row.values) else ''
        if values.is_full_dns_name(text):
            data.original.setdefault('mgmt_dns', text)

    def _fill(self, data, source):
        """Values for fields that are still blank."""
        for name, text in source.items():
            if name not in self.type.fields or not text:
                continue
            if name == 'comments':
                data.comments = data.comments or [text]
            elif not data.original.get(name) and not data.record.get(name):
                data.original[name] = data.record[name] = text
                if name == 'face':
                    data.filled_face = True

    def _add_constants(self, data):
        """
        Values for every row, from step 2. A value from the file or from Edit
        Row comes first. Returns the fields that have a column, but a blank cell
        in this row: an existing object keeps its own value for those.
        """
        constants = {name: text for name, text in self.options.get('constants', {}).items()
                     if name not in data.row.edits}
        blank = {name for name in constants if name in self.names and not data.original.get(name)}
        self._fill(data, constants)
        return blank & set(data.original)

    def _scoped_defaults(self, data):
        """
        Values for blank fields of rows with a certain scope. They replace the
        scope too: a device type brings its manufacturer along.
        """
        given = set()
        for (name, scope), values_ in self.fixes.scoped_defaults.items():
            if name in data.original or scope not in (scope_of(name, data.record), scope_of(name, data.original)):
                continue
            for other, text in values_.items():
                data.original.setdefault(other, text)
                data.record[other] = text
                given.add(other)
            break
        return given

    def _apply_fixes(self, data):
        record = data.record = {}
        for name in ordered(data.original):
            text = data.original[name]
            if self.type.fields[name].kind == 'objects':
                items = [item.strip() for item in text.replace(';', ',').split(',') if item.strip()]
                changed = [(self.fixes.for_value(name, item, ()) or {name: item})[name] for item in items]
                record[name] = ','.join(dict.fromkeys(item for item in changed if item))
                continue
            data.scopes[name] = scope_of(name, record)
            # A fix for the manufacturer may have changed the scope since the device type was looked at.
            record.update(self.fixes.for_value(name, text, data.scopes[name])
                          or self.fixes.for_value(name, text, scope_of(name, data.original)) or {name: text})
        # An address in the column of a location can become the site, which leaves the location blank.
        data.record = {name: text for name, text in record.items() if text}

    def _finish(self, data):
        record = data.record
        # NetBox rejects a rack face without a position, and devices outside racks are normal.
        if data.filled_face and not record.get('position'):
            record.pop('face', None)
            data.original.pop('face', None)
        parts = [record.get(name, '') for name in self.options.get('name_from', []) if name]
        if 'name' in self.type.fields and not record.get('name') and parts and all(parts):
            record['name'] = '-'.join(parts)[:64]
        if data.comments and 'comments' in self.type.fields:
            record['comments'] = '\n\n'.join(data.comments)

    # Reading values

    def _convert(self, data, name):
        info = self.type.fields[name]
        text = data.record[name]
        if (info.kind in ('mac', 'address', 'integer', 'decimal') or name in ('serial', 'asset_tag')) and \
                name not in data.kept and not self._is_readable(info, text) and values.split_remark(info, text):
            del data.record[name]
            data.problems.append(remark_problem(name, data.original.get(name, text)))
            return
        try:
            if info.kind == 'boolean':
                data.record[name] = values.to_boolean(text)
            elif info.kind in ('integer', 'decimal'):
                data.record[name] = values.to_number(text, whole=info.kind == 'integer' or name == 'position')
            elif info.kind in ('date', 'datetime'):
                data.record[name] = values.to_date(text, self.fixes.order)
            elif info.kind == 'id':
                data.record[name] = values.to_id(text)
            elif info.kind == 'parts':
                data.parts[name] = values.to_parts(text)
                data.record[name] = str(len(data.parts[name]))
            elif info.kind == 'mac':
                data.record[name] = values.to_mac(text)
            elif info.kind == 'dns':
                data.record[name] = values.to_dns_name(text)
            elif info.kind == 'choice':
                data.record[name] = values.exact_choice(info, text) or text
            elif info.kind == 'address':
                self._address(data, name, text)
            elif name == 'description' and len(text) > DESCRIPTION_LENGTH:
                self._long_description(data, text)
        except ValueProblem as exc:
            del data.record[name]
            # Dates are one question for the whole file. Other values are one per value.
            value = '' if exc.kind == 'date_order' else text
            data.problems.append(Problem(exc.kind, name, value, message='' if exc.kind == 'date_order' else str(exc)))

    @staticmethod
    def _is_readable(info, text):
        """True for a value that needs no closer look. The word DHCP is one too."""
        try:
            if info.kind == 'mac':
                values.to_mac(text)
            elif info.kind == 'address':
                values.split_addresses(text)
            else:
                return False
        except ValueProblem:
            return False
        return True

    def _address(self, data, name, text):
        addresses, data.dhcp = values.split_addresses(text)
        if name == 'address' and len(addresses) > 1:
            raise ValueProblem(_('Each row must have one IP address.'))
        if data.dhcp and name == 'address' and not data.record.get('status'):
            data.record['status'] = 'dhcp'
        if not addresses:
            if name == 'address':
                raise ValueProblem(_('Each row must have one IP address.'))
            del data.record[name]
            return
        data.vrf = (data.record.get('vrf') if name == 'address' else self.options.get('mgmt_vrf')) or ''
        vrf = self.masks.vrf(data.vrf)
        found = []
        for address in addresses:
            network, source = self.masks.with_mask(address, vrf, is_final=name in data.edited)
            found.append((network, source in (None, REPLACED)))
            if source and name not in data.notes:
                data.notes[name] = source
        data.addresses = found
        data.has_mask = found[0][1]
        if name == 'mgmt_ip' and self.options.get('mgmt_name') != 'fixed':
            # All addresses of a row are assigned to one interface, so they must not be in different VLANs.
            vlans = {self.masks.vlan_of(network.ip, vrf) for network, _given in found} - {None}
            data.vlan_name = f'Vlan{vlans.pop()}' if len(vlans) == 1 else ''
        data.record[name] = ', '.join(str(network) for network, _given in found)

    def _long_description(self, data, text):
        how = self.fixes.long.get('description')
        if how == 'cut':
            data.record['description'] = text[:DESCRIPTION_LENGTH - 1].rstrip() + '…'
        elif how == 'comments' and 'comments' in self.type.fields:
            del data.record['description']
            data.comments.insert(0, text)
            data.record['comments'] = '\n\n'.join(data.comments)
        else:
            data.problems.append(Problem('long', 'description'))


def add_slug(record, fields):
    """A slug made from the name, for types that need one and files that have none."""
    if 'slug' in fields and not record.get('slug'):
        text = record.get('name') or record.get('model')
        if text and (slug := slugify(text)):
            record['slug'] = slug


def steady_clean(form):
    """
    Keep two mistakes in the import forms of others from ending the validation:
    - Some plugins raise ValueError when a combination of values is wrong. That
      would hide what is wrong with single fields.
    - The form for config templates in NetBox 4.7.0 and 4.7.1 returns the template
      code instead of all values.
    """
    clean = form.clean

    def steady():
        try:
            cleaned = clean()
        except ValueError as exc:
            raise ValidationError(str(exc)) from exc
        # With None, Django keeps the values that the form already has.
        return cleaned if isinstance(cleaned, dict) else None

    form.clean = steady
