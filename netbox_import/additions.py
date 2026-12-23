"""
Objects that a file needs and NetBox does not have: sites, roles, device types.

They are described in Check Rows and saved together with the import. The form
is NetBox's import form for that type, cut down to what must be answered.
"""
import yaml
from django.core.exceptions import FieldDoesNotExist, ValidationError
from django.utils.translation import gettext as _

from utilities.exceptions import AbortRequest
from utilities.forms.utils import restrict_form_fields

from .access import may, require
from .import_types import get_type
from .rowdata import add_slug

#: Asked for in addition to the required fields.
EXTRA_FIELDS = {'dcim.devicetype': ('u_height',), 'dcim.rack': ('u_height',), 'dcim.devicerole': ('color',)}
#: Filled in without asking.
QUIET_FIELDS = ('slug',)


def can_add(user, model):
    """Whether this user can add objects of this type here."""
    return get_type(model._meta.label_lower) is not None and may(user, model(), 'add')


def form_fields(model):
    """[Field] that the Add form asks for."""
    import_type = get_type(model._meta.label_lower)
    extra = EXTRA_FIELDS.get(import_type.label, ())
    return [info for name, info in import_type.fields.items()
            if name not in QUIET_FIELDS and (info.required or name in extra)]


def read_definition(text):
    """The dictionary in a device type definition (YAML). Raises ValidationError."""
    try:
        data = yaml.safe_load(text)
    except (yaml.YAMLError, RecursionError) as exc:
        raise ValidationError(_('The definition is not valid YAML: {error}').format(error=str(exc)[:200])) from exc
    if not isinstance(data, dict) or not data.get('model') or not data.get('manufacturer'):
        raise ValidationError(_('The definition must have at least a manufacturer and a model.'))
    return data


def _create_one(fix, request):
    """Save one object. Raises ValidationError with everything that is wrong."""
    import_type = get_type(fix['type'])
    record = dict(fix['data'])
    if fix.get('yaml'):
        # The definition says everything about the device type, also its components.
        record.update(read_definition(fix['yaml']))
    view = import_type.view_class()
    require(request.user, import_type.model(), 'add')
    add_slug(record, import_type.fields)
    for name, info in import_type.fields.items():
        if info.kind == 'boolean' and name not in record and not name.startswith('cf_'):
            try:
                record[name] = 'true' if import_type.model._meta.get_field(name).default is True else ''
            except FieldDoesNotExist:
                pass  # only part of the form
    form = view.model_form(data=record)
    restrict_form_fields(form, request.user)
    if not form.is_valid():
        raise ValidationError([
            f'{import_type.fields[name].label if name in import_type.fields else ""}: {message}'.lstrip(': ')
            for name, messages in form.errors.items() for message in messages
        ])
    # Also saves the components of a device type (NetBox's own code for its import page).
    obj = view._save_object(form, request, 1)
    require(request.user, obj, 'add')
    return obj


def create(all_fixes, request, built=None):
    """
    Save the additions among these fixes, in the order they were made. With
    `built` (the rows of an import), only those that a row uses. A failure is
    left to the rows: they still miss the object and say so.
    """
    from django.db import transaction

    wanted = [fix for fix in all_fixes if fix['kind'] == 'add']
    if built is not None:
        wanted = used_by(wanted, built)
    failed = {}
    for fix in wanted:
        try:
            with transaction.atomic():
                _create_one(fix, request)
        except (ValidationError, AbortRequest) as exc:
            failed[fix['id']] = str(exc)
    return failed


def used_by(wanted, built):
    """The additions that these rows need, directly or through another addition."""
    values = {(name, text) for data in built for name, text in data.record.items()}
    used = []
    for fix in reversed(wanted):
        if any(item in values for item in fix['to'].items()):
            used.append(fix)
            values |= set(fix['data'].items())
    return used[::-1]


def try_out(all_fixes, fix, request):
    """Save an addition and roll it back again. Raises ValidationError when it would fail."""
    from django.db import transaction

    from netbox.context import events_queue

    queue = events_queue.get()
    before = dict(queue or {})
    try:
        with transaction.atomic():
            create(all_fixes, request)
            _create_one(fix, request)
            raise _Undo()
    except _Undo:
        pass
    finally:
        if queue is not None:
            queue.clear()
            queue.update(before)


class _Undo(Exception):
    pass
