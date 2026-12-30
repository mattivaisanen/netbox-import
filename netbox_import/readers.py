"""
Turning a file into sheets of plain text cells.

Everything here works in memory. Columns whose name announces passwords are
emptied before anything is stored.
"""
import csv
import io
import json
import re

import yaml
from django.utils.translation import gettext as _

from . import words
from .import_types import part_names
from .settings import get_number

#: Rows searched for the row with the column names.
HEADER_ROWS = 20
#: Most columns read from a sheet.
MAX_COLUMNS = 200
#: An Excel file is a ZIP archive. No more than this is unpacked, in bytes.
MAX_UNPACKED = 200 * 1024 * 1024
#: Most cells and characters kept from one file, in all sheets together. Both decide how much memory it needs.
MAX_CELLS = 2_000_000
MAX_TEXT = 20_000_000
#: Most values, lists and objects read from a YAML file.
MAX_YAML_VALUES = 500_000

#: A number that Excel has rounded, such as 1.23E+11: its last digits are lost.
SCIENTIFIC = re.compile(r'^\d([.,]\d+)?E\+\d+$', re.IGNORECASE)


class ReadError(Exception):
    """The file cannot be read. The message is for the user."""


class TooLarge(ReadError):
    """The file needs more memory than one file may use."""

    def __init__(self):
        super().__init__(_('The file contains too much data to be read safely. Split it into smaller files, or delete '
                           'the sheets and columns that you do not need.'))


def too_many_rows(name, number):
    """The error for a sheet with data in this row, which is below the last one allowed."""
    return ReadError(_(
        'The sheet "{name}" has data in row {number}, but a sheet can have up to {limit} rows. Split it into smaller '
        'files, or delete the rows that you do not need.').format(
            name=name, number=number, limit=get_number('max_rows')))


#: Characters without a width. They come along when text is copied from web pages and system windows.
INVISIBLE = re.compile('[\u200b\u200e\u200f\u202a-\u202e\u2060\ufeff]')
#: A list with at least this many cells in a usual row has headings where only one cell is filled.
MANY_CELLS = 4


def new_sheet(name, rows, **notes):
    """
    A sheet as it is stored: its rows, the row with the column names (from 1)
    and what the user should know about it.
    """
    rows = [[INVISIBLE.sub('', str(cell)).strip() for cell in row[:MAX_COLUMNS]] for row in rows]
    # Spreadsheets often have formatted but unused rows and columns at the end.
    while rows and not any(rows[-1]):
        rows.pop()
    width = max((i + 1 for row in rows for i, cell in enumerate(row) if cell), default=0)
    rows = [(row + [''] * width)[:width] for row in rows]
    secrets = remove_secrets(rows)
    return {
        'name': name,
        'rows': rows,
        'header_row': find_header_row(rows),
        'notes': {**{key: value for key, value in notes.items() if value}, **({'secrets': secrets} if secrets else {})},
    }


def remove_secrets(rows):
    """Empty the columns that hold passwords, except their name. Returns the names."""
    found = {}
    for row in rows[:HEADER_ROWS]:
        for index, cell in enumerate(row):
            # A sentence that mentions a password is not a column name.
            if index not in found and len(cell) <= 40 and words.is_secret(cell):
                found[index] = cell
    for index, name in found.items():
        for row in rows:
            row[index] = name if row[index] == name else ''
    return list(found.values())


def find_header_row(rows):
    """The number (from 1) of the row that most likely has the column names."""
    known = {words.simplify(word) for field, names in words.FIELDS.items() for word in (field, *names)}
    width = max((len(row) for row in rows), default=0)
    best, best_score = 1, -1
    for number, row in enumerate(rows[:HEADER_ROWS], start=1):
        cells = [cell for cell in row if cell]
        if not cells:
            continue
        # Column names are different from each other, are not numbers and fill most of the width.
        texts = [cell for cell in cells if not re.fullmatch(r'[\d.,:/\- ]+', cell)]
        score = len(set(texts)) / width + 2 * sum(words.simplify(cell) in known for cell in cells) / width
        if len(set(cells)) == len(cells) and score > best_score + 0.001:
            best, best_score = number, score
    return best


