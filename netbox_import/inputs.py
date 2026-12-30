"""Form inputs for any NetBox field, as the pages of an import show them."""
from dataclasses import replace

from django.utils.translation import gettext as _

from dcim.models import DeviceType

#: More options than this make a list too slow; a text input takes its place.
MAX_OPTIONS = 2000
#: Selected in place of an object to enter the name of a new one. The name is sent as "<field>-new".
NEW = '+new'


def read(post, name):
    """The text that was selected or entered in a field, also when it is the name of a new object."""
    text = post.get(name, '')
    return post.get(f'{name}-new', '') if text == NEW else text


def options_for(info, user, scope=None, by_pk=False, limit=MAX_OPTIONS):
    """
    [(value, label)] for a field with a fixed set of values, or None. Related
    objects are limited to those the user may view, and to those within
    `scope` ({field: name}), such as the racks of one site.
    """
    if info.kind == 'choice':
        return list(info.choices)
    if info.kind == 'boolean':
        return [('true', _('Yes')), ('false', _('No'))]
    if info.kind != 'object' or info.model is None:
        return None
    queryset = info.form_field.queryset.all()
    if hasattr(queryset, 'restrict'):
        queryset = queryset.restrict(user, 'view')
    fields = {field.name for field in info.model._meta.get_fields()}
    for name, text in (scope or {}).items():
        if text and name in fields and name in ('site', 'manufacturer', 'device', 'virtual_machine'):
            queryset = queryset.filter(**{f'{name}__name': text})
    if info.model is DeviceType:
        queryset = queryset.select_related('manufacturer')
    objects = list(queryset[:limit + 1])
    if len(objects) > limit:
        return None
    return [(str(obj.pk if by_pk else getattr(obj, info.lookup)),
             f'{obj.manufacturer} {obj}' if by_pk and info.model is DeviceType else str(obj)) for obj in objects]


def build(info, name, value, user, scope=None, required=False, label=None, by_pk=False, help_text='', extra=(),
          error='', can_add=False, new_name='', is_multiple=False):
    """
    What inc/input.html needs to show one field. With `can_add`, a new object can
    be entered by its name, and `new_name` is what was entered before. With
    `is_multiple`, a field for several objects is a list instead of a text.
    """
    value = '' if value is None else str(value)
    if is_multiple and info.kind == 'objects':
        return _build_multiple(info, name, value, user, required, label, help_text, error)
    options = options_for(info, user, scope, by_pk)
    can_add = can_add and options is not None and info.model is not None
    if options is not None:
        if can_add:
            # Below "---------", so that it is found in a long list too.
            type_name = info.model._meta.verbose_name
            extra = [*extra, (NEW, _('Add new {type}').format(type=type_name))]
        options = [*extra, *options]
        if value and value != NEW and value not in {key for key, _label in options}:
            # Keep what the file says visible until something else is selected.
            options.insert(0, (value, _('{value} (not in NetBox)').format(value=value)))
        # Tree models list the same name in several places; the form needs each only once.
        options = list({key: (key, text) for key, text in options}.values())
    return {
        'name': name, 'id': f'id_{name}', 'label': label or info.label, 'value': value, 'options': options,
        'required': required, 'help_text': help_text, 'is_long': info.name == 'comments',
        'is_number': info.kind == 'integer', 'error': error,
        'new_label': _('Name of the new {type}').format(type=info.model._meta.verbose_name) if can_add else '',
        'new_name': new_name,
    }


def _build_multiple(info, name, value, user, required, label, help_text, error):
    """A field for several objects. Without a list, their names are entered with commas in between."""
    options = options_for(replace(info, kind='object'), user)
    selected = [text for text in value.split(',') if text]
    if options is not None:
        known = {key for key, _label in options}
        options = [(text, _('{value} (not in NetBox)').format(value=text)) for text in selected if text not in known
                   ] + options
    return {
        'name': name, 'id': f'id_{name}', 'label': label or info.label, 'value': value, 'options': options,
        'required': required, 'help_text': help_text, 'error': error, 'is_multiple': options is not None,
        'selected': selected,
    }
