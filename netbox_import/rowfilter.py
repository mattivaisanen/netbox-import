"""The filter above the list of rows on Check Rows."""
from django.utils.translation import gettext as _

from .choices import RowStateChoices

#: Fields with their own list of values. More do not fit in one line.
MAX_SELECTS = 4
#: These come first when there are more. The others are found under Other column.
PREFERRED = ('site', 'status', 'device_type', 'role', 'type', 'location')
#: A longer list of values is slower to use than the search field.
MAX_VALUES = 200
#: The same for a column in the list of all other columns.
MAX_OTHER_VALUES = 50
#: Stands for a blank cell in the address of the page, as in NetBox's own filters.
BLANK = 'null'

#: The tabs above the list: {name in the address: states}.
STATES = {
    'new': [RowStateChoices.NEW], 'change': [RowStateChoices.CHANGE], 'same': [RowStateChoices.SAME],
    'problem': [RowStateChoices.PROBLEM], 'skipped': [RowStateChoices.SKIPPED], 'done': [RowStateChoices.IMPORTED],
    'waiting': [RowStateChoices.WAITING], 'returned': [RowStateChoices.RETURNED],
    'rejected': [RowStateChoices.REJECTED],
    'withdrawn': [RowStateChoices.WITHDRAWN],
}


class RowFilter:
    """
    What the user searches for, applied to the values that the list shows. The
    search field also looks at the cells of the file.

    An import has a few thousand rows at most, and all of them are needed for
    the lists of values, so they are compared here and not in the database.
    """

    def __init__(self, import_, import_type, params, keys=None):
        """With `keys`, only rows that belong to one of these problems are found."""
        self.search = params.get('q', '').strip()
        self.selected = {name: value for name in import_type.fields if (value := params.get(f'field-{name}'))}
        self.type = import_type
        self.headers = import_.headers
        self.matched = import_.options.get('columns', [])
        self.column, self.column_value = self._read_column(params.get('column', ''))
        self.is_active = bool(self.search or self.selected or self.column is not None)
        self.values = {}
        self.cells = [set() for _header in self.headers]
        self.total = 0
        self.found = []  # [(pk, number, state)]
        for pk, number, state, preview, problems, cells in import_.rows.values_list(
                'pk', 'number', 'state', 'preview', 'problems', 'values').iterator(chunk_size=500):
            self.total += 1
            for name in import_type.fields:
                self.values.setdefault(name, set()).add(_text(preview, name))
            for known, cell in zip(self.cells, cells):
                known.add(_cell(cell))
            if keys is not None and not any(item['key'] in keys for item in problems):
                continue
            if self._matches(number, preview, cells):
                self.found.append((pk, number, state))

    def _read_column(self, text):
        """(index of the column, value) from 3:Scrapped, or (None, '')."""
        index, _colon, value = text.partition(':')
        if index.isdecimal() and len(index) < 5 and int(index) < len(self.headers):
            return int(index), value
        return None, ''

    def _matches(self, number, preview, cells):
        if any(_text(preview, name) != ('' if value == BLANK else value) for name, value in self.selected.items()):
            return False
        if self.column is not None and _cell(cells[self.column] if self.column < len(cells) else '') != \
                self.column_value:
            return False
        if not self.search or self.search == str(number):
            return True
        wanted = self.search.casefold()
        # The cells of the file include what the list has no column for, such as Comments.
        if any(wanted in str(cell or '').casefold() for cell in cells):
            return True
        # The previous value of a changed field is on the page too.
        return any(wanted in str(shown.get(part) or '').casefold()
                   for shown in preview.values() for part in ('text', 'old'))

    def count(self, state=''):
        return sum(1 for _pk, _number, found in self.found if state not in STATES or found in STATES[state])

    def rows(self, import_, state=''):
        if state in STATES or len(self.found) < import_.rows.count():
            return import_.rows.filter(
                pk__in=[pk for pk, _number, found in self.found if state not in STATES or found in STATES[state]])
        return import_.rows.all()

    def to_edit(self, state):
        """The numbers of the found rows that can still be edited."""
        return [number for _pk, number, found in self.found
                if (state not in STATES or found in STATES[state]) and found not in RowStateChoices.DONE]

    def to_skip(self, state, skipped):
        """The numbers of the found rows that can still be skipped. `skipped`: rows left out already."""
        return [number for _pk, number, found in self.found
                if (state not in STATES or found in STATES[state]) and number not in skipped
                and found not in (*RowStateChoices.DONE, RowStateChoices.SKIPPED)]

    def describe(self):
        """The filter in words, for example: State: Scrapped, Site: Birch Hall."""
        parts = [f'"{self.search}"'] if self.search else []
        parts += [f'{self.type.fields[name].label}: {_("Blank") if value == BLANK else value}'
                  for name, value in self.selected.items()]
        if self.column is not None:
            parts.append(self._column_label(self.column, self.column_value))
        return ', '.join(parts)

    def _column_label(self, index, value):
        name = self.headers[index] or _('Column {number}').format(number=index + 1)
        return f'{name}: {value or _("Blank")}'

    def selects(self):
        """The fields to select a value of, in the order of the columns: [{'name', 'label', 'options', 'value'}]."""
        ordered = self.type.column_order(self.values)
        useful = [name for name in ordered if self.type.fields[name].kind in ('object', 'choice', 'boolean')
                  and 1 < len(self.values[name]) <= MAX_VALUES]
        useful.sort(key=lambda name: PREFERRED.index(name) if name in PREFERRED else len(PREFERRED))
        # A field in use stays visible, also when a correction has removed its value from the rows.
        names = {*useful[:MAX_SELECTS], *self.selected}
        shown = []
        for name in (name for name in ordered if name in names):
            info, value, values = self.type.fields[name], self.selected.get(name, ''), self.values[name]
            texts = sorted((values | {value}) - {'', BLANK}, key=str.casefold)
            options = [('', _('All')), *((text, text) for text in texts)]
            if '' in values or value == BLANK:
                options.append((BLANK, _('Blank')))
            shown.append({'name': f'field-{name}', 'id': f'filter-{name}', 'label': info.label, 'options': options,
                          'value': value})
        if other := self._other_columns(names):
            shown.append(other)
        return shown

    def _other_columns(self, names):
        """
        One list for all other columns of the file, also those that are not
        imported. Columns with many different values are left to the search field.
        """
        # A column where nearly every row has its own value, such as names, would only make the list long.
        limit = min(MAX_OTHER_VALUES, max(10, self.total / 2))
        options = []
        for index, values in enumerate(self.cells):
            is_used = index == self.column
            is_shown = index < len(self.matched) and self.matched[index] in names
            if not is_used and (is_shown or not 1 < len(values) <= limit):
                continue
            values = values | {self.column_value} if is_used else values
            options += [(f'{index}:{value}', self._column_label(index, value))
                        for value in sorted(values, key=lambda value: (not value, value.casefold()))]
        if not options:
            return None
        value = '' if self.column is None else f'{self.column}:{self.column_value}'
        return {'name': 'column', 'id': 'filter-column', 'label': _('Other column'),
                'options': [('', _('All')), *options], 'value': value, 'is_wide': True}


def _cell(value):
    return str(value or '').strip()


def _text(preview, name):
    return str(preview.get(name, {}).get('text') or '')
