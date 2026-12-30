"""Step 3: the answers to problems."""
import uuid
from dataclasses import replace

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.html import strip_tags
from django.utils.http import urlencode
from django.utils.text import capfirst, slugify
from django.utils.translation import gettext as _
from django.utils.translation import ngettext
from django.views.generic import View

from ipam.models import VLAN
from netbox.choices import ColorChoices

from .. import additions, bulk, fixes, inputs, prefixes, values
from ..choices import RowStateChoices
from ..groups import describe
from ..import_types import SCOPES, addable_type, get_type, related_labels
from ..library import get_library, maker_name, same_maker
from ..masks import SINGLE_HOST, Masks
from ..rowdata import RowBuilder, file_columns
from ..settings import get_number
from .rows import open_problems, read_filter
from .shared import StepMixin, check, steps, subtitle, whole_number


def find_group(import_, key):
    for group in import_.check_result.get('groups', []):
        if group['key'] == key:
            return group
    raise Http404


def rows_of(import_, key):
    return list(import_.rows.filter(problems__contains=[{'key': key}]).values_list('number', flat=True))


def new_names(import_, info, scope):
    """[(name, label)] of the additions that a single row can use, for Edit Row."""
    group = {'scope': scope}
    return [(additions.name_of(fix), label) for fix, (_id, label) in zip(
        additions.planned(import_, info, group), additions.planned_options(import_, info, group))
        if info.name != 'device_type' or not scope[0] or scope[0] == fix['to'].get('manufacturer')]


def find_existing(request, import_, group, info, to):
    """
    The object that is in the way of a new one with the same name or slug:
    {value: for FixView._selected(), message, to}, or None. Objects within
    another one, such as racks, are left out: their name says too little.
    """
    name, maker = to.get(info.name, ''), to.get('manufacturer', '')
    if not name or (SCOPES.get(info.name) and info.name != 'device_type'):
        return None
    kind = capfirst(str(info.model._meta.verbose_name))
    for fix in additions.planned(import_, info, group):
        if slugify(additions.name_of(fix)) == slugify(name) and fix['to'].get('manufacturer', '') == maker:
            shown = ' '.join(filter(None, [maker, additions.name_of(fix)]))
            return {'value': f'new:{fix["id"]}', 'to': additions.target(fix, info), 'message': _(
                '{type} {name} is already added in this import. Use it for these rows, or enter another name.').format(
                    type=kind, name=shown)}
    fields = {field.name for field in info.model._meta.get_fields()}
    label = 'model' if info.name == 'device_type' else 'name'
    if label not in fields:
        return None
    same = Q(**{f'{label}__iexact': name})
    if 'slug' in fields and slugify(name):
        same |= Q(slug=slugify(name))
    found = info.model.objects.restrict(request.user, 'view').filter(same)
    if info.name == 'device_type':
        found = found.filter(manufacturer__name=maker)
    obj = found.first()
    if obj is None:
        return None
    to = {info.name: str(getattr(obj, info.lookup)), **({'manufacturer': maker} if maker else {})}
    return {'value': str(obj.pk), 'to': to, 'message': _(
        '{type} {name} already exists in NetBox. Use it for these rows, or enter another name.').format(
            type=kind, name=' '.join(filter(None, [maker, str(obj)])))}


def library_results(text, maker):
    """What the search in the device type library shows for a text."""
    library = get_library()
    found, count, is_similar = library.search(text, maker)
    return {'query': text, 'found': found, 'found_count': count, 'is_similar': is_similar,
            'library_date': library.date, 'library_count': len(library.entries)}


