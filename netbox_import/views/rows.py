"""Step 3: the rows and their problems."""
from datetime import UTC, datetime

from django.core.paginator import Paginator
from django.db.models import Count
from django.http import Http404
from django.shortcuts import redirect, render
from django.utils.translation import gettext as _
from django.utils.translation import ngettext
from django.views.generic import View

from .. import additions, approvals, bulk, cleanup, exports, inputs, prefixes
from ..choices import RowStateChoices
from ..fixes import Fixes
from ..groups import describe
from ..import_types import get_type
from ..management_ip import ON_PRIMARY
from ..masks import FROM_PREFIX, REPLACED, SINGLE_HOST
from ..rowdata import file_columns
from ..rowfilter import STATES, RowFilter
from ..runner import NO_ADDRESS, ONLY_NEW
from .run import progress_context
from .shared import StepMixin, check, steps, subtitle, whole_number

ROWS_PER_PAGE = 50
#: Columns in the list of rows. More do not fit a normal screen.
MAX_SHOWN = 8
#: Problems shown at first. A file with more has usually one cause, such as a wrong column.
MAX_GROUPS = 20


class CheckView(StepMixin, View):
    template_name = 'netbox_import/check.html'
    needs_idle = False

    def get(self, request, pk):
        import_ = self.get_import(request, pk)
        approvals.follow(import_)
        if import_.is_busy:
            return render(request, 'netbox_import/busy.html', progress_context(import_, request))
        if 'columns' not in import_.options:
            return redirect('plugins:netbox_import:import_columns', pk=pk)
        if import_.checked_by_id != request.user.pk and not import_.error:
            # The last check showed what another person may see. Look again with this user's permissions.
            return check(import_, request)
        # The list as it was before a row was skipped. Links on the page must not repeat it.
        params = request.GET.copy()
        listed, columns = (params.pop(name, [''])[-1].split(',') for name in ('rows', 'columns'))
        request.GET = params
        numbers = [number for text in listed[:ROWS_PER_PAGE] if (number := whole_number(text, 1, 10 ** 9))]
        return render(request, self.template_name, self.get_context(request, import_, numbers, columns))

    def get_context(self, request, import_, numbers=(), columns=()):
        """With `numbers` and `columns`, the list keeps these rows and columns, whatever the filter finds now."""
        import_type = get_type(import_.model._meta.label_lower)
        counts = dict(import_.rows.values_list('state').annotate(count=Count('pk')).order_by())
        result = import_.check_result
        found = open_problems(import_)
        suggested, in_library, missing, single = lists = bulk.split(found, import_type, request.user)
        shown = single if request.GET.get('all') else single[:MAX_GROUPS]
        groups = [describe(group, import_type, request.user) for group in shown]
        for group in groups:
            if group['can_set']:
                info = import_type.fields[group['field']]
                # Without a suggestion nothing is selected, so that nobody confirms a value by accident.
                # New objects of this import can be selected too. Models are only unique for a manufacturer.
                added = additions.planned_options(import_, info, group)
                group['input'] = inputs.build(info, f'value-{group["key"]}', group.get('initial', ''), request.user,
                                              by_pk=group['field'] == 'device_type',
                                              extra=[('', _('Select a value')), *added])

        state = request.GET.get('state', '')
        problem, field, row_filter = read_filter(request, import_, import_type, found, lists)
        page = Paginator(row_filter.rows(import_, state), ROWS_PER_PAGE).get_page(request.GET.get('page'))
        rows = list(import_.rows.filter(number__in=numbers)) if numbers else list(page)
        names = {name for row in rows for name in row.preview}
        names |= {item['field'] for row in rows for item in row.problems if item['field'] in import_type.fields}
        names = import_type.column_order(names - {'comments', 'manufacturer', 'slug'})
        if field in names[MAX_SHOWN:]:
            # The rows of one problem are of little use without the column that the problem is about.
            names.remove(field)
            names.insert(MAX_SHOWN - 1, field)
        names = with_changes(names, rows, field)
        names = [name for name in columns if name in import_type.fields] or names
        skipped = Fixes(import_.fixes).skipped
        shown_rows = [{**shown_row(row, names, skipped, import_.options.get('cleanup', {})),
                       'file_columns': file_columns(import_, import_type, row)} for row in rows]
        labels = [(_('All'), '', row_filter.count(), 'secondary')]
        for label, name, color in (
            (_('New'), 'new', 'secondary'), (_('Change'), 'change', 'secondary'), (_('No Change'), 'same', 'secondary'),
            (_('Problems'), 'problem', 'red'), (_('Skipped'), 'skipped', 'secondary'),
            (_('Imported'), 'done', 'secondary'), (_('Waiting for Approval'), 'waiting', 'yellow'),
            (_('Sent Back'), 'returned', 'yellow'), (_('Rejected'), 'rejected', 'red'),
            (_('Withdrawn'), 'withdrawn', 'secondary'),
        ):
            # The filter changes the numbers, but not which tabs there are.
            if name in ('new', 'problem', state) or any(counts.get(value) for value in STATES[name]):
                count = row_filter.count(name)
                labels.append((label, name, count, color if count else 'secondary'))
        new, change = counts.get(RowStateChoices.NEW, 0), counts.get(RowStateChoices.CHANGE, 0)
        can_add_prefix = prefixes.can_add(request.user)
        networks = prefixes.still_missing(import_) if can_add_prefix else []
        return {
            'import': import_, 'subtitle': subtitle(import_), 'steps': steps(import_, 3), 'type': import_type,
            'groups': groups, 'single_count': len(single), 'has_problems': bool(found),
            'group_count': len(single) + len(suggested) + len(in_library) + len(missing),
            'suggested': [bulk.describe_suggestion(group, import_type) for group in suggested],
            'suggested_title': bulk.suggestions_title(len(suggested)),
            'library_title': bulk.library_title(len(in_library)),
            'in_library': [bulk.describe_in_library(group) for group in in_library],
            'missing': [bulk.describe_missing(name, items, import_type) for name, items in missing.items()],
            'fixes': bulk.bundles(import_.fixes),
            'notes': describe_notes(import_, import_type),
            'is_waiting': not import_.error and (not import_.is_checked or import_.is_checking_again),
            'checked': datetime.fromtimestamp(result['time'], UTC) if 'time' in result else None,
            'networks': networks, 'has_masks': any(item.get('masks') for item in networks),
            'can_edit_prefix': can_add_prefix and not import_.has_written,
            'address_count': sum(item['count'] for item in networks),
            'no_prefix': ', '.join(result.get('no_prefix', {})),
            'mask_count': result.get('notes', {}).get(SINGLE_HOST, 0), 'mask_lengths': range(8, 33),
            'tabs': labels, 'state': state, 'shown_problem': problem, 'page': page,
            'search': row_filter.search, 'filters': row_filter.selects(), 'is_filtered': row_filter.is_active,
            'filter_text': row_filter.describe(),
            'skip_count': len(row_filter.to_skip(state, skipped)) if problem or row_filter.is_active else 0,
            # Rows that a change took out of the filter stay in the list, so there can be more to select than it finds.
            'can_select': any(row.state not in RowStateChoices.DONE for row in rows),
            'edit_count': len(row_filter.to_edit(state)),
            'page_numbers': list(page.paginator.get_elided_page_range(page.number, on_each_side=2, on_ends=1)),
            'columns': [(name, import_type.fields[name].label) for name in names],
            'rows': shown_rows,
            'has_cleaned': any(cell['is_cleaned'] for item in shown_rows for cell in item['cells']),
            'new': new, 'change': change, 'ready': new + change,
            'left': counts.get(RowStateChoices.PROBLEM, 0) + counts.get(RowStateChoices.UNCHECKED, 0),
            'summary': describe_plan(import_type, new, change),
            'needs_approval': approvals.is_active(), 'decisions': approvals.decisions(import_, request.user),
            'rejected': counts.get(RowStateChoices.REJECTED, 0), 'withdrawn': counts.get(RowStateChoices.WITHDRAWN, 0),
            'not_approved': any(counts.get(value) for value in (*RowStateChoices.UNDECIDED, *RowStateChoices.DECLINED)),
        }


