"""Step 3: Edit Rows sets values for several rows together."""
import uuid

from django.contrib import messages
from django.shortcuts import redirect, render
from django.utils.translation import gettext as _
from django.utils.translation import ngettext
from django.views.generic import View

from .. import additions, bulk, fixes, inputs
from ..choices import RowStateChoices
from ..import_types import SCOPES, get_type
from ..settings import get_number
from .fixes import FixView, RowValues, can_enter_new, listed, show_values
from .rows import open_problems, read_filter
from .shared import StepMixin, check, steps, subtitle, whole_number

#: Fields that identify one object, and values that no two rows share. They are set in Edit Row.
OWN_FIELDS = ('name', 'slug', 'serial', 'asset_tag', 'position')
OWN_KINDS = ('id', 'parts', 'mac', 'address', 'dns')
#: Selected in place of a value to leave the field blank.
BLANK = 'blank:'


def shared_fields(import_type):
    """[Field] that can have the same value in several rows."""
    return [info for name, info in import_type.fields.items()
            if name not in OWN_FIELDS and info.kind not in OWN_KINDS]


class EditRowsView(StepMixin, View):
    """
    The form for the selected rows, and its answer. The form is asked for with
    POST too, because the row numbers can be too long for an address.
    """

    def get(self, request, pk):
        return redirect('plugins:netbox_import:import_check', pk=pk)

    def post(self, request, pk):
        import_ = self.get_import(request, pk)
        if 'columns' not in import_.options:
            return redirect('plugins:netbox_import:import_columns', pk=pk)
        rows = self.selected_rows(request, import_)
        if not rows:
            messages.error(request, _('Select at least one row that is not imported yet.'))
            return redirect('plugins:netbox_import:import_check', pk=pk)
        import_type = get_type(import_.model._meta.label_lower, request.user)
        if request.POST.get('action') != 'save':
            return self.show_form(request, import_, import_type, rows)
        return self.save(request, import_, import_type, [row.number for row in rows])

    @staticmethod
    def selected_rows(request, import_):
        if request.POST.get('all'):
            # All rows that the filter in the address finds, also those on other pages of the list.
            import_type = get_type(import_.model._meta.label_lower)
            found = open_problems(import_)
            _problem, _field, row_filter = read_filter(
                request, import_, import_type, found, bulk.split(found, import_type, request.user))
            numbers = row_filter.to_edit(request.GET.get('state', ''))
        else:
            # Check boxes send one number each. The form sends all of them in one field.
            texts = ','.join(request.POST.getlist('row')).split(',')
            numbers = [number for text in texts if (number := whole_number(text, 1, 10 ** 9))]
        return list(import_.rows.filter(number__in=numbers).exclude(state__in=RowStateChoices.DONE))

    # The form

    def show_form(self, request, import_, import_type, rows):
        values = RowValues(import_, request.user)
        current = [values.of(row) for row in rows]
        bad = {item['field'] for row in rows for item in row.problems}
        found = {info.name: list(dict.fromkeys(row[info.name] for row in current))
                 for info in import_type.fields.values()}
        entered = self.entered(request, import_, import_type)
        shown, more = [], []
        for info in shared_fields(import_type):
            item = self.field(request, import_, import_type, info, found, entered)
            item['field'] = info.name
            if info.kind == 'object' and info.name != 'device_type':
                others = [name for name in SCOPES.get(info.name, ()) if name in import_type.fields]
                # An htmx trigger: a change of one of these fields, anywhere in the form.
                item['reload_on'] = others and 'change[{}] from:closest form'.format(
                    '||'.join(f"target.name=='field-{name}'" for name in others))
            in_use = any(found[info.name]) or info.name in bad or info.name in import_.options['columns'] \
                or info.required
            (shown if in_use else more).append(item)
        return render(request, 'netbox_import/inc/rows.html' if request.htmx else 'netbox_import/rows.html', {
            'is_modal': bool(request.htmx), 'import': import_, 'count': len(rows),
            'numbers': ','.join(str(row.number) for row in rows), 'inputs': shown, 'more': more,
            'subtitle': subtitle(import_), 'steps': steps(import_, 3),
        })

    def field(self, request, import_, import_type, info, found, entered):
        """One input. `found`: {field: different values of the rows}, `entered`: {field: text selected in the form}."""
        # Racks and locations belong to a site: the one that is selected in the form, or that all rows have.
        scope, mixed = {}, []
        for name in SCOPES.get(info.name, ()) if info.name != 'device_type' else ():
            if name in entered:
                scope[name] = entered[name]
            elif len(found.get(name, [''])) == 1:
                scope[name] = found.get(name, [''])[0]
            else:
                mixed.append(import_type.fields[name].label)
        help_text = ''
        if mixed and info.kind == 'object':
            help_text = _('The selected rows have different values for {fields}. The value must exist for each of '
                          'them.').format(fields=', '.join(mixed))
        extra = [('', self.unchanged(info, found[info.name]))]
        can_blank = not info.required and any(found[info.name])
        if can_blank:
            extra.append((BLANK, _('Leave blank')))
        if not mixed:
            extra += additions.planned_options(import_, info, {'scope': list(scope.values())})
        # A name is enough to find an object, except for device types: two manufacturers can have the same model.
        item = inputs.build(info, f'field-{info.name}', '', request.user, scope=scope, help_text=help_text,
                            by_pk=info.name == 'device_type', extra=extra,
                            can_add=can_enter_new(request.user, info),
                            new_name=request.POST.get(f'field-{info.name}-new', ''))
        value = request.POST.get(item['name'], '')
        if item['options'] is None:
            item.update(value=value, placeholder=extra[0][1], can_blank=can_blank,
                        is_blank=f'blank-{info.name}' in request.POST)
        elif value in {key for key, _label in item['options']}:
            item['value'] = value
        return item

    @staticmethod
    def unchanged(info, values):
        """What a field says as long as nothing is selected: the value that the rows have now."""
        if len(values) > 1:
            return _('No change ({count} different values)').format(count=len(values))
        text = str(dict(info.choices).get(values[0], values[0]))
        if info.kind == 'boolean' and text:
            text = _('Yes') if text == 'true' else _('No')
        return _('No change ({value})').format(value=text[:60] if text else _('blank'))

    # The answer

    @staticmethod
    def read(request, import_, info, text):
        """({field: text}, label) of what was entered in a field, or (None, '') when it does not exist."""
        if text == inputs.NEW:
            # Reported as missing by the next check, with the form to add it.
            text = request.POST.get(f'field-{info.name}-new', '').strip()
            return ({info.name: text}, text) if text and can_enter_new(request.user, info) else (None, '')
        if info.model is None or info.kind == 'objects':
            label = dict(info.choices).get(text, text)
            if info.kind == 'boolean':
                label = _('Yes') if text == 'true' else _('No')
            return {info.name: text}, label
        for fix in import_.fixes:
            if fix['kind'] == 'add' and text == f'new:{fix["id"]}' and fix['type'] == info.model._meta.label_lower:
                return additions.target(fix, info), additions.name_of(fix)
        return FixView._selected(request, import_, {'scope': []}, info, text, by_pk=info.name == 'device_type')

    def entered(self, request, import_, import_type):
        """{field: text} of what is selected in the form so far."""
        found = {}
        for info in shared_fields(import_type):
            text = request.POST.get(f'field-{info.name}', '').strip()
            if text:
                to, _label = ({}, '') if text == BLANK else self.read(request, import_, info, text)
                found[info.name] = (to or {}).get(info.name, '')
        return found

    def save(self, request, import_, import_type, numbers):
        made, names = [], set()
        for info in shared_fields(import_type):
            text = request.POST.get(f'field-{info.name}', '').strip().replace('\r\n', '\n')
            if text == BLANK or f'blank-{info.name}' in request.POST:
                if info.required:
                    continue
                made.append(fixes.make('clear', field=info.name, text=_('{field} is left blank').format(
                    field=info.label)))
                names.add(info.name)
            elif text:
                to, label = self.read(request, import_, info, text)
                if to is None:
                    messages.error(request, _('Enter a name for {field}. The rows were not changed.').format(
                        field=info.label) if text == inputs.NEW else
                        _('"{value}" does not exist in NetBox. The rows were not changed.').format(value=text))
                    return redirect('plugins:netbox_import:import_check', pk=import_.pk)
                made.append(fixes.make('edit', to=to, text=_('{field} is set to {value}').format(
                    field=info.label, value=label[:100])))
                names |= set(to)
        if any(fix['kind'] == 'edit' and 'device_type' in fix['to'] for fix in made):
            # The device type brings its own manufacturer along.
            made = [fix for fix in made if fix.get('field') != 'manufacturer' and set(fix.get('to', ())) != {
                'manufacturer'}]
        if not made:
            return redirect('plugins:netbox_import:import_check', pk=import_.pk)
        where = ngettext('row {numbers}', 'rows {numbers}', len(numbers)).format(numbers=listed(numbers))
        name = uuid.uuid4().hex[:12]
        for fix in made:
            fix['rows'] = numbers
            if len(made) == 1:
                fix['text'] = _('{change} in {rows}').format(change=fix['text'], rows=where)
            else:
                fix.update(bundle=name, bundle_text=_('{count} values are changed in {rows}').format(
                    count=len(made), rows=where))
        import_.fixes = [*import_.fixes, *made]
        import_.save_change('fixes')
        if import_.rows.count() > get_number('background_rows'):
            show_values(import_, request.user, numbers, names)
            return redirect('plugins:netbox_import:import_check', pk=import_.pk)
        return check(import_, request)
