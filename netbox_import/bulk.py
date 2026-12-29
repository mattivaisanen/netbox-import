"""
Many problems, few clicks: suggestions that are confirmed together, and long
lists of missing objects that are added together.
"""
import re

from django.utils.text import capfirst
from django.utils.translation import gettext as _
from django.utils.translation import ngettext

from . import additions, words

#: From this many missing objects of one type, they are shown as one problem. Buildings have many rooms and
#: racks. A few unknown roles are more often other names for roles that exist, so those are shown one by one.
MANY_MISSING = {'location': 6, 'rack': 6}
MANY_MISSING_OTHERS = 20
#: Names listed for them at first.
EXAMPLES = 8


def split(groups, import_type, user):
    """
    (groups with a suggestion, {field: groups of missing objects}, the others).
    The first two are empty when there are too few to be worth a list.
    """
    suggested = [group for group in groups if group['suggestions'] and group['kind'] in ('missing', 'choice', 'value')
                 and not _has_other_number(group)]
    if len(suggested) < 2:
        suggested = []
    taken = {group['key'] for group in suggested}
    missing = {}
    for group in groups:
        info = import_type.fields.get(group['field'])
        if group['key'] not in taken and group['kind'] == 'missing' and info is not None and info.kind == 'object':
            missing.setdefault(group['field'], []).append(group)
    missing = {
        field: found for field, found in missing.items() if len(found) >= MANY_MISSING.get(field, MANY_MISSING_OTHERS)
        and additions.can_add(user, import_type.fields[field].model)
        and all(new_object(import_type.fields[field], group) for group in found)
    }
    taken |= {group['key'] for found in missing.values() for group in found}
    return suggested, missing, [group for group in groups if group['key'] not in taken]


def _has_other_number(group):
    """
    True when the suggestion has another number in its name. "Switch 48" and
    "Switch 24" look alike but are different things, so that suggestion is
    confirmed on its own.
    """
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
            'scope': ', '.join(filter(None, group['scope'])) if group['field'] != 'device_type' else ''}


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
