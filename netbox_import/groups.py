"""
Problems, grouped: 23 rows without a role are one problem with one answer.

The check collects the groups. describe() turns a stored group into what the
page shows: a title, an explanation and the ways to solve it.
"""
import hashlib
import json

from django.core.exceptions import FieldDoesNotExist
from django.utils.text import capfirst
from django.utils.translation import gettext as _
from django.utils.translation import ngettext

from dcim.models import DeviceType, Location, Site

from . import values, words
from .additions import can_add, is_addable
from .library import get_library, same_maker
from .places import Places

#: Most existing names compared for a suggestion.
MAX_CANDIDATES = 20000
#: Different values listed for one device type. More usually means that the column is about single devices.
MAX_VALUES = 4


class Groups:
    def __init__(self, import_type, user):
        self.type = import_type
        self.user = user
        self.found = {}
        self.places = Places(user)

    @staticmethod
    def key(problem):
        parts = [problem.kind, problem.field, problem.value, list(problem.scope),
                 problem.message if problem.kind == 'other' else '']
        return hashlib.sha256(json.dumps(parts).encode()).hexdigest()[:16]

    def add(self, problem, data):
        key = self.key(problem)
        group = self.found.get(key)
        if group is None:
            group = self.found[key] = {
                'key': key, 'kind': problem.kind, 'field': problem.field, 'value': problem.value,
                'scope': list(problem.scope), 'message': problem.message, 'details': problem.details,
                'rows': 0, 'numbers': [], 'suggestions': self._suggest(problem),
            }
            if problem.kind == 'missing' and problem.field == 'device_type' and not is_same_type(group):
                maker = (problem.details.get('record') or {}).get('manufacturer', '')
                if entry := get_library().match(problem.details.get('current') or problem.value, maker):
                    group['details']['library'] = {'slug': entry.slug, 'name': str(entry)}
            if problem.kind == 'missing' and problem.field == 'location' and not group['suggestions']:
                # The row has a site already. Say so when the address belongs to another one.
                sites, is_same = self.places.find(problem.details.get('current') or problem.value)
                if is_same:
                    group['details']['address_of'] = sorted(sites)
        group['rows'] += 1
        if problem.kind == 'remark':
            texts = group['details'].setdefault('texts', [])
            texts.extend(text for text in problem.details['texts'] if text not in texts)
        if len(group['numbers']) < 10:
            group['numbers'].append(data.row.number)
        if problem.kind in ('missing', 'required') and problem.field == 'device_type' and data.record.get('position'):
            group['details']['in_rack'] = True
        return key

    def keep(self, groups):
        """Start from the groups of an earlier check. They must be about other rows."""
        self.found = {group['key']: group for group in groups}

    def as_list(self):
        return sorted(self.found.values(), key=lambda group: -group['rows'])

    def _suggest(self, problem):
        """[{'label', 'to': {field: text}}], best first."""
        info = self.type.fields.get(problem.field)
        if info is None:
            return []
        if problem.kind == 'choice':
            return [{'label': label, 'to': {info.name: key}} for key, label in
                    values.alike_choices(info, problem.value)]
        if problem.kind == 'required' and info.kind == 'choice':
            default = 'front' if info.name == 'face' else self._default(info)
            return [{'label': dict(info.choices)[default], 'to': {info.name: default}}] if default else []
        if problem.kind == 'missing':
            return self._suggest_objects(info, problem)
        if problem.kind == 'value' and info.kind == 'mac' and (mac := values.likely_mac(problem.value)):
            return [{'label': mac, 'to': {info.name: mac}}]
        if problem.kind == 'value' and info.kind == 'dns' and (name := values.likely_dns_name(problem.value)):
            return [{'label': name, 'to': {info.name: name}}]
        return []

    def _default(self, info):
        try:
            default = str(self.type.model._meta.get_field(info.name).default)
        except FieldDoesNotExist:
            return None
        return default if default in dict(info.choices) else None

    @staticmethod
    def _same_type_first(queryset, problem, suggestions):
        """
        Mark and put first the device type that the file means. "C100-24T" and
        "C100-24P" look alike but are different models.
        """
        value = problem.details.get('current') or problem.value
        maker = (problem.details.get('record') or {}).get('manufacturer', '')
        entry = get_library().match(value, maker)
        if entry:
            # NetBox can have it under its model when the file uses the part number.
            for model, name in queryset.filter(model=entry.model).values_list('model', 'manufacturer__name'):
                if same_maker(name, entry.manufacturer):
                    return [{'label': model, 'to': {'manufacturer': name, 'device_type': model}, 'is_same': True}]
        key = words.model_key(value)
        for index, item in enumerate(suggestions):
            names = (item['label'], f'{maker} {item["label"]}', f'{item["to"]["manufacturer"]} {item["label"]}')
            is_own = not maker or same_maker(maker, item['to']['manufacturer'])
            if key in map(words.model_key, names) and (is_own or not entry):
                item['is_same'] = True
                return [item, *suggestions[:index], *suggestions[index + 1:]]
        return suggestions

    def _suggest_objects(self, info, problem):
        queryset = info.model.objects.all()
        if hasattr(queryset, 'restrict'):
            queryset = queryset.restrict(self.user, 'view')
        if info.model is DeviceType:
            # A type of another manufacturer is a good suggestion too, so it brings its manufacturer along.
            found = {}
            for model, maker in queryset.values_list('model', 'manufacturer__name')[:MAX_CANDIDATES]:
                found.setdefault(model, maker)
            wanted = {value: value for value in values.alike(problem.value, found)}
            full = {f'{maker} {model}': model for model, maker in found.items()}
            for text in values.alike(problem.value, full):
                wanted.setdefault(full[text], text)
            suggestions = [{'label': model, 'to': {'manufacturer': found[model], 'device_type': model}}
                           for model in list(wanted)[:values.MAX_SUGGESTIONS]]
            return self._same_type_first(queryset, problem, suggestions)
        by_address = []
        if info.model in (Site, Location) and info.name in ('site', 'location'):
            site = (problem.details.get('record') or {}).get('site', '')
            by_address = self.places.suggest(info, problem.details.get('current') or problem.value, site)
            if by_address and by_address[0]['is_same_address']:
                return by_address
        for other, text in (problem.details.get('record') or {}).items():
            # Only racks of the same site, only locations of the same site.
            if text and other in ('site', 'device', 'virtual_machine') and \
                    any(field.name == other for field in info.model._meta.get_fields()):
                queryset = queryset.filter(**{f'{other}__name': text})
        fields = {field.name for field in info.model._meta.get_fields()}
        label = 'name' if 'name' in fields else info.lookup
        names = {}
        for text, lookup in queryset.values_list(label, info.lookup)[:MAX_CANDIDATES]:
            names.setdefault(str(text), str(lookup))
        by_name = [{'label': text, 'to': {info.name: names[text]}} for text in values.alike(problem.value, names)]
        return by_name or by_address