def open_problems(import_):
    """The groups of the last check without those that have been corrected since."""
    solved = {fix['key'] for fix in import_.fixes if fix['key']} if not import_.is_checked else set()
    return [group for group in import_.check_result.get('groups', []) if group['key'] not in solved]


def read_filter(request, import_, import_type, found, lists):
    """(title of the shown problem, its field, RowFilter) from the address of the page. lists: see bulk.split()."""
    suggested, in_library, missing, _single = lists
    problem, keys, field = find_problem(
        request.GET.get('problem', ''), found, suggested, in_library, missing, import_type, request.user)
    return problem, field, RowFilter(import_, import_type, request.GET, keys)


def with_changes(names, page, field):
    """
    The columns that fit. A changed value is always visible, so its column
    replaces one without changes, but never `field`, which the shown problem is about.
    """
    changed = {name for row in page for name, shown in row.preview.items() if 'old' in shown}
    shown, others = names[:MAX_SHOWN], names[MAX_SHOWN:]
    for name in [name for name in others if name in changed]:
        free = next((old for old in shown[:2:-1] if old not in changed and old != field), None)
        if free is None:
            break
        shown.remove(free)
        shown.append(name)
    return shown


def find_problem(name, found, suggested, in_library, missing, import_type, user):
    """
    (title, keys, field) of the problem in the address. It is one group, the
    list of suggestions, the list of device types in the library, or a list
    of missing objects such as missing-rack.
    Without a problem, or when it has been solved, all three are None.
    """
    if name == 'suggested' and suggested:
        return bulk.suggestions_title(len(suggested)), {group['key'] for group in suggested}, None
    if name == 'library' and in_library:
        return bulk.library_title(len(in_library)), {group['key'] for group in in_library}, 'device_type'
    field = name.removeprefix('missing-')
    if field != name and field in missing:
        title = bulk.describe_missing(field, missing[field], import_type)['title']
        return title, {group['key'] for group in missing[field]}, field
    for group in found:
        if group['key'] == name:
            return describe(group, import_type, user)['title'], {name}, group['field']
    return None, None, None