class PanelView(StepMixin, View):
    """The form below a problem: add the missing object, or select another value."""

    def get(self, request, pk):
        import_ = self.get_import(request, pk)
        if field := request.GET.get('missing'):
            return self.render_many(request, import_, *missing_groups(request, import_, field))
        group = find_group(import_, request.GET.get('key', ''))
        action = request.GET.get('action')
        if action == 'other':
            # The problem with all its answers, below the list of suggestions.
            shown = describe(group, get_type(import_.model._meta.label_lower), request.user)
            template = 'netbox_import/inc/problem.html' if request.htmx else 'netbox_import/panel.html'
            return render(request, template, {
                'import': import_, 'group': shown, 'is_other': True, 'steps': steps(import_, 3),
                'subtitle': subtitle(import_)})
        action = 'add' if action == 'add' else 'select'
        return self.render(request, import_, group, action)

    def render(self, request, import_, group, action, data=None, errors=(), definition='', to=None):
        """`to` is what could not be added, if an object with that name may exist."""
        import_type = get_type(import_.model._meta.label_lower)
        info = import_type.fields.get(group['field'])
        if info is None or (action == 'add' and (info.model is None or not additions.is_addable(info.model))):
            raise Http404
        shown = describe(group, import_type, request.user)
        record = group['details'].get('record') or {}
        value = group['details'].get('current') or group['value']
        existing = find_existing(request, import_, group, info, to) if errors and to else None
        context = {'import': import_, 'group': shown, 'action': action, 'definition': definition, 'existing': existing,
                   'errors': [existing['message']] if existing else errors}
        if action == 'select':
            label = ngettext('Apply this value to {count} row', 'Apply this value to all {count} rows', group['rows'])
            # A device type of any manufacturer will do: it brings its manufacturer along.
            scope = record if 'manufacturer' not in record else None
            context['input'] = inputs.build(one_of(info), 'value', '', request.user, scope=scope, by_pk=True,
                                            label=label.format(count=group['rows']),
                                            extra=[('', '---------'), *additions.planned_options(import_, info, group)])
        else:
            context['inputs'], context['more'] = self.add_inputs(request, import_, info, group, record, value, data)
            context['is_more_open'] = bool(errors) or any(item['is_changed'] for item in context['more'])
            if info.model._meta.label_lower == 'dcim.devicetype':
                text = request.GET.get('q', value)
                context.update(is_device_type=True, **library_results(text, record.get('manufacturer', '')))
                if request.htmx and request.htmx.target == f'library-{group["key"]}':
                    return render(request, 'netbox_import/inc/library_results.html', context)
        template = 'netbox_import/inc/panel.html' if request.htmx else 'netbox_import/panel.html'
        return render(request, template, {**context, 'steps': steps(import_, 3), 'subtitle': subtitle(import_)})

    def render_many(self, request, import_, info, groups, data=None, errors=()):
        """The values that all missing objects of one type get, below their list."""
        if info.name == 'device_type':
            raise Http404
        shown = bulk.describe_missing(info.name, groups, get_type(import_.model._meta.label_lower))
        fields = [self.add_input(request, import_, info, field, additions.initial(field, info.model, '', {}), data)
                  for field in additions.shared_fields(info.model, SCOPES.get(info.name, ()))]
        template = 'netbox_import/inc/panel_many.html' if request.htmx else 'netbox_import/panel.html'
        return render(request, template, {
            'import': import_, 'item': shown, 'inputs': fields, 'errors': errors, 'is_many': True,
            'group': {'title': shown['title']}, 'steps': steps(import_, 3), 'subtitle': subtitle(import_)})

    def add_inputs(self, request, import_, info, group, record, value, data):
        """(inputs, inputs under "Additional fields") to add an object. data: what was entered before, if anything."""
        in_rack = group['details'].get('in_rack')
        is_device_type = info.model._meta.label_lower == 'dcim.devicetype'
        parts = []
        for fields in additions.all_fields(info.model):
            parts.append([])
            for field in fields:
                initial, help_text, extra = additions.initial(field, info.model, value, record), None, []
                if field.kind == 'object' and initial and (field.name in record or field.name == 'device'):
                    known = {key for key, _label in inputs.options_for(field, request.user) or ()}
                    if initial not in known:
                        extra = [(initial, _('{name} (new)').format(name=initial))]
                    if initial not in known and field.name == 'manufacturer':
                        help_text = _('This manufacturer does not exist in NetBox and will be added.')
                elif field.name == 'u_height' and is_device_type:
                    # NetBox's default of 1 may be wrong, so the height is asked for when it matters.
                    initial, help_text = ('', '') if in_rack else (
                        '0', _('Set to 0 because none of these rows has a rack position.'))
                parts[-1].append(self.add_input(
                    request, import_, info, field, initial, data, help_text, extra, scope={'site': record.get('site')}))
        return parts

    @staticmethod
    def add_input(request, import_, info, field, initial, data=None, help_text=None, extra=(), scope=None):
        """One field of the form for a new object. The label and the help text are NetBox's own."""
        value = initial if data is None else data.get(field.name, '')
        new_name = data.get(f'{field.name}-new', '') if data else ''
        if field.name == 'slug':
            help_text = _('Leave blank to create it from the name.')
        elif help_text is None:
            # Explains how to write a value in a file, which a list makes clear by itself.
            help_text = '' if field.model is not None else strip_tags(field.help_text)
        if not value or not field.required:
            # Otherwise the browser selects the first one, which nobody chose.
            extra = [('', '---------'), *extra]
        if field.model is not None:
            extra = [*extra, *additions.planned_names(import_.fixes, field)]
        item = inputs.build(
            field, f'data-{field.name}', value, request.user, scope=scope, required=field.required,
            help_text=help_text, extra=extra, is_multiple=True, new_name=new_name,
            can_add=field.kind == 'object' and additions.can_add_by_name(request.user, field.model, [
                name for name in additions.BELONGS_TO
                if any(name == other.name for fields in additions.all_fields(info.model) for other in fields)]))
        if field.name == 'color':
            item.update(options=[(str(key), str(label)) for key, label in ColorChoices], is_color=True)
        item['is_changed'] = str(value) != str(initial)
        return item


def entered(post):
    """{field: text} as the Add form sent it, to show it again. The name of a new object is under "<field>-new"."""
    return {name.removeprefix('data-'): ','.join(post.getlist(name)) for name in post if name.startswith('data-')}


def one_of(info):
    """A field for several objects, such as tags, as a list to select one of them."""
    return replace(info, kind='object') if info.kind == 'objects' else info


def missing_groups(request, import_, field):
    """The field and the groups of a long list of missing objects."""
    import_type = get_type(import_.model._meta.label_lower)
    groups = bulk.split(open_problems(import_), import_type, request.user)[2].get(field)
    if not groups:
        raise Http404
    return import_type.fields[field], groups


class PrefixView(StepMixin, View):
    """The form to add a prefix for a network of the file that has none."""

    def get(self, request, pk):
        import_ = self.get_import(request, pk)
        network, fix = find_network(request, import_, request.GET)
        # What was entered in the list goes along.
        entered = request.GET.get(f'prefix-{network["key"]}')
        if fix is None and entered is not None:
            network.update(prefix=entered.strip(), replace=f'replace-{network["key"]}' in request.GET)
        return self.render(request, import_, network)

    def render(self, request, import_, network, data=None, errors=()):
        """data: what was entered before, if it could not be saved."""
        data = data or {'vlan': '', **{name: network.get(name) for name in ('prefix', 'site', 'replace')},
                        **({'vlan': network['vlan']} if network.get('vlan') else {})}
        site = get_type('dcim.device').fields['site']
        vlans, vlan_help = vlan_options(request.user), ''
        if get_type(import_.model._meta.label_lower).has_management and import_.options.get('mgmt_name') != 'fixed':
            vlan_help = _('New management interfaces are named after the VLAN, for example Vlan100.')
        if vlans is None:
            vlan_help = ' '.join(filter(None, [_('Enter the VLAN ID.'), vlan_help]))
        shown = {'name': '', 'value': '', 'options': None, 'required': False, 'help_text': ''}
        fields = [
            {**shown, 'name': 'prefix', 'label': _('Prefix'), 'value': data['prefix'], 'required': True,
             'help_text': _('VRF: {name}').format(name=network['vrf']) if network['vrf'] else ''},
            inputs.build(site, 'site', data['site'], request.user,
                         extra=[('', '---------'), *new_names(import_, site, [])]),
            {**shown, 'name': 'vlan', 'label': _('VLAN'), 'value': data['vlan'], 'help_text': vlan_help,
             'options': vlans},
        ]
        for item in fields:
            item['id'] = f'id_{item["name"]}-{network["key"]}'
        template = 'netbox_import/inc/prefix.html' if request.htmx else 'netbox_import/panel.html'
        return render(request, template, {
            'import': import_, 'network': network, 'inputs': fields, 'errors': errors, 'is_prefix': True,
            'masks': prefixes.listed_masks(network.get('masks') or ()), 'replace': data['replace'],
            'group': {'title': _('Edit Prefix') if network.get('fix') else _('Add Prefix')},
            'steps': steps(import_, 3), 'subtitle': subtitle(import_)})


