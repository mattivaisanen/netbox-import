"""
Reading Excel files (.xlsx) with little memory.

openpyxl keeps an object for every cell, also for blank ones that only have a
color. A file of 1 MB can need several GB that way, which stops the whole
server. So the XML is read here as a stream, and only text is kept. openpyxl
still converts dates.
"""
import datetime
import io
import posixpath
import re
import zipfile
from dataclasses import dataclass, field
from decimal import Decimal
from xml.parsers import expat

from openpyxl.styles.numbers import BUILTIN_FORMATS, is_date_format, is_timedelta_format
from openpyxl.utils.datetime import MAC_EPOCH, WINDOWS_EPOCH, from_excel, from_ISO8601

#: Bytes read at a time.
CHUNK = 256 * 1024


class TooMuchData(Exception):
    """The file goes beyond a limit that protects the server."""


class TooManyRows(Exception):
    """A sheet has data below the last row that is read."""

    def __init__(self, sheet, number):
        self.sheet, self.number = sheet, number
        super().__init__()


@dataclass
class Budget:
    """What one file may use. Everything that is kept in memory is counted."""
    #: Bytes of unpacked XML.
    unpacked: int
    #: Cells, with the blank ones between others.
    cells: int
    #: Characters in all cells together.
    text: int

    def use(self, unpacked=0, cells=0, text=0):
        self.unpacked -= unpacked
        self.cells -= cells
        self.text -= text
        if min(self.unpacked, self.cells, self.text) < 0:
            raise TooMuchData


@dataclass
class Sheet:
    name: str
    #: Rows of text cells, without blank cells at the end.
    rows: list = field(default_factory=list)
    #: {row number: cell notes}
    comments: dict = field(default_factory=dict)
    #: Cells filled from a merged cell.
    merged: int = 0
    hidden: int = 0


def cell_text(value, number_format=''):
    """The value of an Excel cell as the text a person would type."""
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
            return text.zfill(len(number_format)) if re.fullmatch('0+', number_format) else text
        return repr(round(value, 10)) if isinstance(value, float) else str(value)
    return str(value)


def read(content, max_rows, max_columns, budget):
    """The visible sheets of a file, as a list of Sheet. Raises TooMuchData, TooManyRows or an error of the parser."""
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        return Workbook(archive, max_rows, max_columns, budget).sheets()