def shown_row(row, names, skipped, rules):
    """A row for the page: its state, its buttons and one cell for every column. skipped: rows left out by a fix.

    rules: the clean-up of step 2. What only it changes gets an asterisk instead of the old value.
    """
    bad = {item['field'] for item in row.problems}
    remarks = {
        FROM_PREFIX: _('Mask from prefix'), SINGLE_HOST: _('No matching prefix'),
        REPLACED: _('Mask in the file replaced'), 'mask_set': _('Mask set manually'), 'exists': _('Exists in NetBox'),
        ONLY_NEW: _('Applies to new objects only'), NO_ADDRESS: _('Added to Comments'),
        ON_PRIMARY: _('Saved on the primary IP address'),
        approvals.LATER: _('Assigned after approval'),
    }
    cells = []
    for name in names:
        shown = row.preview.get(name, {})
        cells.append({
            'is_cleaned': cleanup.is_same(rules.get(name), shown.get('old'), shown.get('text', '')),
            'text': shown.get('text', ''), 'old': shown.get('old'), 'changed': 'old' in shown,
            'interface': shown.get('interface'),
            'remark': remarks.get(shown.get('note')), 'attention': shown.get('note') == SINGLE_HOST,
            # After Edit Rows, the problem may be solved. The next check knows.
            'bad': name in bad and row.state != RowStateChoices.UNCHECKED,
        })
    can_edit = row.state not in RowStateChoices.DONE
    is_left_out = row.skip or row.number in skipped
    is_skipped = is_left_out or row.state == RowStateChoices.SKIPPED
    return {
        'row': row, 'cells': cells, 'can_edit': can_edit, 'can_include': can_edit and is_left_out,
        # A row can also be skipped because its object exists. That is an option of step 2, not of the row.
        'can_skip': can_edit and not is_skipped, 'is_skipped': is_skipped,
    }