def find_network(request, import_, params):
    """(network, None) for a network of the last check that has no prefix, or (values, fix) of an added prefix."""
    if not prefixes.can_add(request.user):
        raise Http404
    if name := params.get('fix'):
        for fix in () if import_.has_written else import_.fixes:
            if fix['id'] == name and fix['kind'] == 'prefix':
                return {**fix, 'fix': name}, fix
    for network in prefixes.still_missing(import_):
        if not name and network['key'] == params.get('key'):
            return network, None
    raise Http404


def vlan_options(user):
    """[(ID, label)] for the VLAN of a new prefix, or None when there are too many for a list."""
    vlans = list(VLAN.objects.restrict(user, 'view').select_related('site', 'group')[:inputs.MAX_OPTIONS + 1])
    if len(vlans) > inputs.MAX_OPTIONS:
        return None
    # The same number can exist at every site.
    return [('', '---------'), *((str(vlan.pk), ', '.join(map(str, filter(None, [vlan, vlan.site or vlan.group]))))
                                 for vlan in vlans)]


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
        import_.save_change('fixes')
        if import_.rows.count() > get_number('background_rows'):
            # Checking takes a while. The page starts it, and the user can go on with the next problem.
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
        if group['field'] == 'device_type' and to.get('manufacturer'):
            # The model alone does not say what changes when only the manufacturer is different.
            maker = (group['details'].get('record') or {}).get('manufacturer')
            value, label = f'{maker} {value}' if maker else value, f'{to["manufacturer"]} {label}'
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

    @staticmethod
    def _bundle(made, text):
        """Fixes of one click are listed, and can be undone, as one."""
        name = uuid.uuid4().hex[:12]
        for fix in made:
            fix.update(bundle=name, bundle_text=str(text))

    def fix_suggestions(self, request, import_):
        """Use the suggestions that were left selected in the list."""
        wanted = set(request.POST.getlist('use'))
        import_type = get_type(import_.model._meta.label_lower)
        groups = [group for group in import_.check_result.get('groups', [])
                  if group['key'] in wanted and group['suggestions'] and group['field'] in import_type.fields]
        if not groups:
            messages.error(request, _('Select at least one correction.'))
            return redirect('plugins:netbox_import:import_check', pk=import_.pk)
        for group in groups:
            suggestion = group['suggestions'][0]
            self._use(import_, group, import_type.fields[group['field']], suggestion['to'], suggestion['label'])
        self._bundle(import_.fixes[-len(groups):], ngettext(
            '{count} suggested correction is applied', '{count} suggested corrections are applied',
            len(groups)).format(count=len(groups)))

    def _add_from_library(self, request, import_, group, info, entry):
        """The fixes that add a device type of the library, and its manufacturer if NetBox does not have it."""
        row_maker = (group['details'].get('record') or {}).get('manufacturer', '')
        text = group['details'].get('current') or group['value'] or ''
        maker = maker_name(entry, row_maker, request.user, text)
        return [*self._new_maker(import_, group, maker), fixes.make(
            'add', key=group['key'], text=_('Device type {name} will be added from the device type library').format(
                name=f'{maker} {entry.model}'),
            rows=group['rows'], field=info.name, value=group['value'], scope=group['scope'],
            to={info.name: entry.model, 'manufacturer': maker}, type='dcim.devicetype',
            data={'manufacturer': maker, 'model': entry.model}, yaml='', library=entry.slug)]

    def fix_library(self, request, import_):
        """Add one device type of the library: the one that matches, or one from the search."""
        group, info = self._group(request, import_)
        entry = get_library().by_slug.get(self.argument)
        if entry is None or group['field'] != 'device_type' or info is None or info.model is None \
                or not additions.can_add(request.user, info.model):
            raise Http404
        made = self._add_from_library(request, import_, group, info, entry)
        if failed := additions.try_all(import_.fixes, made, request):
            return PanelView().render(request, import_, group, 'add', errors=list(failed.values()),
                                      to=made[-1]['to'])
        self._keep_additions(import_, group, made)

    def fix_libraries(self, request, import_):
        """Add the device types that were left selected in the list."""
        wanted = set(request.POST.getlist('use'))
        import_type = get_type(import_.model._meta.label_lower)
        info = import_type.fields.get('device_type')
        if info is None or not additions.can_add(request.user, info.model):
            raise Http404
        before, made = import_.fixes, []
        for group in import_.check_result.get('groups', []):
            entry = get_library().by_slug.get(group['details'].get('library', {}).get('slug'))
            if entry and group['key'] in wanted:
                import_.fixes = before + made  # a new manufacturer is added only once
                made += self._add_from_library(request, import_, group, info, entry)
        import_.fixes = before
        if not made:
            messages.error(request, _('Select at least one device type.'))
            return redirect('plugins:netbox_import:import_check', pk=import_.pk)
        self._add_many(request, import_, info, made)

    def _add_many(self, request, import_, info, made, same=()):
        """
        Keep the additions that can be saved, as one entry in the list of
        fixes. `same` are other spellings of the new names.
        """
        failed = additions.try_all(import_.fixes, made, request)
        if failed:
            messages.warning(request, ngettext(
                '{count} object cannot be added: {error}', '{count} objects cannot be added. The first error: {error}',
                len(failed)).format(count=len(failed), error=next(iter(failed.values()))[:300]))
            made = [fix for fix in made if fix['id'] not in failed]
            names = {(tuple(fix.get('scope') or ()), fix['to'].get(info.name)) for fix in made}
            same = [fix for fix in same if (tuple(fix['scope']), fix['to'][info.name]) in names]
        count = sum(fix['field'] == info.name and not fix.get('nested') for fix in made)
        self._bundle([*made, *same], _('{count} {type} will be added').format(
            count=count, type=info.model._meta.verbose_name if count == 1 else info.model._meta.verbose_name_plural))
        import_.fixes = [*import_.fixes, *made, *same]

    def fix_addall(self, request, import_):
        """Add all missing objects of one type, with the values that were entered for all of them, if any."""
        info, groups = missing_groups(request, import_, self.argument)
        shared, names = additions.read_form(request.POST, info.model)
        made, same = [], []
        try:
            made += self._nested(import_, info, shared, names, request, groups[0])
        except ValidationError as exc:
            return self._show_many(request, import_, info, groups, exc.messages)
        except PermissionDenied as exc:
            return self._show_many(request, import_, info, groups, [str(exc)])
        for alike in bulk.distinct(groups).values():
            first, *others = alike
            name = first['details'].get('current') or first['value']
            maker = (first['details'].get('record') or {}).get('manufacturer') if info.name == 'device_type' else ''
            if maker:
                made += self._new_maker(import_, first, maker, made)
            data = {**bulk.new_object(info, first), **shared}
            found_by = additions.reference(info, data)
            for group in alike:
                adds = group is first
                text = (_('{type} {name} will be added') if adds else _('{type} "{value}" is set to {name}')).format(
                    type=capfirst(str(info.model._meta.verbose_name)), name=name, value=group['value'])
                details = {'field': info.name, 'value': group['value'], 'scope': group['scope'],
                           'to': {info.name: found_by, **({'manufacturer': maker} if maker else {})}}
                if adds:
                    details.update(type=info.model._meta.label_lower, data=data, yaml='')
                (made if adds else same).append(fixes.make(
                    'add' if adds else 'value', key=group['key'], text=text, rows=group['rows'], **details))
        if shared:
            # The form is still open, so a wrong value can be corrected there.
            if failed := additions.try_all(import_.fixes, made, request):
                return self._show_many(request, import_, info, groups, list(dict.fromkeys(failed.values()))[:3])
        self._add_many(request, import_, info, made, same)

    @staticmethod
    def _show_many(request, import_, info, groups, errors):
        return PanelView().render_many(request, import_, info, groups, entered(request.POST), errors)

    def fix_blankall(self, request, import_):
        """Leave the field blank in all rows with a missing object."""
        info, groups = missing_groups(request, import_, self.argument)
        keys = {group['key'] for group in groups}
        numbers = [number for number, problems in import_.rows.values_list('number', 'problems')
                   if any(item['key'] in keys for item in problems)]
        import_.fixes = import_.fixes + [fixes.make('clear', field=info.name, text=_without(numbers, info))]
        import_.fixes[-1]['rows'] = numbers

    def fix_remark(self, request, import_):
        """What to do with remarks in a column for something else."""
        group, info = self._group(request, import_)
        texts = {
            'comments': _('Other text in {field} is moved to Comments'), 'blank': _('Other text in {field} is removed'),
            'keep': _('Text in {field} is kept'),
        }
        if self.argument not in texts or info is None or group['kind'] not in ('remark', 'missing'):
            raise Http404
        text = texts[self.argument].format(field=info.label)
        found = group['details'].get('texts', [])
        if group['kind'] == 'missing':
            # A name that is not one, such as the rack "ceiling".
            found = [group['value']]
            text = _('{field} "{value}" is moved to Comments').format(field=info.label, value=group['value'])
        self._fix(import_, group, 'remark', text, field=group['field'], values=found, how=self.argument)

    def fix_racklocation(self, request, import_):
        group, _info = self._group(request, import_)
        self._fix(import_, group, 'rack_location', _('Devices in a rack use the location of the rack'))

    def fix_lifecycle(self, request, import_):
        """Use one of the values that the file has for the lifecycle of a device type."""
        group, info = self._group(request, import_)
        found = group['details'].get('values', [])
        index = whole_number(self.argument, 0, len(found) - 1)
        if group['kind'] != 'lifecycle' or index is None or info is None:
            raise Http404
        value = found[index][0]
        text = _('{field} of device type {name} is set to {value}').format(
            field=info.label, name=' '.join(filter(None, group['scope'])), value=value[:60])
        self._fix(import_, group, 'lifecycle', text, field=group['field'], type=group['scope'], value=value)

    def fix_select(self, request, import_):
        group, info = self._group(request, import_)
        value = request.POST.get('value', '').strip()
        if info is None or not value:
            messages.error(request, _('Select a value first.'))
            return redirect('plugins:netbox_import:import_check', pk=import_.pk)
        if info.model is None:
            self._use(import_, group, info, {info.name: value}, dict(info.choices).get(value, value))
            return
        to, label = self._selected(request, import_, group, info, value)
        if to is None:
            messages.error(request, _('"{value}" does not exist in NetBox.').format(value=value))
            return redirect('plugins:netbox_import:import_check', pk=import_.pk)
        self._use(import_, group, info, to, label)

    @staticmethod
    def _selected(request, import_, group, info, value, by_pk=True):
        """({field: text}, label) of the selected object, which can be new in this import, or (None, '')."""
        for fix in additions.planned(import_, info, group):
            if value == f'new:{fix["id"]}':
                return additions.target(fix, info), additions.name_of(fix)
        queryset = info.model.objects.all()
        if hasattr(queryset, 'restrict'):
            queryset = queryset.restrict(request.user, 'view')
        obj = queryset.filter(pk=value).first() if by_pk and value.isdecimal() and len(value) < 19 else None
        obj = obj or queryset.filter(**{info.lookup: value}).first()
        if obj is None:
            return None, ''
        to = {info.name: str(getattr(obj, info.lookup))}
        if info.name == 'device_type':
            to['manufacturer'] = obj.manufacturer.name
        return to, str(obj)

    def fix_existing(self, request, import_):
        """Use the object that already has the name of the new one."""
        group, info = self._group(request, import_)
        if info is None or info.model is None or group['kind'] not in ('missing', 'required'):
            raise Http404
        to, label = self._selected(request, import_, group, info, self.argument)
        if to is None:
            raise Http404
        if group['kind'] == 'required':
            self._use_as_default(import_, group, info, to, label)
        else:
            self._use(import_, group, info, to, label)

    def fix_add(self, request, import_):
        group, info = self._group(request, import_)
        if info is None or info.model is None or not additions.can_add(request.user, info.model):
            raise Http404
        data, names = additions.read_form(request.POST, info.model)
        definition = request.POST.get('definition', '')
        if file := request.FILES.get('definition_file'):
            definition = file.read(1024 * 1024).decode(errors='replace')
        made = []
        try:
            made = self._additions(request, import_, group, info, data, names, definition.strip())
            for index, fix in enumerate(made):
                additions.try_out([*import_.fixes, *made[:index]], fix, request)
        except ValidationError as exc:
            return PanelView().render(request, import_, group, 'add', entered(request.POST), exc.messages,
                                      definition, to=made[-1]['to'] if made else None)
        except PermissionDenied as exc:
            return PanelView().render(request, import_, group, 'add', entered(request.POST), [str(exc)],
                                      definition)
        self._keep_additions(import_, group, made)

    def _keep_additions(self, import_, group, made):
        if group['kind'] == 'required':
            # The rows have no value that the new object could be found by, so all of them get it.
            to = made[-1]['to']
            name = group['field']
            label = get_type(import_.model._meta.label_lower).fields[name].label
            made.append(fixes.make(
                'default', key=group['key'], rows=group['rows'], to=to, **self._default_scope(group),
                text=self._default_text(group, label, to[name])))
            self._bundle(made, made[-2]['text'])
        import_.fixes = [fix for fix in import_.fixes if fix['key'] != group['key']] + made

    @staticmethod
    def _default_scope(group):
        """A device type is given to the rows of one manufacturer. Other values are for all rows without one."""
        return {'field': group['field'], 'scope': group['scope']} if group['field'] == 'device_type' else {}

    @staticmethod
    def _default_text(group, field, value):
        if any(group['scope']):
            return _('{field} is set to {value} where it was missing for {name}').format(
                field=field, value=value, name=group['scope'][0])
        return _('{field} is set to {value} where it was missing').format(field=field, value=value)

    @staticmethod
    def _new_maker(import_, group, maker, made=()):
        """[the fix that adds this manufacturer], or nothing when it exists or is added already."""
        from dcim.models import Manufacturer

        planned = {fix['to'].get('manufacturer') for fix in [*import_.fixes, *made] if fix['kind'] == 'add'}
        if not maker or maker in planned or Manufacturer.objects.filter(name=maker).exists():
            return []
        original = (group['details'].get('record') or {}).get('manufacturer') or maker
        if not same_maker(original, maker) and not values.alike(original, [maker]):
            original = maker  # another manufacturer was selected for these rows, which says nothing about others
        return [fixes.make(
            'add', text=_('Manufacturer {name} will be added').format(name=maker), rows=group['rows'],
            field='manufacturer', value=original, scope=[], to={'manufacturer': maker}, type='dcim.manufacturer',
            data={'name': maker})]

    @staticmethod
    def _nested(import_, info, data, names, request, group):
        """
        The fixes that add the objects in `names`, {field: name}: those that the
        new object refers to and that were entered by their name. One that exists
        is used instead. `data` gets the name by which each of them is found.
        """
        fields = addable_type(info.model._meta.label_lower).fields
        made = []
        for field_name, name in names.items():
            field = fields[field_name]
            if info.name == 'device_type' and field_name == 'manufacturer':
                continue  # see _new_maker()
            if not additions.can_add_by_name(request.user, field.model):
                raise PermissionDenied(_('You do not have permission to add this {name}.').format(
                    name=field.model._meta.verbose_name))
            label = field.model._meta.label_lower
            same = [text for text, _label in additions.planned_names([*import_.fixes, *made], field)
                    if text.casefold() == name.casefold()]
            found = field.model.objects.restrict(request.user, 'view').filter(
                **{f'{additions.key_field(addable_type(label))}__iexact': name})
            if data.get('site') and 'site' in related_labels(label):
                found = found.filter(site__name=data['site'])
            if same or (obj := found.first()):
                data[field_name] = same[0] if same else str(getattr(obj, field.lookup))
                continue
            new = additions.data_by_name(field.model, name, data)
            if new is None:
                raise ValidationError(_('{type} {name} cannot be added without a site or manufacturer.').format(
                    type=capfirst(str(field.model._meta.verbose_name)), name=name))
            made.append(fixes.make(
                'add', text=_('{type} {name} will be added').format(
                    type=capfirst(str(field.model._meta.verbose_name)), name=name),
                rows=group['rows'], field=field_name, value=name, scope=[], to={field_name: name}, type=label,
                data=new, yaml='', nested=True))
        return made

    def _additions(self, request, import_, group, info, data, names, definition):
        """The new object, and before it the objects that it refers to and that do not exist either."""
        known_as = dict(data)
        made = self._nested(import_, info, known_as, names, request, group)
        if definition:
            read = additions.read_definition(definition)
            known_as.update({name: str(read[name]) for name in ('manufacturer', 'model')})
        name = known_as.get('name') or known_as.get('model') or ''
        to = {info.name: additions.reference(info, known_as)}
        if info.name == 'device_type':
            to['manufacturer'] = known_as.get('manufacturer', '')
            made += self._new_maker(import_, group, to['manufacturer'])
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
        to, label = {info.name: value}, dict(info.choices).get(value, value)
        if info.model is not None:
            to, label = self._selected(request, import_, group, info, value, by_pk=group['field'] == 'device_type')
            if to is None:
                messages.error(request, _('"{value}" does not exist in NetBox.').format(value=value))
                return redirect('plugins:netbox_import:import_check', pk=import_.pk)
        self._use_as_default(import_, group, info, to, label)

    def _use_as_default(self, import_, group, info, to, label):
        """For rows without a value."""
        text = self._default_text(group, info.label, label)
        self._fix(import_, group, 'default', text, to=to, **self._default_scope(group))

    def fix_skip(self, request, import_):
        group, _info = self._group(request, import_)
        numbers = rows_of(import_, group['key'])
        self._fix(import_, group, 'skip', _skipped_text(numbers), numbers=numbers)
        import_.fixes[-1]['rows'] = numbers
        _show_skipped(import_, numbers)

    def fix_skiprows(self, request, import_):
        """Skip all rows that the filter on the page finds. The address has the filter, the button the count."""
        import_type = get_type(import_.model._meta.label_lower)
        found = open_problems(import_)
        problem, _field, row_filter = read_filter(
            request, import_, import_type, found, bulk.split(found, import_type, request.user))
        if not problem and not row_filter.is_active:
            raise Http404
        numbers = row_filter.to_skip(request.GET.get('state', ''), fixes.Fixes(import_.fixes).skipped)
        if not numbers or str(len(numbers)) != self.argument:
            # For example, the same import was changed in another tab.
            messages.error(request, _('The rows have changed. No rows were skipped. Check the filter and try again.'))
            return redirect('plugins:netbox_import:import_check', pk=import_.pk)
        text = ngettext('{count} row is skipped ({filter})', '{count} rows are skipped ({filter})', len(numbers))
        found_by = ', '.join(filter(None, [problem, row_filter.describe()]))
        import_.fixes = [*import_.fixes, fixes.make(
            'skip', text=text.format(count=len(numbers), filter=found_by), rows=numbers)]
        _show_skipped(import_, numbers)

    def fix_first(self, request, import_):
        """Of rows about the same thing, use only the first."""
        group, _info = self._group(request, import_)
        first, *others = rows_of(import_, group['key'])
        self._fix(import_, group, 'skip', _('Row {number} is imported. {others}').format(
            number=first, others=_skipped_text(others)))
        import_.fixes[-1]['rows'] = others
        _show_skipped(import_, others)

    def fix_clear(self, request, import_):
        """Leave the field blank: in all rows, or in all but the first when they share a value."""
        group, info = self._group(request, import_)
        numbers = rows_of(import_, group['key'])
        if group['kind'] == 'duplicate':
            numbers = numbers[1:]
        self._fix(import_, group, 'clear', _without(numbers, info), field=group['field'])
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

    def fix_prefix(self, request, import_):
        """Add the prefix that was entered in the form, or change one that was added in this import."""
        network, old = find_network(request, import_, request.POST)
        data = {name: request.POST.get(name, '').strip() for name in ('prefix', 'site', 'vlan', 'replace')}
        others = [fix for fix in import_.fixes if old is None or fix['id'] != old['id']]
        try:
            rows = RowValues(import_, request.user, with_prefixes=False).build_all()
            fix = self._new_prefix(network, data['prefix'], data['site'], bool(data['replace']), rows,
                                   self._vlan(request.user, data['vlan'], data['site']))
            prefixes.validate(others, fix, request.user, rows)
            if failed := prefixes.try_out(others, [fix], request, Masks(request.user)):
                raise ValidationError(failed[0][1])
        except ValidationError as exc:
            return PrefixView().render(request, import_, network, data, exc.messages)
        if old is None:
            import_.fixes = [*import_.fixes, fix]
        else:
            # It keeps its place in the list, also among those that were added with one click.
            import_.fixes = [{**other, **fix, 'id': other['id']} if other['id'] == old['id'] else other
                             for other in import_.fixes]

    def fix_prefixes(self, request, import_):
        """Add the selected prefixes of the list, with the sizes entered there. All of them, or none if one is wrong."""
        if not prefixes.can_add(request.user):
            raise Http404
        wanted = set(request.POST.getlist('use'))
        networks = prefixes.still_missing(import_)
        for network in networks:
            network['is_selected'] = network['key'] in wanted
            if network['is_selected']:
                network['value'] = request.POST.get(f'prefix-{network["key"]}', network['prefix']).strip()
                network['replace'] = f'replace-{network["key"]}' in request.POST
        if not any(network['is_selected'] for network in networks):
            messages.error(request, _('Select at least one prefix.'))
            return redirect('plugins:netbox_import:import_check', pk=import_.pk)
        rows = RowValues(import_, request.user, with_prefixes=False).build_all()
        made = {}  # {(VRF, prefix): (network, fix)}
        # Those that were changed come first. What a larger one covers now is not needed any more.
        for network in sorted(networks, key=lambda item: item.get('value') == item['prefix']):
            if not network['is_selected']:
                continue
            try:
                fix = self._new_prefix(network, network['value'], network['site'], network['replace'], rows)
                if network['value'] == network['prefix'] and any(
                        prefixes.is_inside(fix, other) for _network, other in made.values()):
                    continue
                if (fix['vrf'], fix['prefix']) in made:
                    continue
                prefixes.validate(import_.fixes, fix, request.user, rows)
                made[fix['vrf'], fix['prefix']] = network, fix
            except ValidationError as exc:
                network['error'] = ' '.join(exc.messages)
        new = [fix for _network, fix in made.values()]
        errors = {fix['id']: error for fix, error in prefixes.try_out(
            import_.fixes, new, request, Masks(request.user))}
        for network, fix in made.values():
            if fix['id'] in errors:
                network['error'] = errors[fix['id']]
        if any(network.get('error') for network in networks):
            return render(request, 'netbox_import/panel.html', {
                'import': import_, 'networks': networks, 'is_networks': True,
                'has_masks': any(item.get('masks') for item in networks),
                'address_count': sum(item['count'] for item in networks), 'group': {'title': _('Add Prefixes')},
                'steps': steps(import_, 3), 'subtitle': subtitle(import_)})
        if len(new) > 1:
            self._bundle(new, _('{count} prefixes will be added').format(count=len(new)))
        import_.fixes = [*import_.fixes, *new]

    @staticmethod
    def _new_prefix(network, text, site, replace, rows, vlan=None):
        """The fix for a prefix that was entered. Raises ValidationError. rows: without prefixes of this import."""
        prefix = prefixes.read(text)
        fix = fixes.make('prefix', key=network['key'], prefix=str(prefix), vrf=network['vrf'], site=site,
                         vlan=vlan.pk if vlan else None, replace=replace)
        fix['rows'] = len(prefixes.rows_of(fix, rows))
        fix['masks'] = prefixes.masks_in_file(fix, rows)
        details = ', '.join(filter(None, [network['vrf'], site, str(vlan or '')]))
        fix['text'] = _('Prefix {prefix} will be added').format(prefix=prefix) + (f' ({details})' if details else '')
        if others := [length for length in fix['masks'] if length != prefix.prefixlen]:
            fix['text'] += '. ' + (_('Its mask replaces {masks} in the file') if replace else
                                   _('Addresses with {masks} in the file keep their mask')).format(
                                       masks=prefixes.listed_masks(others))
        return fix

    @staticmethod
    def _vlan(user, text, site):
        """The selected VLAN, or the one with the number that was entered. Raises ValidationError."""
        if not text:
            return None
        vlans = VLAN.objects.restrict(user, 'view')
        number = whole_number(text, 1, 10 ** 9)
        if vlan_options(user) is not None:
            found = list(vlans.filter(pk=number))
        else:
            found = list(vlans.filter(vid=number))
            if len(found) > 1:
                found = [vlan for vlan in found if site and vlan.site and vlan.site.name == site] or found
        if len(found) > 1:
            raise ValidationError(_('Several VLANs have the VLAN ID {number}. Leave the VLAN blank and set it in '
                                    'NetBox after the import.').format(number=number))
        if not found:
            raise ValidationError(_('VLAN "{value}" does not exist in NetBox.').format(value=text))
        return found[0]

    def fix_undo(self, request, import_):
        name = request.POST.get('id')
        undone = [fix for fix in import_.fixes if name in (fix['id'], fix.get('bundle'))]
        import_.fixes = [fix for fix in import_.fixes if fix not in undone]
        # Values of selected rows go back to what they were.
        if edits := [fix for fix in undone if fix['kind'] in ('edit', 'clear')]:
            names = {name for fix in edits for name in fix.get('to') or [fix['field']]}
            show_values(import_, request.user, {number for fix in edits for number in fix['rows']}, names)
        included = fixes.Fixes(undone).skipped - fixes.Fixes(import_.fixes).skipped
        import_.rows.filter(number__in=included, skip=False, state=RowStateChoices.SKIPPED).update(
            state=RowStateChoices.UNCHECKED)

    def fix_check(self, request, import_):
        """Try again after a check that failed. Nothing changes, but every action here leads to a check."""


