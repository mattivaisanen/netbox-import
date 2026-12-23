"""Excel files to download: a template for a type, and the rows that still have problems."""
import io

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


def _finish(book, filename):
    from openpyxl.styles import Font

    for sheet in book.worksheets:
        for cell in sheet[1]:
            cell.font = Font(bold=True)
        for column in sheet.columns:
            width = max(len(str(cell.value or '')) for cell in column[:50])
            sheet.column_dimensions[column[0].column_letter].width = min(max(width + 2, 10), 50)
        sheet.freeze_panes = 'A2'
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
    book = _book()
    sheet = book.active
    sheet.title = (import_.sheet or _('Rows'))[:31].translate({ord(c): ' ' for c in '[]:*?/\\'})
    _write(sheet, [[*import_.headers, _('Problem')]] + [
        [*row.values, '; '.join(str(groups.get(item['key'], '')) for item in row.problems)] for row in rows
    ])
    return _finish(book, f'{slugify(import_.name.rsplit(".", 1)[0]) or "import"}-problems')
