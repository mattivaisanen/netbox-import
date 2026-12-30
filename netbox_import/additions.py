"""
Objects that a file needs and NetBox does not have: sites, roles, device types.

They are described in Check Rows and saved together with the import. The form
is NetBox's import form for that type, cut down to what must be answered.
"""
from contextlib import contextmanager

import yaml
from django.core.exceptions import FieldDoesNotExist, PermissionDenied, ValidationError
from django.db.models import Q
from django.utils.translation import gettext as _

from dcim.models import ModuleBayType
from netbox.choices import ColorChoices
from utilities.exceptions import AbortRequest
from utilities.forms.utils import restrict_form_fields

from .access import error_text, may, require
from .import_types import addable_type
from .known import current
from .library import get_library
from .rowdata import add_slug

#: Asked for in addition to the required fields.
EXTRA_FIELDS = {'dcim.devicetype': ('u_height',), 'dcim.rack': ('location', 'u_height'), 'dcim.devicerole': ('color',)}
#: Filled in without asking.
QUIET_FIELDS = ('slug',)


def is_addable(model):
    """Whether objects of this type can be added here by a user with the permission."""
    return addable_type(model._meta.label_lower) is not None


def can_add(user, model):
    """Whether this user can add objects of this type here."""
    return is_addable(model) and may(user, model(), 'add')


def form_fields(model):
    """[Field] that the Add form asks for."""
    import_type = addable_type(model._meta.label_lower)
    extra = EXTRA_FIELDS.get(import_type.label, ())
    return [info for name, info in import_type.fields.items()
            if name not in QUIET_FIELDS and (info.required or name in extra)]


def initial(info, model, value, record):
    """What the Add form has in a field before anything is entered: from the row, or NetBox's own default."""
    if info.name in ('name', 'model'):
        return value
    if info.name in record:
        return record[info.name]
    if info.kind == 'choice' and info.name == 'status':
        return 'active'
    if info.name == 'color':
        return ColorChoices.COLOR_GREY
    if hasattr(model, info.name) and info.kind in ('choice', 'integer', 'decimal'):
        default = model._meta.get_field(info.name).get_default()
        return '' if default is None else str(default)
    return ''


def complete_data(model, value, record):
    """The data for a new object when nothing has to be asked, or None."""
    data = {}
    for info in form_fields(model):
        data[info.name] = initial(info, model, value, record)
        if info.required and not data[info.name]:
            return None
    return data


def read_definition(text):
    """The dictionary in a device type definition (YAML). Raises ValidationError."""
    try:
        data = yaml.safe_load(text)
    except (yaml.YAMLError, RecursionError) as exc:
        raise ValidationError(_('The definition is not valid YAML: {error}').format(error=str(exc)[:200])) from exc
    if not isinstance(data, dict) or not data.get('model') or not data.get('manufacturer'):
        raise ValidationError(_('The definition must have at least a manufacturer and a model.'))
    return data


def _leave_out_unknown_bay_types(record):
    """The library names the module bay types that fit a bay. They are optional, and few NetBox servers have them."""
    known = set(ModuleBayType.objects.filter(
        Q(manufacturer=None) | Q(manufacturer__name=record['manufacturer'])).values_list('name', flat=True))
    for bay in record.get('module-bays') or ():
        if 'module_bay_types' in bay:
            bay['module_bay_types'] = [name for name in bay['module_bay_types'] if name in known]