def describe_plan(import_type, new, change):
    parts = []
    if new:
        parts.append(_('add {count} {name}').format(
            count=new, name=import_type.singular if new == 1 else import_type.plural))
    if change:
        parts.append(_('change {count} {name}').format(
            count=change, name=import_type.singular if change == 1 else import_type.plural))
    return _(' and ').join(parts)


def describe_notes(import_, import_type):
    """What the user should know, but does not have to fix: [(title, text)]."""
    sheet = import_.options.get('sheet_notes', {})
    result = import_.check_result
    counts = result.get('notes', {})
    found = []
    if count := counts.get(FROM_PREFIX):
        found.append((
            ngettext('{count} address uses the mask of the prefix that contains it',
                     '{count} addresses use the mask of the prefix that contains them', count).format(count=count),
            ', '.join(result.get('mask_prefixes', {}))))
    if count := counts.get(NO_ADDRESS):
        found.append((
            ngettext('{count} DNS name is added to Comments', '{count} DNS names are added to Comments',
                     count).format(count=count),
            _('NetBox saves a DNS name on an IP address, and there is no IP address for it.')))
    if count := counts.get('lifecycle'):
        found.append((
            ngettext('The hardware lifecycle of {count} device type is in the file',
                     'The hardware lifecycle of {count} device types is in the file', count).format(count=count),
            _('It is saved on the device type and applies to all devices of that type, including devices that are not '
              'in the file.')))
    if count := counts.get('nameless'):
        found.append((
            ngettext('{count} row has no name', '{count} rows have no name', count).format(count=count),
            _('The name is optional. Later imports match these rows by serial number, asset tag, MAC address or '
              'IP address.')))
    if count := counts.get('damaged'):
        found.append((
            ngettext('{count} row has a number that was shortened by Excel',
                     '{count} rows have a number that was shortened by Excel', count).format(count=count),
            _('For example, 1.23E+11. The missing digits are not in the file. Compare these rows with the '
              'original data.')))
    if names := sheet.get('secrets'):
        found.append((
            ngettext('The column {names} is not imported or saved', 'The columns {names} are not imported or saved',
                     len(names)).format(names=', '.join(f'"{name}"' for name in names)),
            _('The column name indicates passwords or keys.')))
    if numbers := sheet.get('left_out'):
        found.append((
            ngettext('{count} row was left out', '{count} rows were left out', len(numbers)).format(count=len(numbers)),
            _('Rows with totals, headings or repeated column names: {numbers}.').format(
                numbers=', '.join(map(str, numbers[:20])))))
    if count := sheet.get('hidden'):
        found.append((
            ngettext('{count} hidden row is included', '{count} hidden rows are included', count).format(count=count),
            _('These rows are hidden in the Excel file, for example by a filter.')))
    if count := sheet.get('merged'):
        found.append((
            ngettext('{count} cell was filled from a merged cell', '{count} cells were filled from merged cells',
                     count).format(count=count), ''))
    return found


class ProblemRowsView(StepMixin, View):
    def get(self, request, pk):
        import_ = self.get_import(request, pk)
        if not import_.object_type_id:
            raise Http404
        rows = import_.rows.filter(state=RowStateChoices.PROBLEM)
        return exports.problem_rows(import_, get_type(import_.model._meta.label_lower), rows, request.user)
