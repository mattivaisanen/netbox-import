"""The filter above the list of rows on Check Rows."""
from django.utils.translation import gettext as _

from .choices import RowStateChoices

#: Fields with their own list of values. More do not fit in one or two lines.
MAX_SELECTS = 6
#: A longer list of values is slower to use than the search field.
MAX_VALUES = 200
#: Stands for a blank cell in the address of the page, as in NetBox's own filters.
BLANK = 'null'

#: The tabs above the list: {name in the address: states}.
STATES = {
    'new': [RowStateChoices.NEW], 'change': [RowStateChoices.CHANGE], 'same': [RowStateChoices.SAME],
    'problem': [RowStateChoices.PROBLEM], 'skipped': [RowStateChoices.SKIPPED], 'done': RowStateChoices.DONE,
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
        self.is_active = bool(self.search or self.selected)
        self.type = import_type
        self.values = {}
        self.found = []  # [(pk, state)]
        for pk, number, state, preview, problems, cells in import_.rows.values_list(
                'pk', 'number', 'state', 'preview', 'problems', 'values'):
            for name in import_type.fields:
                self.values.setdefault(name, set()).add(_text(preview, name))
            if keys is not None and not any(item['key'] in keys for item in problems):
                continue
            if self._matches(number, preview, cells):
                self.found.append((pk, state))

    def _matches(self, number, preview, cells):
        if any(_text(preview, name) != ('' if value == BLANK else value) for name, value in self.selected.items()):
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
        return sum(1 for _pk, found in self.found if state not in STATES or found in STATES[state])

    def rows(self, import_, state=''):
        if state in STATES or len(self.found) < import_.rows.count():
            return import_.rows.filter(
                pk__in=[pk for pk, found in self.found if state not in STATES or found in STATES[state]])
        return import_.rows.all()

    def selects(self):
        """The fields to select a value of, in the order of the columns: [{'name', 'label', 'options', 'value'}]."""
        shown = []
        for name in self.type.column_order(self.values):
            info, value = self.type.fields[name], self.selected.get(name, '')
            values = self.values[name]
            useful = info.kind in ('object', 'choice', 'boolean') and 1 < len(values) <= MAX_VALUES
            # A field in use stays visible, also when a correction has removed its value from the rows.
            if not value and (not useful or len(shown) >= MAX_SELECTS):
                continue
            texts = sorted((values | {value}) - {'', BLANK}, key=str.casefold)
            options = [('', _('All')), *((text, text) for text in texts)]
            if '' in values or value == BLANK:
                options.append((BLANK, _('Blank')))
            shown.append({'name': f'field-{name}', 'id': f'filter-{name}', 'label': info.label, 'options': options,
                          'value': value})
        return shown


def _text(preview, name):
    return str(preview.get(name, {}).get('text') or '')
