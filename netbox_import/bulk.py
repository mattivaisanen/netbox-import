"""
Many problems, few clicks: suggestions that are confirmed together, and long
lists of missing objects that are added together.
"""
import re

from django.utils.text import capfirst
from django.utils.translation import gettext as _
from django.utils.translation import ngettext

from dcim.models import DeviceType

from . import additions, words
from .groups import is_same_type
from .library import get_library

#: From this many missing objects of one type, they are shown as one problem. Buildings have many rooms and
#: racks. A few unknown roles are more often other names for roles that exist, so those are shown one by one.
MANY_MISSING = {'location': 6, 'rack': 6}
MANY_MISSING_OTHERS = 20
#: Names listed for them at first.
EXAMPLES = 8


def split(groups, import_type, user):
    """
    (groups with a suggestion, device types that are in the library, {field:
    groups of missing objects}, the others). All but the last are empty when
    there are too few to be worth a list.
    """
    suggested = [group for group in groups if group['suggestions'] and group['kind'] in ('missing', 'choice', 'value')
                 and not _is_other_object(group)]
    if len(suggested) < 2:
        suggested = []
    taken = {group['key'] for group in suggested}
    in_library = [group for group in groups if group['details'].get('library') and group['key'] not in taken]
    if len(in_library) < 2 or not additions.can_add(user, DeviceType):
        in_library = []
    taken |= {group['key'] for group in in_library}
    missing = {}
    for group in groups:
        info = import_type.fields.get(group['field'])
        if group['key'] not in taken and group['kind'] == 'missing' and info is not None and info.model is not None:
            missing.setdefault(group['field'], []).append(group)
    missing = {
        field: found for field, found in missing.items() if len(found) >= MANY_MISSING.get(field, MANY_MISSING_OTHERS)
        and additions.can_add(user, import_type.fields[field].model)
        and all(new_object(import_type.fields[field], group) for group in found)
    }
    taken |= {group['key'] for found in missing.values() for group in found}
    return suggested, in_library, missing, [group for group in groups if group['key'] not in taken]


def _is_other_object(group):
    """
    True when the suggestion is probably something else. "Switch 48" and
    "Switch 24" look alike but are different things, so that suggestion is
    confirmed on its own. For a device type, one letter is enough.
    """
    if group['kind'] == 'missing' and group['field'] == 'device_type':
        return not is_same_type(group)
    if 'address' in group['suggestions'][0]:
        return not group['suggestions'][0]['is_certain']
    value = group['details'].get('current') or group['value']
    return group['kind'] == 'missing' and \
        re.findall(r'\d+', value) != re.findall(r'\d+', group['suggestions'][0]['label'])


def new_object(info, group):
    """The data for the missing object of this group, or None when something has to be asked."""
    value = group['details'].get('current') or group['value']
    return additions.complete_data(info.model, value, group['details'].get('record') or {})


def suggestions_title(count):
    return ngettext('{count} value has a suggested correction', '{count} values have a suggested correction',
                    count).format(count=count)


def describe_suggestion(group, import_type):
    """A line in the list of suggestions: what the file says, and what it becomes."""
    info = import_type.fields[group['field']]
    value, new = group['details'].get('current') or group['value'], group['suggestions'][0]['label']
    if group['field'] == 'device_type':
        # The same model can exist with another manufacturer, which is then what changes.
        maker = (group['details'].get('record') or {}).get('manufacturer')
        value, new = f'{maker} {value}' if maker else value, f'{group["suggestions"][0]["to"]["manufacturer"]} {new}'
    return {'key': group['key'], 'label': info.label, 'value': value, 'new': new, 'rows': group['rows'],
            'address': group['suggestions'][0].get('address', ''),
            'scope': ', '.join(filter(None, group['scope'])) if group['field'] != 'device_type' else ''}


def library_title(count):
    return _('{count} device types do not exist, but are in the device type library').format(count=count)


def describe_in_library(group):
    """A line in the list of new device types: what the file says, and what the library has."""
    entry = get_library().by_slug.get(group['details']['library']['slug'])
    maker = (group['details'].get('record') or {}).get('manufacturer')
    value = group['details'].get('current') or group['value']
    return {'key': group['key'], 'value': f'{maker} {value}' if maker else value,
            'name': group['details']['library']['name'], 'entry': entry, 'rows': group['rows']}


def describe_missing(field, groups, import_type):
    """Many missing objects of one type as one problem."""
    info = import_type.fields[field]
    meta = info.model._meta
    names = list(dict.fromkeys(group['details'].get('current') or group['value'] for group in groups))
    rows = sum(group['rows'] for group in groups)
    text = ngettext('{count} row.', '{count} rows.', rows).format(count=rows) + ' '
    text += _('For example: {names}.').format(names=', '.join(names[:EXAMPLES]))
    return {
        'field': field, 'count': len(distinct(groups)), 'type': str(meta.verbose_name_plural),
        # A device type is better searched in the library, one by one.
        'has_details': field != 'device_type',
        'add_label': str(meta.verbose_name_plural).title(), 'text': text, 'can_blank': not info.required,
        'title': _('{count} {type} do not exist').format(count=len(distinct(groups)), type=meta.verbose_name_plural),
        'names': [(', '.join(filter(None, group['scope'])), group['details'].get('current') or group['value'],
                   group['rows'], group['key']) for group in groups],
        'name': capfirst(str(meta.verbose_name)),
    }


def distinct(groups):
    """{(scope, simplified name): groups}: "Room 1" and "room 1" are one new object."""
    found = {}
    for group in groups:
        name = group['details'].get('current') or group['value']
        found.setdefault((tuple(group['scope']), words.simplify(name) or name), []).append(group)
    return found


def bundles(fixes):
    """The fixes for the page, newest first. Those made with one click are one entry with a list inside."""
    shown = {}
    for fix in fixes:
        if name := fix.get('bundle'):
            entry = shown.setdefault(name, {'id': name, 'text': fix['bundle_text'], 'fixes': []})
            entry['fixes'].append(fix)
        else:
            shown[fix['id']] = fix
    return list(reversed(shown.values()))