def _show_skipped(import_, numbers):
    """Shown at once, also when a large file is checked again later."""
    import_.rows.filter(number__in=numbers).update(state=RowStateChoices.SKIPPED)


def listed(numbers):
    text = ', '.join(map(str, numbers[:10]))
    return text if len(numbers) <= 10 else _('{numbers} and {count} more').format(
        numbers=text, count=len(numbers) - 10)


def _without(numbers, info):
    return ngettext('Row {numbers} is imported without {field}', 'Rows {numbers} are imported without {field}',
                    len(numbers)).format(numbers=listed(numbers), field=str(info.label))


def _skipped_text(numbers):
    return ngettext('Row {numbers} is skipped', 'Rows {numbers} are skipped', len(numbers)).format(
        numbers=listed(numbers))


def is_open_type(group):
    """True for a problem that a new device type can solve."""
    return bool(group) and group['field'] == 'device_type' and group['kind'] in ('missing', 'required')


def can_enter_new(user, info):
    """
    Whether the forms for rows let the user enter the name of a new object. It is then
    reported as missing, with the form to add it. A device type has a search of its own.
    """
    return info.kind == 'object' and info.name != 'device_type' and additions.can_add(user, info.model)


def type_group(import_, row):
    """The problem of a row whose device type is missing, or None."""
    keys = {item['key'] for item in row.problems}
    return next((group for group in import_.check_result.get('groups', [])
                 if group['key'] in keys and is_open_type(group)), None)