def is_same_type(group):
    """True when the first suggestion is the device type that the file means, not only one with a similar name."""
    return bool(group['suggestions']) and group['suggestions'][0].get('is_same', False)


def _similar_address(suggestions):
    """What NetBox knows about an address in the file."""
    if not suggestions[0]['is_same_address']:
        return _('Similar physical address in NetBox: {addresses}.').format(
            addresses='; '.join(f'{item["address"]} ({item["label"]})' for item in suggestions))
    if len(suggestions) > 1:
        return _('Several sites in NetBox have this physical address.')
    return _('This is the physical address of a site in NetBox.')


def describe(group, import_type, user):
    """The group with its title, explanation and what the user can do about it."""
    info = import_type.fields.get(group['field'])
    label = str(info.label) if info else ''
    count, value, details = group['rows'], group['value'], group['details']
    rows = ngettext('{count} row.', '{count} rows.', count).format(count=count)
    if count <= 3:
        rows = ngettext('Row {numbers}.', 'Rows {numbers}.', count).format(
            numbers=', '.join(map(str, group['numbers'])))
    kind = group['kind']
    shown = {
        **group, 'label': label, 'title': group['message'] or _('This row cannot be saved'), 'text': rows,
        'can_add': False, 'can_blank': False, 'can_select': False, 'can_set': False,
        'can_edit': count == 1, 'can_skip': True,
        'suggestions': group['suggestions'], 'number': group['numbers'][0] if group['numbers'] else None,
    }
    suggestion = group['suggestions'][0]['label'] if group['suggestions'] else ''

    if kind == 'missing' and info is not None:
        name = info.model._meta.verbose_name
        shown['title'] = _('{type} "{value}" does not exist').format(
            type=capfirst(str(name)), value=details.get('current') or value)
        within = ', '.join(text for text in group['scope'] if text)
        if within and group['field'] not in ('device_type',):
            shown['title'] = _('{type} "{value}" does not exist in {scope}').format(
                type=capfirst(str(name)), value=details.get('current') or value, scope=within)
        if suggestion:
            shown['text'] = rows + ' ' + (_similar_address(group['suggestions']) if 'address' in group['suggestions'][0]
                                          else _('Similar name in NetBox: {name}.').format(name=suggestion))
        elif details.get('address_of'):
            shown['text'] = rows + ' ' + _('This is the physical address of another site: {sites}.').format(
                sites=', '.join(details['address_of'][:values.MAX_SUGGESTIONS]))
        shown['can_add'] = can_add(user, info.model)
        if not shown['can_add']:
            shown['text'] += ' ' + (_('You do not have permission to add it.') if is_addable(info.model)
                                    else _('Add it in NetBox first, or select another one.'))
        if group['field'] == 'device_type':
            maker = details.get('record', {}).get('manufacturer')
            shown['text'] += ' ' + (_('Manufacturer: {name}.').format(name=maker) if maker
                                    else _('The manufacturer is missing.'))
            if shown['can_add']:
                shown['library'] = details.get('library')
                shown['text'] += ' ' + (
                    _('In the device type library: {name}.').format(name=shown['library']['name']) if shown['library']
                    else _('Select Add Device Type to search the device type library.'))
        shown['can_blank'] = not info.required and not suggestion
        shown['can_move'] = shown['can_blank'] and info.kind == 'object' and 'comments' in import_type.fields
        shown.update(can_select=True, add_label=str(name).title(), can_edit=False, can_skip=False)
    elif kind == 'choice':
        shown['title'] = _('"{value}" is not a valid {field}').format(value=value, field=label.lower())
        if suggestion:
            shown['text'] = rows + ' ' + _('The closest match is {name}.').format(name=suggestion)
        shown.update(can_select=True, can_edit=False, can_skip=False)
    elif kind == 'required':
        shown['title'] = _('{field} is missing').format(field=label)
        shown['text'] = rows + ' ' + (
            _('This field is required for devices with a rack position.') if group['field'] == 'face'
            else _('This field is required.'))
        # A name or an address is different in every row.
        same = info is not None and info.kind in ('object', 'choice', 'boolean', 'integer', 'decimal')
        shown.update(can_set=same, suggestions=[], can_edit=count == 1 and not same)
        if group['field'] == 'device_type' and any(group['scope']):
            shown['title'] = _('{field} is missing for {name}').format(field=label, name=group['scope'][0])
        if same and info.kind == 'object':
            shown.update(can_add=can_add(user, info.model), add_label=str(info.model._meta.verbose_name).title())
        if group['suggestions']:
            shown['initial'] = group['suggestions'][0]['to'][group['field']]
    elif kind == 'duplicate':
        shown['title'] = _('{field} {value} appears {count} times in the file').format(
            field=label, value=value, count=len(details.get('numbers', [])))
        if len(details.get('numbers', [])) == 2:
            shown['title'] = _('{field} {value} appears twice in the file').format(field=label, value=value)
        if in_file := details.get('in_file'):
            # They are the same only after the clean-up, so these can be different objects.
            shown['text'] = rows + ' ' + _('The values in the file are different: {values}.').format(
                values=', '.join(f'"{text[:60]}"' for text in in_file[:4]))
        shown.update(is_duplicate=True, can_edit=False, can_skip=False,
                     can_clear=group['field'] in ('mgmt_ip', 'mgmt_mac'), can_allow=group['field'] == 'serial')
    elif kind == 'taken':
        shown['title'] = group['message']
        shown.update(can_clear=True, can_edit=count == 1)
    elif kind == 'position':
        shown['title'] = _('Unit {unit} in rack {rack} is already occupied').format(
            unit=value, rack=group['scope'][0])
        if details.get('occupant'):
            shown['text'] = rows + ' ' + _('It is occupied by device {name}.').format(name=details['occupant'])
    elif kind == 'several':
        shown['title'] = _('Multiple objects in NetBox match {value}').format(value=value)
        shown['text'] = rows + ' ' + _('Add a column that identifies the correct object, for example the site.')
    elif kind == 'remark':
        shown['title'] = ngettext('{field} contains other text in {count} row',
                                  '{field} contains other text in {count} rows', count).format(field=label, count=count)
        texts = details.get('texts', [])
        shown['text'] = _('For example: {texts}.').format(texts=', '.join(f'"{text[:60]}"' for text in texts[:4]))
        shown.update(is_remark=True, can_edit=count == 1, can_skip=False, has_comments='comments' in import_type.fields,
                     can_keep=group['field'] in ('serial', 'asset_tag', *values.PLACES),
                     is_name=group['field'] in values.PLACES)
    elif kind == 'rack_location':
        shown['title'] = ngettext('{count} row has a rack that is not in its location',
                                  '{count} rows have a rack that is not in their location', count).format(count=count)
        shown['text'] = _('NetBox requires a device and its rack to have the same location. For example, rack {rack} '
                          'has {place} in NetBox, and the file has location {location}.').format(
            rack=details.get('rack'), location=details.get('location'),
            place=_('location {name}').format(name=details['place']) if details.get('place') else _('no location'))
        shown.update(is_rack_location=True, can_edit=count == 1, can_skip=False)
    elif kind == 'date_order':
        shown['title'] = _('The date format in {field} is ambiguous').format(field=label)
        shown['text'] = rows + ' ' + _('For example, 03/04/2026 can mean April 3 or March 4.')
        shown.update(is_order=True, can_edit=False, can_skip=False)
    elif kind == 'long':
        shown['title'] = _('The description is too long')
        shown['text'] = rows + ' ' + _('NetBox accepts up to 200 characters.')
        shown.update(is_long=True, can_edit=count == 1, can_skip=False, has_comments='comments' in import_type.fields)
    elif kind == 'lifecycle':
        shown['title'] = _('{field} has different values for device type {name}').format(
            field=label, name=' '.join(filter(None, group['scope'])))
        listed = [ngettext('{value} ({count} row)', '{value} ({count} rows)', number).format(
            value=text[:60], count=number) for text, number in details['values']]
        shown['text'] = _(
            'All devices of a type share the same hardware lifecycle. Values in the file: {values}.').format(
            values=', '.join(listed[:MAX_VALUES]) + (' …' if len(listed) > MAX_VALUES else ''))
        shown.update(lifecycle_values=[text for text, _number in details['values'][:MAX_VALUES]], can_blank=True,
                     can_skip=False)
    elif label and kind != 'permission':
        shown['title'] = f'{label}: {group["message"]}'
        shown['can_blank'] = kind == 'value' and info.kind in ('date', 'dns') and not info.required
    return shown
