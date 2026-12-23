"""Step 3: the answers to problems."""
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.text import capfirst
from django.utils.translation import gettext as _
from django.utils.translation import ngettext
from django.views.generic import View

from .. import additions, fixes, inputs
from ..choices import RowStateChoices
from ..groups import describe
from ..import_types import SCOPES, get_type
from ..masks import SINGLE_HOST, Masks
from ..rowdata import RowBuilder
from ..settings import get_number
from .shared import StepMixin, check, steps, subtitle, whole_number


def find_group(import_, key):
    for group in import_.check_result.get('groups', []):
        if group['key'] == key:
            return group
    raise Http404


def rows_of(import_, key):
    return list(import_.rows.filter(problems__contains=[{'key': key}]).values_list('number', flat=True))


class PanelView(StepMixin, View):
    """The form below a problem: add the missing object, or select another value."""

    def get(self, request, pk):
        import_ = self.get_import(request, pk)
        group = find_group(import_, request.GET.get('key', ''))
        action = 'add' if request.GET.get('action') == 'add' else 'select'
        return self.render(request, import_, group, action)

    def render(self, request, import_, group, action, data=None, errors=(), definition=''):
        import_type = get_type(import_.model._meta.label_lower)
        info = import_type.fields.get(group['field'])
        if info is None or (action == 'add' and info.model is None):
            raise Http404
        shown = describe(group, import_type, request.user)
        record = group['details'].get('record') or {}
        value = group['details'].get('current') or group['value']
        context = {'import': import_, 'group': shown, 'action': action, 'errors': errors, 'definition': definition}
        if action == 'select':
            label = ngettext('Apply this value to {count} row', 'Apply this value to all {count} rows', group['rows'])
            # A device type of any manufacturer will do: it brings its manufacturer along.
            scope = record if 'manufacturer' not in record else None
            context['input'] = inputs.build(info, 'value', '', request.user, scope=scope, by_pk=True,
                                            label=label.format(count=group['rows']), extra=[('', '---------')])
        else:
            context['inputs'] = self.add_inputs(request, info, group, record, value, data)
            context['is_device_type'] = info.model._meta.label_lower == 'dcim.devicetype'
        template = 'netbox_import/inc/panel.html' if request.htmx else 'netbox_import/panel.html'
        return render(request, template, {**context, 'steps': steps(import_, 3), 'subtitle': subtitle(import_)})

    @staticmethod
    def add_inputs(request, info, group, record, value, data):
        found = []
        in_rack = group['details'].get('in_rack')
        for field in additions.form_fields(info.model):
            initial, help_text, extra = '', '', []
            if field.name in ('name', 'model'):
                initial = value
            elif field.name in record:
                initial = record[field.name]
                if field.name == 'manufacturer' and initial:
                    known = {key for key, _label in inputs.options_for(field, request.user) or ()}
                    if initial not in known:
                        extra = [(initial, _('{name} (new)').format(name=initial))]
                        help_text = _('This manufacturer does not exist in NetBox and will be added.')
            elif field.kind == 'choice' and field.name == 'status':
                initial = 'active'
            elif field.name == 'u_height' and info.model._meta.label_lower == 'dcim.devicetype' and not in_rack:
                initial, help_text = '0', _('Set to 0 because none of these rows has a rack position.')
            elif field.name != 'u_height':
                default = info.model._meta.get_field(field.name).get_default() if hasattr(
                    info.model, field.name) and field.kind in ('choice', 'integer', 'decimal') else ''
                initial = '' if default is None else str(default)
            if data is not None:
                initial = data.get(field.name, '')
            found.append(inputs.build(field, f'data-{field.name}', initial, request.user, required=field.required,
                                      help_text=help_text, extra=extra))
        return found


