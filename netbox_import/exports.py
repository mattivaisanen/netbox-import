"""Excel files to download: a template for a type, and the rows that still have problems."""
import io
from itertools import chain, islice, zip_longest

from django.http import HttpResponse
from django.utils.text import slugify
from django.utils.translation import gettext as _

from .groups import describe

CONTENT_TYPE = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
#: Most allowed values listed for one field.
MAX_VALUES = 500


def _book():
    from openpyxl import Workbook

    return Workbook()


def _write(sheet, rows):
    """Write rows as text, so that no cell can run as a formula."""
    from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE

    for number, row in enumerate(rows, start=1):
        for column, value in enumerate(row, start=1):
            cell = sheet.cell(number, column)
            cell.value = ILLEGAL_CHARACTERS_RE.sub('', str(value))
            cell.data_type = 's'
            cell.number_format = '@'


def _long_list(title, headers, lines, filename):
    """A file with one sheet that is written row by row, so that a long list needs little memory."""
    from openpyxl import Workbook
    from openpyxl.cell import WriteOnlyCell
    from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
    from openpyxl.styles import Font
    from openpyxl.utils import get_column_letter

    def cells(line, font=None):
        for value in line:
            cell = WriteOnlyCell(sheet, ILLEGAL_CHARACTERS_RE.sub('', str(value)))
            # As text, so that no cell can run as a formula.
            cell.data_type, cell.number_format = 's', '@'
            if font:
                cell.font = font
            yield cell

    book = Workbook(write_only=True)
    sheet = book.create_sheet(title)
    lines = iter(lines)
    first = [headers, *islice(lines, 49)]
    # These have to be known before the first row is written.
    for index, texts in enumerate(zip_longest(*first, fillvalue=''), start=1):
        sheet.column_dimensions[get_column_letter(index)].width = _width(texts)
    sheet.freeze_panes = 'A2'
    for number, line in enumerate(chain(first, lines)):
        sheet.append(cells(line, None if number else Font(bold=True)))
    return _response(book, filename)


def _width(texts):
    return min(max(max(len(str(text or '')) for text in texts) + 2, 10), 50)


def _finish(book, filename):
    from openpyxl.styles import Font

    for sheet in book.worksheets:
        for cell in sheet[1]:
            cell.font = Font(bold=True)
        for column in sheet.columns:
            sheet.column_dimensions[column[0].column_letter].width = _width(cell.value for cell in column[:50])
        sheet.freeze_panes = 'A2'
    return _response(book, filename)


def _response(book, filename):
    buffer = io.BytesIO()
    book.save(buffer)
    response = HttpResponse(buffer.getvalue(), content_type=CONTENT_TYPE)
    response['Content-Disposition'] = f'attachment; filename="{filename}.xlsx"'
    return response


def template(import_type, user):
    """An empty list with the right columns, and drop-down lists for fields with fixed values."""
    from openpyxl.utils import get_column_letter
    from openpyxl.worksheet.datavalidation import DataValidation

    from .inputs import options_for

    book = _book()
    sheet = book.active
    sheet.title = str(import_type)[:31]
    fields = sorted((info for info in import_type.fields.values() if info.is_value),
                    key=lambda info: not info.required)
    _write(sheet, [[info.label for info in fields]])
    values = book.create_sheet(_('Allowed Values'))
    lists = []
    for index, info in enumerate(fields, start=1):
        options = options_for(info, user, limit=MAX_VALUES)
        if options:
            lists.append((index, info, [label for _value, label in options]))
    height = max((len(labels) for _index, _info, labels in lists), default=0)
    _write(values, [[info.label for _index, info, _labels in lists]] + [
        [labels[row] if row < len(labels) else '' for _index, _info, labels in lists] for row in range(height)
    ])
    for column, (index, _info, labels) in enumerate(lists, start=1):
        letter = get_column_letter(column)
        rule = DataValidation(
            type='list', allow_blank=True, showErrorMessage=False,
            formula1=f"'{values.title}'!${letter}$2:${letter}${len(labels) + 1}")
        sheet.add_data_validation(rule)
        target = get_column_letter(index)
        rule.add(f'{target}2:{target}1000')
    return _finish(book, f'{slugify(str(import_type))}-template')


def problem_rows(import_, import_type, rows, user):
    """The rows as they are in the file, with what is wrong in the last column."""
    groups = {group['key']: describe(group, import_type, user)['title']
              for group in import_.check_result.get('groups', [])}
    title = (import_.sheet or _('Rows'))[:31].translate({ord(c): ' ' for c in '[]:*?/\\'})
    lines = ([*row.values, '; '.join(str(groups.get(item['key'], '')) for item in row.problems)]
             for row in rows.iterator(chunk_size=500))
    return _long_list(title, [*import_.headers, _('Problem')], lines,
                      f'{slugify(import_.name.rsplit(".", 1)[0]) or "import"}-problems')