def read(name, content):
    """The sheets of an uploaded file. Raises ReadError."""
    extension = name.rsplit('.', 1)[-1].lower() if '.' in name else ''
    if content[:4] == b'PK\x03\x04':
        sheets = read_excel(content)
    elif extension == 'xls' or content[:8] == b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1':
        raise ReadError(_('This Excel file has an older format or is password-protected. Save it as an Excel '
                          'Workbook (.xlsx) without a password, and add it again.'))
    elif extension == 'json':
        sheets = [read_records(name, _load(json.loads, content))]
    elif extension in ('yaml', 'yml'):
        sheets = [read_records(name, _load(_yaml_records, content))]
    else:
        if b'\x00' in content[:1000] and content[:2] not in (b'\xff\xfe', b'\xfe\xff'):
            raise ReadError(_('This file type is not supported. Use Excel (.xlsx), CSV, JSON or YAML.'))
        sheets = [read_text(name, decode(content))]
    sheets = [sheet for sheet in sheets if sheet['rows']]
    if not sheets:
        raise ReadError(_('The file does not contain any data.'))
    limit = get_number('max_rows')
    for sheet in sheets:
        if len(sheet['rows']) - sheet['header_row'] > limit:
            raise too_many_rows(sheet['name'], len(sheet['rows']))
    return sheets


class _YamlLoader(yaml.SafeLoader):
    """The safe loader, which also stops at a file that needs too much memory: about 1 KB for each value."""

    def __init__(self, stream):
        super().__init__(stream)
        self.left = MAX_YAML_VALUES

    def _count(self, number):
        self.left -= number
        if self.left < 0:
            raise TooLarge()

    def compose_node(self, parent, index):
        self._count(1)
        return super().compose_node(parent, index)

    def flatten_mapping(self, node):
        # Fields taken over with << are copied, and can be taken over again.
        super().flatten_mapping(node)
        self._count(len(node.value))


def _yaml_records(text):
    """The records of a YAML file. A file with several documents counts as one list."""
    documents = [document for document in yaml.load_all(text, Loader=_YamlLoader) if document is not None]
    if len(documents) == 1:
        return documents[0]
    return [record for document in documents for record in (document if isinstance(document, list) else [document])]


def _load(load, content):
    try:
        return load(decode(content))
    except (ValueError, yaml.YAMLError, RecursionError) as exc:
        raise ReadError(_('The file cannot be read: {error}').format(error=str(exc)[:200])) from exc


def decode(content):
    """Text from bytes. Excel saves CSV in the Windows encoding unless told otherwise."""
    if content[:2] in (b'\xff\xfe', b'\xfe\xff'):
        encodings = ('utf-16',)
    else:
        encodings = ('utf-8-sig', 'cp1252', 'latin-1')
    for encoding in encodings:
        try:
            return content.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ReadError(_('The text encoding of this file is not supported. Save the file as UTF-8 and add it again.'))


#
# Excel
#

def read_excel(content):
    # Loaded when it is first needed, because most pages of NetBox never do.
    from . import excel

    limit = get_number('max_rows')
    try:
        found = excel.read(content, limit + HEADER_ROWS, MAX_COLUMNS,
                           excel.Budget(unpacked=MAX_UNPACKED, cells=MAX_CELLS, text=MAX_TEXT))
    except excel.TooMuchData as exc:
        raise TooLarge() from exc
    except excel.TooManyRows as exc:
        raise too_many_rows(exc.sheet, exc.number) from exc
    except Exception as exc:  # a damaged file can fail in many ways
        raise ReadError(_('The Excel file cannot be read. Open it in Excel, save it, and add it again.')) from exc
    return [new_sheet(sheet.name, sheet.rows, comments=sheet.comments, merged=sheet.merged, hidden=sheet.hidden)
            for sheet in found]


#
# Text
#

def find_delimiter(text):
    """The character between the cells: the one that splits most lines into the same number of cells."""
    first = text.split('\n', 1)[0].strip()
    if first.lower().startswith('sep=') and len(first) == 5:
        return first[4]
    lines = [line for line in text.splitlines()[:50] if line.strip()]
    best, best_score = ',', 0
    for delimiter in '\t;,|':
        counts = [len(row) - 1 for row in csv.reader(lines, delimiter=delimiter)]
        usual = max(set(counts), key=lambda n: (counts.count(n), n), default=0)
        score = counts.count(usual) / len(counts) * min(usual, 5) if counts and usual else 0
        if score > best_score:
            best, best_score = delimiter, score
    return best