class Workbook:
    def __init__(self, archive, max_rows, max_columns, budget):
        self.archive = archive
        self.max_rows, self.max_columns = max_rows, max_columns
        self.budget = budget
        self.names = set(archive.namelist())
        self.strings = []
        self.styles = []

    def sheets(self):
        path = next(target for kind, target in self._relations('').values() if kind == 'officeDocument')
        relations = self._relations(path)
        found, properties = [], {}

        def start(name, attrs):
            if name == 'workbookPr':
                properties.update(attrs)
            elif name == 'sheet':
                found.append(attrs)
                self.budget.use(cells=1)

        self._parse(path, start)
        self.epoch = MAC_EPOCH if _is_true(properties.get('date1904')) else WINDOWS_EPOCH
        for kind, target in relations.values():
            if kind == 'sharedStrings':
                self.strings = self._read_strings(target)
            elif kind == 'styles':
                self.styles = self._read_styles(target)
        sheets = []
        for attrs in found:
            # The attribute is r:id. Its prefix can differ.
            key = next((value for name, value in attrs.items() if name.endswith(':id')), '')
            kind, target = relations.get(key, ('', ''))
            if kind == 'worksheet' and attrs.get('state', 'visible') == 'visible':
                sheets.append(self._read_sheet(attrs['name'], target))
        return sheets

    # Parts of the file

    def _parse(self, path, start, end=None, text=None):
        """Send the elements of an XML file to the functions given, without their namespace prefix."""
        parser = expat.ParserCreate()
        parser.buffer_text = True
        parser.StartElementHandler = lambda name, attrs: start(name.rpartition(':')[2], attrs)
        if end:
            parser.EndElementHandler = lambda name: end(name.rpartition(':')[2])
        parser.CharacterDataHandler = text
        # Entities could make a small file endless. Excel does not use them.
        parser.EntityDeclHandler = _reject_entities
        with self.archive.open(path) as file:
            while chunk := file.read(CHUNK):
                self.budget.use(unpacked=len(chunk))
                parser.Parse(chunk)
        parser.Parse(b'', True)

    def _relations(self, path):
        """{id: (kind, path)} of what a part of the file refers to."""
        folder, name = posixpath.split(path)
        source = posixpath.join(folder, '_rels', f'{name}.rels')
        found = {}
        if source not in self.names:
            return found

        def start(name, attrs):
            if name == 'Relationship' and attrs.get('TargetMode') != 'External':
                target = posixpath.normpath(posixpath.join('/', folder, attrs['Target'])).lstrip('/')
                found[attrs['Id']] = attrs['Type'].rpartition('/')[2], target
                self.budget.use(cells=1)

        self._parse(source, start)
        return found

    def _read_strings(self, path):
        """The texts that cells refer to by number."""
        found, reader = [], TextReader(self.budget)

        def start(name, attrs):
            if name == 'si':
                reader.clear()
            reader.start(name)

        def end(name):
            reader.end(name)
            if name == 'si':
                self.budget.use(cells=1)
                found.append(reader.text())

        # Counted on their own, because a cell that uses a text counts too.
        cells, text = self.budget.cells, self.budget.text
        self._parse(path, start, end, reader.add)
        self.budget.cells, self.budget.text = cells, text
        return found

    def _read_styles(self, path):
        """[(number format, is a date, is a duration)] for every cell style."""
        formats, used, inside = dict(BUILTIN_FORMATS), [], []

        def start(name, attrs):
            if name == 'cellXfs':
                inside.append(name)
            elif name == 'numFmt' and 'numFmtId' in attrs:
                formats[int(attrs['numFmtId'])] = attrs.get('formatCode', '')
            elif name == 'xf' and inside:
                self.budget.use(cells=1)
                used.append(int(attrs.get('numFmtId', 0)))

        def end(name):
            if name == 'cellXfs':
                inside.clear()

        self._parse(path, start, end)
        known = {number: (code := formats.get(number) or '', is_date_format(code), is_timedelta_format(code))
                 for number in set(used)}
        return [known[number] for number in used]

    def _read_sheet(self, name, path):
        reader = SheetReader(self, Sheet(name))
        self._parse(path, reader.start, reader.end, reader.text.add)
        sheet = reader.finish()
        for kind, target in self._relations(path).values():
            if kind == 'comments' and target in self.names:
                self._read_comments(sheet, target)
        return sheet

    def _read_comments(self, sheet, path):
        found, reader, place = [], TextReader(self.budget), []

        def start(name, attrs):
            if name == 'comment':
                reader.clear()
                place[:] = position(attrs['ref'])
            reader.start(name)

        def end(name):
            reader.end(name)
            if name == 'comment' and (text := reader.text().strip()):
                self.budget.use(cells=1)
                if place[0] <= self.max_rows and place[1] <= self.max_columns:
                    found.append((*place, text))

        self._parse(path, start, end, reader.add)
        for row, _column, text in sorted(found):
            sheet.comments.setdefault(row, []).append(text)
        sheet.comments = {str(row): '\n'.join(texts) for row, texts in sheet.comments.items()}


class TextReader:
    """Collects the text between the start and the end of an element. Leaves out how to pronounce it (rPh)."""

    def __init__(self, budget, names=('t',)):
        self.budget = budget
        self.names = names
        self.parts = []
        self.is_open = self.is_sound = False

    def clear(self):
        self.parts = []

    def start(self, name):
        if name == 'rPh':
            self.is_sound = True
        self.is_open = name in self.names and not self.is_sound

    def end(self, name):
        if name == 'rPh':
            self.is_sound = False
        self.is_open = False

    def add(self, text):
        if self.is_open:
            self.budget.use(text=len(text))
            self.parts.append(text)

    def text(self):
        # Excel writes _x005F_ for an underscore that could be read as the start of a code.
        return ''.join(self.parts).replace('x005F_', '')