class FixView(StepMixin, View):
    """Answers a group of problems, or takes an answer back."""

    def post(self, request, pk):
        import_ = self.get_import(request, pk)
        # Some actions name what was selected: suggestion:0, order:dmy, long:cut.
        action, _colon, self.argument = request.POST.get('action', '').partition(':')
        handler = getattr(self, f'fix_{action}', None) if action.isidentifier() else None
        if handler is None:
            raise Http404
        response = handler(request, import_)
        if response is not None:
            return response
        import_.is_checked = False
        import_.save(update_fields=['fixes', 'is_checked'])
        if import_.rows.count() > get_number('background_rows'):
            # Checking takes a while. Let people make all their fixes first.
            return redirect('plugins:netbox_import:import_check', pk=pk)
        return check(import_, request)

    # Each returns None when a fix was made, or the response to show instead.

    def _group(self, request, import_):
        group = find_group(import_, request.POST.get('key', ''))
        import_type = get_type(import_.model._meta.label_lower)
        return group, import_type.fields.get(group['field'])

    def _fix(self, import_, group, kind, text, **details):
        import_.fixes = [fix for fix in import_.fixes if fix['key'] != group['key']] + [
            fixes.make(kind, key=group['key'], text=text, rows=group['rows'], **details)]

    def _use(self, import_, group, info, to, label):
        value = group['details'].get('current') or group['value']
        text = _('{field} "{value}" is set to {new}').format(field=info.label, value=value, new=label)
        self._fix(import_, group, 'value', text, field=group['field'], value=group['value'], scope=group['scope'],
                  to=to)

    def fix_suggestion(self, request, import_):
        group, info = self._group(request, import_)
        index = whole_number(self.argument, 0, len(group['suggestions']) - 1)
        if index is None or info is None:
            raise Http404
        suggestion = group['suggestions'][index]
        self._use(import_, group, info, suggestion['to'], suggestion['label'])

    def fix_select(self, request, import_):
        group, info = self._group(request, import_)
        value = request.POST.get('value', '').strip()
        if info is None or not value:
            messages.error(request, _('Select a value first.'))
            return redirect('plugins:netbox_import:import_check', pk=import_.pk)
        if info.model is None:
            self._use(import_, group, info, {info.name: value}, dict(info.choices).get(value, value))
            return
        queryset = info.model.objects.all()
        if hasattr(queryset, 'restrict'):
            queryset = queryset.restrict(request.user, 'view')
        obj = queryset.filter(pk=value).first() if value.isdecimal() and len(value) < 19 else None
        obj = obj or queryset.filter(**{info.lookup: value}).first()
        if obj is None:
            messages.error(request, _('"{value}" does not exist in NetBox.').format(value=value))
            return redirect('plugins:netbox_import:import_check', pk=import_.pk)
        to = {info.name: str(getattr(obj, info.lookup))}
        if info.name == 'device_type':
            to['manufacturer'] = obj.manufacturer.name
        self._use(import_, group, info, to, str(obj))

    def fix_add(self, request, import_):
        group, info = self._group(request, import_)
        if info is None or info.model is None or not additions.can_add(request.user, info.model):
            raise Http404
        data = {name[5:]: text.strip() for name, text in request.POST.items() if name.startswith('data-')}
        definition = request.POST.get('definition', '')
        if file := request.FILES.get('definition_file'):
            definition = file.read(1024 * 1024).decode(errors='replace')
        try:
            made = self._additions(import_, group, info, data, definition.strip())
            for index, fix in enumerate(made):
                additions.try_out([*import_.fixes, *made[:index]], fix, request)
        except ValidationError as exc:
            return PanelView().render(request, import_, group, 'add', data, exc.messages, definition)
        keep = [fix for fix in import_.fixes if fix['key'] != group['key']]
        import_.fixes = keep + made

    def _additions(self, import_, group, info, data, definition):
        """The new object, and before it a manufacturer that does not exist either."""
        made = []
        known_as = {name: text for name, text in data.items() if text}
        if definition:
            read = additions.read_definition(definition)
            known_as.update({name: str(read[name]) for name in ('manufacturer', 'model')})
        name = known_as.get(info.lookup) or known_as.get('name') or known_as.get('model') or ''
        to = {info.name: name}
        if info.name == 'device_type':
            from dcim.models import Manufacturer

            maker = known_as.get('manufacturer', '')
            to['manufacturer'] = maker
            planned = {fix['to'].get('manufacturer') for fix in import_.fixes if fix['kind'] == 'add'}
            if maker and maker not in planned and not Manufacturer.objects.filter(name=maker).exists():
                original = (group['details'].get('record') or {}).get('manufacturer') or maker
                made.append(fixes.make(
                    'add', text=_('Manufacturer {name} will be added').format(name=maker),
                    rows=group['rows'], field='manufacturer', value=original, scope=[], to={'manufacturer': maker},
                    type='dcim.manufacturer', data={'name': maker}))
        text = _('{type} {name} will be added').format(
            type=capfirst(str(info.model._meta.verbose_name)), name=name)
        made.append(fixes.make(
            'add', key=group['key'], text=text, rows=group['rows'], field=info.name, value=group['value'],
            scope=group['scope'], to=to, type=info.model._meta.label_lower, data=known_as, yaml=definition))
        return made

    def fix_default(self, request, import_):
        group, info = self._group(request, import_)
        value = request.POST.get(f'value-{group["key"]}', '').strip()
        if info is None or not value:
            messages.error(request, _('Select a value first.'))
            return redirect('plugins:netbox_import:import_check', pk=import_.pk)
        text = _('{field} is set to {value} where it was missing').format(
            field=info.label, value=dict(info.choices).get(value, value))
        self._fix(import_, group, 'default', text, to={info.name: value})

    def fix_skip(self, request, import_):
        group, _info = self._group(request, import_)
        numbers = rows_of(import_, group['key'])
        self._fix(import_, group, 'skip', _skipped_text(numbers), numbers=numbers)
        import_.fixes[-1]['rows'] = numbers

    def fix_first(self, request, import_):
        """Of rows about the same thing, use only the first."""
        group, _info = self._group(request, import_)
        first, *others = rows_of(import_, group['key'])
        self._fix(import_, group, 'skip', _('Row {number} is imported. {others}').format(
            number=first, others=_skipped_text(others)))
        import_.fixes[-1]['rows'] = others

    def fix_clear(self, request, import_):
        """Leave the field blank: in all rows, or in all but the first when they share a value."""
        group, info = self._group(request, import_)
        numbers = rows_of(import_, group['key'])
        if group['kind'] == 'duplicate':
            numbers = numbers[1:]
        text = ngettext('Row {numbers} is imported without {field}', 'Rows {numbers} are imported without {field}',
                        len(numbers)).format(numbers=_listed(numbers), field=str(info.label))
        self._fix(import_, group, 'clear', text, field=group['field'])
        import_.fixes[-1]['rows'] = numbers

    def fix_allow(self, request, import_):
        group, info = self._group(request, import_)
        self._fix(import_, group, 'allow', _('Duplicate {field} {value} is allowed').format(
            field=info.label, value=group['value']))

    def fix_order(self, request, import_):
        group, _info = self._group(request, import_)
        order = 'mdy' if self.argument == 'mdy' else 'dmy'
        self._fix(import_, group, 'order', _('Dates are read as day/month/year') if order == 'dmy' else
                  _('Dates are read as month/day/year'), order=order)

    def fix_long(self, request, import_):
        group, _info = self._group(request, import_)
        how = 'comments' if self.argument == 'comments' else 'cut'
        self._fix(import_, group, 'long', _('Long descriptions are moved to Comments') if how == 'comments' else
                  _('Long descriptions are shortened'), field='description', how=how)

    def fix_mask(self, request, import_):
        length = whole_number(request.POST.get('length'), 1, 32)
        if length is None:
            raise Http404
        import_.fixes = [fix for fix in import_.fixes if fix['kind'] != 'mask'] + [fixes.make(
            'mask', text=_('Addresses without a matching prefix use the mask /{length}').format(length=length),
            rows=import_.check_result.get('notes', {}).get(SINGLE_HOST, 0), ipv4=length)]

    def fix_undo(self, request, import_):
        import_.fixes = [fix for fix in import_.fixes if fix['id'] != request.POST.get('id')]

    def fix_check(self, request, import_):
        return check(import_, request)