def _create_one(fix, request):
    """Save one object. Raises ValidationError with everything that is wrong."""
    import_type = addable_type(fix['type'])
    record = dict(fix['data'])
    if fix.get('yaml'):
        # The definition says everything about the device type, also its components.
        record.update(read_definition(fix['yaml']))
    elif fix.get('library'):
        definition = get_library().definition(fix['library'])
        if definition is None:
            raise ValidationError(_('The device type library no longer has {name}.').format(name=record['model']))
        # The manufacturer can have another name in NetBox.
        record = {**definition, **record}
        _leave_out_unknown_bay_types(record)
    view = import_type.view_class()
    require(request.user, import_type.model(), 'add')
    add_slug(record, import_type.fields)
    for name, info in import_type.fields.items():
        if name in record or name.startswith('cf_') or info.kind not in ('boolean', 'choice', 'integer', 'decimal'):
            continue
        try:
            field = import_type.model._meta.get_field(name)
        except FieldDoesNotExist:
            continue  # only part of the form
        # NetBox's form does not use its own defaults for some fields, such as the width of a rack.
        if info.kind == 'boolean':
            record[name] = 'true' if field.default is True else ''
        elif field.has_default() and field.default is not None and not callable(field.default):
            record[name] = str(field.default)
    form = view.model_form(data=record)
    restrict_form_fields(form, request.user)
    if known := current():
        known.remember_choices(form)
        known.new(form.instance)
    if not form.is_valid():
        raise ValidationError([
            f'{import_type.fields[name].label if name in import_type.fields else ""}: {message}'.lstrip(': ')
            for name, messages in form.errors.items() for message in messages
        ])
    # Also saves the components of a device type (NetBox's own code for its import page).
    obj = view._save_object(form, request, 1)
    require(request.user, obj, 'add')
    return obj


def create(all_fixes, request, built=None, sites=(), added=None):
    """
    Save the additions among these fixes, in the order they were made. With
    `built` (the rows of an import), only those that a row uses, and those among
    `sites`, the names of the sites of new prefixes. A failure is left to the
    rows: they still miss the object and say so. The new objects are appended to
    the list `added`.
    """
    from django.db import transaction

    wanted = [fix for fix in all_fixes if fix['kind'] == 'add']
    if built is not None:
        wanted = used_by(wanted, built, sites)
    failed = {}
    for fix in wanted:
        try:
            with transaction.atomic():
                obj = _create_one(fix, request)
            if added is not None:
                added.append(obj)
        except (ValidationError, AbortRequest, PermissionDenied) as exc:
            failed[fix['id']] = error_text(exc)
    return failed


def planned(import_, info, group):
    """The additions of this import that the rows of a group could use."""
    if info.model is None:
        return []
    label = info.model._meta.label_lower
    # A new location or rack belongs to one site. A device type brings its manufacturer along.
    return [fix for fix in import_.fixes if fix['kind'] == 'add' and fix['type'] == label
            and (info.name == 'device_type' or list(fix['scope']) == list(group['scope']))]


def planned_options(import_, info, group):
    return [(f'new:{fix["id"]}', _('{name} (new)').format(
        name=' '.join(filter(None, [fix['to'].get('manufacturer') if info.name == 'device_type' else '',
                                    fix['to'][info.name]])))) for fix in planned(import_, info, group)]


def used_by(wanted, built, sites=()):
    """The additions that these rows need, directly or through another addition."""
    values = {(name, text) for data in built for name, text in data.record.items()}
    values |= {('site', name) for name in sites}
    used = []
    for fix in reversed(wanted):
        if (fix['field'], fix['to'][fix['field']]) in values:
            used.append(fix)
            values |= set(fix['data'].items())
    return used[::-1]


def try_out(all_fixes, fix, request):
    """Save an addition and roll it back again. Raises ValidationError when it would fail."""
    with rehearsal():
        create(all_fixes, request)
        _create_one(fix, request)


def try_all(all_fixes, made, request):
    """Try many additions at once. Returns {id: error} of those that would fail."""
    with rehearsal():
        create(all_fixes, request)
        failed = create(made, request)
    return failed


@contextmanager
def rehearsal():
    """Nothing that is saved inside is kept, and no event is sent."""
    from django.db import transaction

    from netbox.context import events_queue

    queue = events_queue.get()
    before = dict(queue or {})
    try:
        with transaction.atomic():
            yield
            raise _Undo()
    except _Undo:
        pass
    finally:
        if queue is not None:
            queue.clear()
            queue.update(before)


class _Undo(Exception):
    pass