class SheetReader:
    """Turns the elements of a sheet into rows of text."""

    def __init__(self, book, sheet):
        self.book, self.sheet = book, sheet
        self.text = TextReader(book.budget, ('v', 't'))
        self.number = self.column = 0
        self.cell = None  # (kind, style) of the cell that is being read
        self.hidden = []
        self.areas = []

    def start(self, name, attrs):
        if name == 'c':
            place = attrs.get('r')
            self.column = position(place)[1] if place else self.column + 1
            self.cell = attrs.get('t', 'n'), int(attrs.get('s') or 0)
            if self.text.parts:
                self.text.clear()
        elif self.cell:
            self.text.start(name)
        elif name == 'row':
            self.number = int(float(attrs['r'])) if 'r' in attrs else self.number + 1
            self.column = 0
            if _is_true(attrs.get('hidden')) and self.number <= self.book.max_rows:
                self.hidden.append(self.number)
        elif name == 'mergeCell':
            self._add_area(attrs['ref'])

    def end(self, name):
        if name == 'c':
            if self.text.parts:
                # Only the text that is kept counts, not the number of a shared text or a date.
                self.book.budget.text += sum(map(len, self.text.parts))
                self._add_cell(*self.cell)
            self.cell = None
        elif self.cell:
            self.text.end(name)

    def _add_cell(self, kind, style):
        if self.column > self.book.max_columns:
            return
        text = self._value(kind, style, self.text.parts)
        if not text.strip():
            return
        if self.number > self.book.max_rows:
            raise TooManyRows(self.sheet.name, self.number)
        self._put(self.number, self.column, text)

    def _put(self, number, column, text):
        self.book.budget.use(text=len(text))
        rows = self.sheet.rows
        while len(rows) < number:
            rows.append([])
        row = rows[number - 1]
        row.extend([''] * (column - len(row)))
        row[column - 1] = text

    def _value(self, kind, style, parts):
        """The text of a cell, from what the file has for it."""
        text = ''.join(parts)
        if kind == 's':
            return self.book.strings[int(text)]
        if kind == 'b':
            return cell_text(bool(int(text)))
        if kind == 'd':
            return cell_text(from_ISO8601(text))
        if kind != 'n':
            return text  # the result of a formula, an error such as #N/A, or a text of its own
        value = float(text) if re.search('[.eE]', text) else int(text)
        code, is_date, is_duration = self.book.styles[style] if style < len(self.book.styles) else ('', False, False)
        if is_date:
            try:
                value = from_excel(value, self.book.epoch, timedelta=is_duration)
            except (OverflowError, ValueError):
                return '#VALUE!'
        return cell_text(value, code)

    def _add_area(self, ref):
        first, _colon, last = ref.partition(':')
        (top, column), (bottom, last_column) = position(first), position(last or first)
        # A wide merged cell is a title. One that goes down belongs to every row it covers.
        if column == last_column <= self.book.max_columns and top < bottom and top <= self.book.max_rows:
            self.book.budget.use(cells=1)
            self.areas.append((top, column, min(bottom, self.book.max_rows)))

    def finish(self):
        """Fill the merged cells, and count what is kept."""
        sheet = self.sheet
        for top, column, bottom in self.areas:
            row = sheet.rows[top - 1] if top <= len(sheet.rows) else []
            text = row[column - 1] if column <= len(row) else ''
            if not text:
                continue
            for number in range(top + 1, bottom + 1):
                self.book.budget.use(cells=1)
                self._put(number, column, text)
                sheet.merged += 1
        self.book.budget.use(cells=len(sheet.rows) * max(map(len, sheet.rows), default=0))
        sheet.hidden = sum(number <= len(sheet.rows) for number in self.hidden)
        return sheet


def position(ref):
    """(row, column) of a cell such as B12."""
    letters = ref.rstrip('0123456789')
    column = 0
    for letter in letters:
        column = column * 26 + ord(letter) - 64
    return int(ref[len(letters):]), column


def _is_true(text):
    return text in ('1', 'true')


def _reject_entities(*args):
    raise ValueError('The file contains XML entities.')
