"""Step 2: match the columns to NetBox fields."""
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.generic import View

from dcim.choices import InterfaceTypeChoices
from ipam.models import VRF

from .. import cleanup, columns, fixes, inputs, lifecycle
from ..import_types import get_type
from ..models import SavedMatch
from ..values import is_full_dns_name
from .fixes import can_enter_new
from .shared import StepMixin, check, steps, subtitle


class ColumnsView(StepMixin, View):
    template_name = 'netbox_import/columns.html'

    def ready(self, import_):
        """Where to go when this step cannot be done now."""
        if not import_.object_type_id or not import_.headers:
            return redirect('plugins:netbox_import:import_file', pk=import_.pk)
        if import_.has_written:
            return redirect('plugins:netbox_import:import_check', pk=import_.pk)
        return None

    def get(self, request, pk):
        import_ = self.get_import(request, pk)
        if response := self.ready(import_):
            return response
        import_type = get_type(import_.model._meta.label_lower, request.user)
        samples = list(import_.rows.values_list('values', flat=True))
        options = import_.options
        saved = None
        if 'columns' in options:
            matches = matches_of(import_, options['columns'])
        else:
            saved = SavedMatch.objects.restrict(request.user, 'view').filter(
                object_type=import_.object_type, signature=columns.signature(import_.headers),
            ).order_by('-last_used').first()
            matches = columns.suggest(import_type, import_.headers, samples, request.user, saved)
            options = {**default_options(import_type), **(saved.options if saved else {}), **options}
        return self.render(request, import_, import_type, matches, options, samples, saved)

    def render(self, request, import_, import_type, matches, options, samples, saved=None, error='',
               lines=None):
        rows, rules = [], options.get('cleanup', {})
        for index, (header, match) in enumerate(zip(import_.headers, matches)):
            found = list(dict.fromkeys(cells[index] for cells in samples if cells[index]))
            rows.append({'index': index, 'header': header, 'samples': [text[:200] for text in found[:2]],
                         'rule': rules.get(match['field'], {}), 'has_domains': any(map(is_full_dns_name, found)),
                         **match})
        listed = {info.name for info in import_type.fields.values()}
        constants = [
            constant_input(import_type, name, text, request.user, check_values=lines is not None)
            for name, text in (options.get('constants', {}).items() if lines is None else lines) if name in listed
        ]
        return render(request, self.template_name, {
            'import': import_, 'subtitle': subtitle(import_), 'steps': steps(import_, 2), 'type': import_type,
            'rows': rows, 'doubts': sum(bool(row.get('note')) for row in rows),
            'options': options, 'saved': saved, 'error': error, 'constants': constants,
            'field_groups': grouped(sorted(import_type.fields.values(), key=lambda info: not info.required)),
            'value_groups': value_groups(import_type),
            'name_fields': [info for info in import_type.fields.values() if info.is_value and not info.group],
            'lifecycle_fields': ' '.join(lifecycle.names_in(import_type.fields)),
            'match_rules': import_type.match_rules,
            'case_fields': ' '.join(name for name in import_type.fields if cleanup.has_case_option(import_type, name)),
            'domain_fields': ' '.join(
                name for name in import_type.fields if cleanup.has_domain_option(import_type, name)),
            'has_comments': 'comments' in import_type.fields,
            'has_name': 'name' in import_type.fields and not import_type.fields['name'].required,
            'has_address': import_type.has_management or import_type.label == 'ipam.ipaddress',
            'cell_note_count': len(options.get('sheet_notes', {}).get('comments', {})),
            'interface_types': list(InterfaceTypeChoices), 'vrfs': VRF.objects.restrict(request.user, 'view')[:500],
        })

    def post(self, request, pk):
        import_ = self.get_import(request, pk)
        if response := self.ready(import_):
            return response
        import_type = get_type(import_.model._meta.label_lower, request.user)
        matched = [request.POST.get(f'column-{index}', '') for index in range(len(import_.headers))]
        matched = [name if name in import_type.fields else '' for name in matched]
        options = read_options(request.POST, import_type, import_, matched)
        twice = [name for name in set(matched) if name and name != 'comments' and matched.count(name) > 1]
        error = ''
        if twice:
            error = _('Two columns are matched to {field}. Select another field for one of them.').format(
                field=import_type.fields[twice[0]].label)
        elif not any(matched):
            error = _('Match at least one column to a NetBox field.')
        elif again := repeated(request.POST.getlist('constant')):
            error = _('{field} is added twice under "Add Values to Every Row". Remove one of the lines.').format(
                field=import_type.fields[again[0]].label if again[0] in import_type.fields else again[0])
        elif missing := [import_type.fields[name].label for name, text in options['constants'].items() if not text]:
            error = _('Enter a value for {fields}, or remove it from "Add Values to Every Row".').format(
                fields=', '.join(str(label) for label in missing))
        if error:
            matches = matches_of(import_, matched)
            samples = list(import_.rows.values_list('values', flat=True))
            return self.render(request, import_, import_type, matches, options, samples, error=error,
                               lines=constant_lines(request.POST))
        self.remember(request, import_, options)
        import_.options = options
        import_.save_change('options', 'fixes')
        return check(import_, request)

    def remember(self, request, import_, options):
        """Store the matches for the next file, and take over the value fixes of the last one."""
        signature = columns.signature(import_.headers)
        saved = SavedMatch.objects.restrict(request.user, 'view').filter(
            object_type=import_.object_type, signature=signature).order_by('-last_used').first()
        if saved is not None and not import_.fixes:
            import_.fixes = remembered_fixes(import_, saved, options)
        if not options['remember']:
            return
        # People change their own saved matches. Those of others stay as they are.
        if saved is None or saved.user_id != request.user.pk:
            values = saved.values if saved else []
            saved = SavedMatch(object_type=import_.object_type, signature=signature, user=request.user, values=values,
                               name=import_.name.rsplit('.', 1)[0][:100] or import_.name[:100])
        saved.columns = dict(zip(import_.headers, options['columns']))
        saved.options = {key: value for key, value in options.items()
                         if key not in ('columns', 'sheet_notes', 'saved_match', 'comment_columns', 'cell_note_texts')}
        saved.last_used = timezone.now()
        saved.save()
        options['saved_match'] = saved.pk


