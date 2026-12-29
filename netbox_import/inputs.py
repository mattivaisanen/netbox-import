"""Form inputs for any NetBox field, as the pages of an import show them."""
from django.utils.translation import gettext as _

from dcim.models import DeviceType

#: More options than this make a list too slow; a text input takes its place.
MAX_OPTIONS = 2000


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
          error=''):
    """What inc/input.html needs to show one field."""
    options = options_for(info, user, scope, by_pk)
    value = '' if value is None else str(value)
    if options is not None:
        options = [*extra, *options]
        if value and value not in {key for key, _label in options}:
            # Keep what the file says visible until something else is selected.
            options.insert(0, (value, _('{value} (not in NetBox)').format(value=value)))
        # Tree models list the same name in several places; the form needs each only once.
        options = list({key: (key, text) for key, text in options}.values())
    return {
        'name': name, 'id': f'id_{name}', 'label': label or info.label, 'value': value, 'options': options,
        'required': required, 'help_text': help_text, 'is_long': info.name == 'comments',
        'is_number': info.kind == 'integer', 'error': error,
    }