def read_text(name, text):
    """CSV, or cells pasted from a spreadsheet."""
    try:
        delimiter = find_delimiter(text)
        if text[:4].lower() == 'sep=':
            text = text.split('\n', 1)[-1]
        rows = []
        for row in csv.reader(io.StringIO(text, newline=''), delimiter=delimiter):
            rows.append(row[:MAX_COLUMNS])
            if len(rows) > get_number('max_rows') + HEADER_ROWS + 1:
                break
    except csv.Error as exc:
        raise ReadError(_('The file cannot be read: {error}').format(error=exc)) from exc
    # Data only: a lone delimiter in a file with one column is not a table.
    return new_sheet(name, rows)


def read_records(name, data):
    """JSON or YAML: a list of objects, or one object that holds such a list."""
    if isinstance(data, dict):
        # The API of NetBox puts the list under "results". Other lists belong to the object itself.
        lists = [value for key, value in data.items()
                 if isinstance(value, list) and (key == 'results' or len(data) == 1)]
        data = lists[0] if lists else [data]
    if not isinstance(data, list) or not all(isinstance(item, dict) for item in data):
        raise ReadError(_('The file must contain a list of objects with the same field names.'))
    if len(data) > get_number('max_rows'):
        raise too_many_rows(name, len(data) + 1)
    headers = list(dict.fromkeys(str(key) for item in data for key in item))[:MAX_COLUMNS]
    parts, reader = part_names(), _RecordReader()
    try:
        rows = [headers] + [[reader.part(item.get(key)) if key in parts else reader.text(item.get(key))
                             for key in headers] for item in data]
    except RecursionError as exc:
        raise ReadError(_('The file cannot be read: {error}').format(error=exc)) from exc
    sheet = new_sheet(name, rows)
    sheet['header_row'] = 1
    return sheet


class _RecordReader:
    """
    Turns values into text. A YAML file can use one list many times inside
    others, so a small file can become a text without end. That is counted here.
    """

    def __init__(self):
        self.left = MAX_TEXT

    def _count(self, text):
        self.left -= len(text) + 1
        if self.left < 0:
            raise TooLarge()
        return text

    def part(self, value):
        """Interfaces of a device type and the like stay a list, which rowdata.py reads again."""
        return ''.join(map(self._count, json.JSONEncoder(default=str).iterencode(value))) if value else ''

    def text(self, value):
        if value is None:
            return self._count('')
        if isinstance(value, bool):
            return 'true' if value else 'false'
        if isinstance(value, dict):
            # NetBox's own exports describe a related object like this.
            return self.text(next((value[key] for key in ('name', 'model', 'value', 'slug') if key in value), ''))
        if isinstance(value, list):
            return ','.join(self.text(item) for item in value)
        return self._count(str(value))


#
# From a sheet to rows
#

def split_sheet(sheet, header_row):
    """
    (column names, [(row number, cells)], numbers of the rows left out).
    Rows without content, totals and headings between the rows are left out.
    """
    rows = sheet['rows']
    seen, headers = {}, []
    for index, cell in enumerate(rows[header_row - 1]):
        name = cell or _('Column {number}').format(number=index + 1)
        seen[name] = seen.get(name, 0) + 1
        headers.append(name if seen[name] == 1 else f'{name} ({seen[name]})')
    data, left_out = [], []
    sizes = sorted(sum(map(bool, cells)) for cells in rows[header_row:] if any(cells))
    has_headings = bool(sizes) and sizes[len(sizes) // 2] >= MANY_CELLS
    for number, cells in enumerate(rows[header_row:], start=header_row + 1):
        filled = [cell for cell in cells if cell]
        if not filled:
            continue
        if len(filled) <= 3 and len(cells) > 3 and filled[0].casefold().rstrip(':') in words.TOTALS:
            left_out.append(number)
        elif len(filled) == 1 and has_headings:
            left_out.append(number)
        elif cells == rows[header_row - 1]:
            left_out.append(number)  # the column names again, as printed lists have on every page
        else:
            data.append((number, cells))
    return headers, data, left_out
