"""
Turning a file into sheets of plain text cells.

Everything here works in memory. Columns whose name announces passwords are
emptied before anything is stored.
"""
import csv
import datetime
import io
import json
import re
import zipfile
from decimal import Decimal

import yaml
from django.utils.translation import gettext as _

from . import words
from .import_types import part_names
from .settings import get_number

#: Rows searched for the row with the column names.
HEADER_ROWS = 20
#: Most columns read from a sheet.
MAX_COLUMNS = 200
#: An Excel file is a ZIP archive. One that grows beyond this is not opened.
MAX_UNPACKED = 200 * 1024 * 1024

#: A number that Excel has rounded, such as 1.23E+11: its last digits are lost.
SCIENTIFIC = re.compile(r'^\d([.,]\d+)?E\+\d+$', re.IGNORECASE)


class ReadError(Exception):
    """The file cannot be read. The message is for the user."""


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
            raise ReadError(_('The sheet "{name}" has more than {limit} rows. Split it into smaller files.').format(
                name=sheet['name'], limit=limit))
    return sheets


def _yaml_records(text):
    """The records of a YAML file. A file with several documents counts as one list."""
    documents = [document for document in yaml.safe_load_all(text) if document is not None]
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

def cell_text(cell):
    """The value of an Excel cell as the text a person would type."""
    value = cell.value
    if value is None:
        return ''
    if isinstance(value, bool):
        return 'true' if value else 'false'
    if isinstance(value, datetime.datetime):
        return value.strftime('%Y-%m-%d') if value.time() == datetime.time() else value.strftime('%Y-%m-%d %H:%M:%S')
    if isinstance(value, (datetime.date, datetime.time)):
        return value.isoformat()
    if isinstance(value, (int, float, Decimal)):
        # Excel keeps 15 digits. Longer numbers have lost their end already.
        if abs(value) >= 1e15:
            return f'{value:.6E}'
        if value == int(value):
            text = str(int(value))
            # A format such as 00000 shows the leading zeros that the value itself does not have.
            zeros = cell.number_format or ''
            return text.zfill(len(zeros)) if re.fullmatch('0+', zeros) else text
        return repr(round(value, 10)) if isinstance(value, float) else str(value)
    return str(value)


def read_excel(content):
    import openpyxl

    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            if sum(item.file_size for item in archive.infolist()) > MAX_UNPACKED:
                raise ReadError(_('The Excel file contains too much data. Split it into smaller files.'))
        # Not read-only: that mode knows nothing about merged cells and cell notes.
        book = openpyxl.load_workbook(io.BytesIO(content), data_only=True, keep_links=False)
    except ReadError:
        raise
    except Exception as exc:  # openpyxl raises many kinds of errors for a damaged file
        raise ReadError(_('The Excel file cannot be read. Open it in Excel, save it, and add it again.')) from exc
    return [_excel_sheet(sheet) for sheet in book.worksheets if sheet.sheet_state == 'visible']


def _excel_sheet(sheet):
    limit = get_number('max_rows') + HEADER_ROWS + 1
    rows, comments = [], {}
    for number, row in enumerate(sheet.iter_rows(max_row=min(sheet.max_row, limit), max_col=MAX_COLUMNS), start=1):
        rows.append([cell_text(cell) for cell in row])
        texts = [f'{cell.comment.text}'.strip() for cell in row if cell.comment]
        if texts:
            comments[str(number)] = '\n'.join(texts)
    merged = 0
    for area in sheet.merged_cells.ranges:
        # A wide merged cell is a title. One that goes down belongs to every row it covers.
        if area.min_col != area.max_col or area.min_row > len(rows) or area.min_col > MAX_COLUMNS:
            continue
        value = rows[area.min_row - 1][area.min_col - 1]
        for number in range(area.min_row, min(area.max_row, len(rows))):
            rows[number][area.min_col - 1] = value
            merged += 1
    hidden = [number for number, size in sheet.row_dimensions.items() if size.hidden and number <= len(rows)]
    return new_sheet(sheet.title, rows, comments=comments, merged=merged, hidden=len(hidden))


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
    delimiter = find_delimiter(text)
    if text[:4].lower() == 'sep=':
        text = text.split('\n', 1)[-1]
    try:
        rows = []
        for row in csv.reader(io.StringIO(text, newline=''), delimiter=delimiter):
            rows.append(row)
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
    headers = list(dict.fromkeys(str(key) for item in data for key in item))
    parts = part_names()
    rows = [headers] + [[_part_text(item.get(key)) if key in parts else _record_text(item.get(key))
                         for key in headers] for item in data]
    sheet = new_sheet(name, rows)
    sheet['header_row'] = 1
    return sheet


def _part_text(value):
    """Interfaces of a device type and the like stay a list, which rowdata.py reads again."""
    return json.dumps(value, default=str) if value else ''


def _record_text(value):
    if value is None:
        return ''
    if isinstance(value, bool):
        return 'true' if value else 'false'
    if isinstance(value, dict):
        # NetBox's own exports describe a related object like this.
        return _record_text(next((value[key] for key in ('name', 'model', 'value', 'slug') if key in value), ''))
    if isinstance(value, list):
        return ','.join(_record_text(item) for item in value)
    return str(value)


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