class RowValues:
    """The values that rows have now, with all fixes, for Edit Row and Edit Rows."""

    def __init__(self, import_, user, with_prefixes=True):
        """with_prefixes: use the prefixes that are added in this import."""
        self.import_ = import_
        self.type = get_type(import_.model._meta.label_lower, user)
        found = fixes.Fixes(import_.fixes)
        self.builder = RowBuilder(import_, self.type, found, Masks(
            user, fixed=found.masks, planned=found.prefixes if with_prefixes else ()))

    def build_all(self):
        """The data of every row that is not skipped."""
        rows = self.import_.rows.filter(skip=False).exclude(number__in=self.builder.fixes.skipped)
        return [self.builder.build(row) for row in rows]

    def of(self, row):
        """{field: text}"""
        data = self.builder.build(row)
        current = {}
        for name in self.type.fields:
            if name == 'comments':
                current[name] = '\n\n'.join(data.comments)
            elif name in data.notes:
                current[name] = data.original.get(name, '')  # without the mask that was added
            else:
                current[name] = data.record.get(name) or data.original.get(name, '')
        return current


def show_values(import_, user, numbers, names):
    """
    Show the new values of these rows at once, also when a large file is checked
    again later. Until then, the rows are marked as not checked.
    """
    values_ = RowValues(import_, user)
    rows = list(import_.rows.filter(number__in=numbers))
    for row in rows:
        current = values_.of(row)
        for name in names:
            info = values_.type.fields.get(name)
            if info is None:
                continue
            row.preview.pop(name, None)
            if text := current[name]:
                row.preview[name] = {'text': str(dict(info.choices).get(text, text))[:200]}
        if row.state != RowStateChoices.SKIPPED:
            row.state = RowStateChoices.UNCHECKED
    import_.rows.bulk_update(rows, ['preview', 'state'], batch_size=500)