def _listed(numbers):
    text = ', '.join(map(str, numbers[:10]))
    return text if len(numbers) <= 10 else _('{numbers} and {count} more').format(
        numbers=text, count=len(numbers) - 10)


def _skipped_text(numbers):
    return ngettext('Row {numbers} is skipped', 'Rows {numbers} are skipped', len(numbers)).format(
        numbers=_listed(numbers))


class RowView(StepMixin, View):
    """Edit Row: every value of one row."""

    def get_row(self, request, pk, number):
        import_ = self.get_import(request, pk)
        row = get_object_or_404(import_.rows.exclude(state__in=RowStateChoices.DONE), number=number)
        return import_, row

    def current(self, request, import_, row):
        """{field: text} as the row has it now, with all fixes."""
        import_type = get_type(import_.model._meta.label_lower)
        found = fixes.Fixes(import_.fixes)
        data = RowBuilder(import_, import_type, found, Masks(request.user, fixed=found.masks)).build(row)
        current = {}
        for name in import_type.fields:
            if name == 'comments':
                current[name] = '\n\n'.join(data.comments)
            elif name in data.notes:
                current[name] = data.original.get(name, '')  # without the mask that was added
            else:
                current[name] = data.record.get(name) or data.original.get(name, '')
        return import_type, current

    def get(self, request, pk, number):
        import_, row = self.get_row(request, pk, number)
        import_type, current = self.current(request, import_, row)
        bad = {item['field']: item['key'] for item in row.problems}
        groups = {group['key']: group for group in import_.check_result.get('groups', [])}
        shown, more = [], []
        for name, info in import_type.fields.items():
            value, help_text = current[name], ''
            if not info.is_value and (info.kind == 'parts' or not value):
                continue
            group = groups.get(bad.get(name))
            if group and group['details'].get('free'):
                value = group['details']['free']
                help_text = _('Unit {unit} is occupied. The nearest available unit is {free}.').format(
                    unit=group['value'], free=value)
            elif group:
                help_text = str(describe(group, import_type, request.user)['title'])
            scope = {other: current.get(other) for other in SCOPES.get(name, ())}
            item = inputs.build(info, f'field-{name}', value, request.user, scope=scope, help_text=help_text,
                                extra=[('', '---------')])
            item['is_bad'] = name in bad
            in_use = value or name in bad or name in import_.options['columns'] or info.required
            (shown if in_use else more).append(item)
        template = 'netbox_import/inc/row.html' if request.htmx else 'netbox_import/row.html'
        return render(request, template, {
            'is_modal': bool(request.htmx), 'import': import_, 'row': row, 'inputs': shown, 'more': more,
            'subtitle': subtitle(import_),
            'steps': steps(import_, 3), 'is_skipped': row.state == RowStateChoices.SKIPPED,
        })

    def post(self, request, pk, number):
        import_, row = self.get_row(request, pk, number)
        if request.POST.get('action') in ('skip', 'use'):
            row.skip = request.POST['action'] == 'skip'
            if not row.skip:
                # The row may also have been left out together with others.
                for fix in import_.fixes:
                    if fix['kind'] == 'skip':
                        fix['rows'] = [other for other in fix['rows'] if other != row.number]
                import_.fixes = [fix for fix in import_.fixes if fix['kind'] != 'skip' or fix['rows']]
        else:
            _type, current = self.current(request, import_, row)
            for name, before in current.items():
                text = request.POST.get(f'field-{name}')
                if text is not None and text.strip().replace('\r\n', '\n') != before.strip():
                    row.edits[name] = text.strip()
        row.save(update_fields=['edits', 'skip'])
        import_.is_checked = False
        import_.save(update_fields=['is_checked', 'fixes'])
        if import_.rows.count() > get_number('background_rows'):
            return redirect('plugins:netbox_import:import_check', pk=pk)
        return check(import_, request)