def grouped(fields):
    """[(heading, fields)] for a list of fields. Those without a heading come first."""
    groups = {'': []}
    for info in fields:
        groups.setdefault(str(info.group), []).append(info)
    return list(groups.items())


def value_groups(import_type):
    """The fields that can have a value under "Add Values to Every Row"."""
    return grouped(info for info in import_type.fields.values() if info.is_value)


def constant_lines(post):
    """[(field, value)] as they were sent, also when a field has two lines."""
    names = post.getlist('constant')
    values = {name: iter(post.getlist(f'constant-{name}')) for name in names}
    new = {name: iter(post.getlist(f'constant-{name}-new')) for name in names}
    lines = []
    for name in names:
        # Every line sends both, so that they stay together.
        text, new_name = next(values[name], ''), next(new[name], '')
        lines.append((name, (new_name if text == inputs.NEW else text).strip()[:1000]))
    return lines


def repeated(names):
    return [name for name in dict.fromkeys(names) if name and names.count(name) > 1]


def matches_of(import_, names):
    """The matches that the user has made, as columns.suggest() returns them."""
    return [{'field': name, 'state': columns.state_of(header, name)} for header, name in zip(import_.headers, names)]


def remembered_fixes(import_, saved, options):
    """Value fixes of earlier files, for values that this file has too."""
    found, rules = [], options.get('cleanup', {})
    matched, cells = options['columns'], list(import_.rows.values_list('values', flat=True))
    for item in saved.values:
        if item['field'] not in matched:
            continue
        index, rule = matched.index(item['field']), rules.get(item['field'], {})
        # A fix is about the value after the clean-up.
        count = sum(cleanup.clean(rule, row[index]) == item['value'] for row in cells if row[index])
        if count:
            text = _('"{value}" is set to {new} (remembered)').format(
                value=item['value'], new=item['to'].get(item['field']))
            found.append(fixes.make('value', text=text, rows=count, **item))
    return found


def default_options(import_type):
    return {
        'constants': {}, 'match_by': import_type.match_rules[0].key if import_type.match_rules else '',
        'existing': 'update', 'comments': 'append', 'cell_notes': False, 'name_from': [], 'mgmt_name': 'vlan',
        'mgmt_interface': 'mgmt0', 'mgmt_type': InterfaceTypeChoices.TYPE_OTHER, 'mgmt_vrf': '', 'mask': 'prefix',
        'remember': True, 'cleanup': {},
    }


def read_options(post, import_type, import_, matched):
    """The answers of step 2. Anything unknown falls back to the default."""
    options = default_options(import_type)

    def one_of(name, allowed):
        if post.get(name) in allowed:
            options[name] = post[name]

    one_of('match_by', [rule.key for rule in import_type.match_rules])
    one_of('existing', ('update', 'skip'))
    one_of('comments', ('append', 'replace'))
    one_of('mask', ('prefix', 'host'))
    one_of('mgmt_name', ('vlan', 'fixed'))
    one_of('mgmt_type', InterfaceTypeChoices.values())
    options['mgmt_vrf'] = post.get('mgmt_vrf', '')[:100]
    options['mgmt_interface'] = post.get('mgmt_interface', '').strip()[:64] or 'mgmt0'
    options['cell_notes'] = bool(post.get('cell_notes'))
    options['remember'] = bool(post.get('remember'))
    options['name_from'] = [name for name in post.getlist('name_from') if name in import_type.fields]
    for name in post.getlist('constant'):
        if name in import_type.fields and import_type.fields[name].is_value:
            options['constants'][name] = inputs.read(post, f'constant-{name}').strip()[:1000]
    options['columns'] = matched
    options['cleanup'] = cleanup.read_options(post, import_type, matched)
    options['comment_columns'] = [
        index for index, header in enumerate(import_.headers) if columns.is_for_comments(header)]
    options['sheet_notes'] = import_.options.get('sheet_notes', {})
    options['cell_note_texts'] = options['sheet_notes'].get('comments', {}) if options['cell_notes'] else {}
    return options


def constant_input(import_type, name, value, user, check_values=False):
    """One field under "Add Values to Every Row". Nothing is selected until the user does so."""
    info = import_type.fields[name]
    return {
        **inputs.build(
            info, f'constant-{name}', value, user, extra=[('', _('Select a value'))],
            help_text=_('Applies only to rows with a rack position.') if name == 'face' else '',
            error=_('Enter a value or remove this line.') if check_values and not value else '',
            can_add=can_enter_new(user, info)),
        'field': name, 'plural': import_type.plural,
    }


class ConstantView(StepMixin, View):
    """One line under "Add Values to Every Row": a new one, or one whose field was just selected."""

    def get(self, request, pk):
        import_ = self.get_import(request, pk)
        import_type = get_type(import_.model._meta.label_lower, request.user) if import_.object_type_id else None
        if import_type is None:
            return HttpResponse('')
        info = import_type.fields.get(request.GET.get('constant', ''))
        return render(request, 'netbox_import/inc/constant.html', {
            'import': import_, 'value_groups': value_groups(import_type),
            'input': constant_input(import_type, info.name, '', request.user) if info and info.is_value else None,
        })