class RowView(StepMixin, View):
    """Edit Row: every value of one row."""

    def get_row(self, request, pk, number):
        import_ = self.get_import(request, pk)
        row = get_object_or_404(import_.rows.exclude(state__in=RowStateChoices.DONE), number=number)
        return import_, row

    def current(self, request, import_, row):
        """(type, {field: text}) as the row has it now, with all fixes."""
        found = RowValues(import_, request.user)
        return found.type, found.of(row)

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
            can_add = name == 'device_type' and is_open_type(group) and additions.can_add(request.user, info.model)
            entry = group['details'].get('library') if can_add else None
            library = [(f'library:{entry["slug"]}', _('{name} (device type library)').format(name=entry['name']))
                       ] if entry else []
            item = inputs.build(info, f'field-{name}', value, request.user, scope=scope, help_text=help_text,
                                extra=[('', '---------'), *library, *new_names(import_, info, list(scope.values()))],
                                can_add=can_enter_new(request.user, info))
            item['can_add'] = can_add
            item['is_bad'] = name in bad
            in_use = value or name in bad or name in import_.options['columns'] or info.required
            (shown if in_use else more).append(item)
        # Columns without a field of their own come first. The values of the others are in the form anyway.
        columns = sorted(file_columns(import_, import_type, row), key=lambda item: item['has_field'])
        template = 'netbox_import/inc/row.html' if request.htmx else 'netbox_import/row.html'
        return render(request, template, {
            'is_modal': bool(request.htmx), 'import': import_, 'row': row, 'inputs': shown, 'more': more,
            'subtitle': subtitle(import_), 'file_columns': columns,
            'steps': steps(import_, 3), 'is_skipped': row.state == RowStateChoices.SKIPPED,
        })

    def post(self, request, pk, number):
        import_, row = self.get_row(request, pk, number)
        from_library = None
        if request.POST.get('action') in ('skip', 'use'):
            row.skip = request.POST['action'] == 'skip'
            if not row.skip:
                # The row may also have been left out together with others.
                for fix in import_.fixes:
                    if fix['kind'] == 'skip':
                        fix['rows'] = [other for other in fix['rows'] if other != row.number]
                import_.fixes = [fix for fix in import_.fixes if fix['kind'] != 'skip' or fix['rows']]
            # Shown at once, also when a large file is checked again later.
            row.state = RowStateChoices.SKIPPED if row.skip else RowStateChoices.UNCHECKED
        else:
            import_type, current = self.current(request, import_, row)
            edited = {}
            for name, before in current.items():
                text = inputs.read(request.POST, f'field-{name}') if f'field-{name}' in request.POST else None
                if name == 'device_type' and text and text.startswith('library:'):
                    from_library = text.removeprefix('library:')
                elif text is not None and text.strip().replace('\r\n', '\n') != before.strip():
                    edited[name] = text.strip()
            own = {*edited, *(('device_type', 'manufacturer') if from_library else ())}
            import_.fixes, kept = fixes.take_out(import_.fixes, row.number, own)
            row.edits.update({**kept, **edited})
            if from_library:
                self.add_from_library(request, import_, import_type, row, from_library)
        row.save(update_fields=['edits', 'skip', 'state'])
        import_.save_change('fixes')
        response = redirect('plugins:netbox_import:import_check', pk=pk)
        if import_.rows.count() <= get_number('background_rows'):
            response = check(import_, request)
        if request.POST.get('action') == 'addtype':
            # The row is saved, so nothing that was entered is lost. The form also has the search in the library.
            row.refresh_from_db()
            import_.refresh_from_db()
            if group := type_group(import_, row):
                address = reverse('plugins:netbox_import:import_panel', kwargs={'pk': pk})
                return redirect(f'{address}?{urlencode({"key": group["key"], "action": "add"})}')
        return response

    @staticmethod
    def add_from_library(request, import_, import_type, row, slug):
        """Give the row a device type of the library, which is added with the import."""
        info, group = import_type.fields['device_type'], type_group(import_, row)
        entry = get_library().by_slug.get(slug)
        if group is None or entry is None or not additions.can_add(request.user, info.model):
            raise Http404
        fixer = FixView()
        made = fixer._add_from_library(request, import_, group, info, entry)
        to = made[-1]['to']
        if failed := additions.try_all(import_.fixes, made, request):
            # It may have been added for another row in the meantime.
            existing = find_existing(request, import_, group, info, to)
            if existing is None:
                messages.error(request, _('Device type {name} cannot be added: {error}').format(
                    name=entry, error=next(iter(failed.values()))[:300]))
                return
            to = existing['to']
        else:
            fixer._keep_additions(import_, group, made)
        row.edits.update(to)
