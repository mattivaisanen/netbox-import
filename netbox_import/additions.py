"""
Objects that a file needs and NetBox does not have: sites, roles, device types.

They are described in Check Rows and saved together with the import. The form
is NetBox's import form for that type. What is seldom needed is under
"Additional fields". An object that the new one refers to, such as the group of
an owner, can be added by its name in the same form.
"""
from contextlib import contextmanager
from dataclasses import replace

import yaml
from django.core.exceptions import FieldDoesNotExist, PermissionDenied, ValidationError
from django.db.models import Q
from django.utils.text import slugify
from django.utils.translation import gettext as _

from dcim.models import ModuleBayType
from netbox.choices import ColorChoices
from utilities.exceptions import AbortRequest
from utilities.forms.utils import restrict_form_fields

from . import inputs
from .access import error_text, may, require
from .import_types import SCOPES, addable_type, related_labels
from .known import current
from .library import get_library
from .rowdata import add_slug, steady_clean

#: Needed so often that they are asked for together with the required fields.
EXTRA_FIELDS = {
    'dcim.devicetype': ('u_height',), 'dcim.rack': ('location', 'u_height'), 'dcim.devicerole': ('color',),
    'dcim.platform': ('manufacturer',), 'dcim.site': ('region', 'tenant'), 'virtualization.cluster': ('site',),
}
#: The same for every type that has them.
COMMON_FIELDS = ('group', 'parent', 'description')
#: Not asked for: they need objects that do not exist yet, or another field asks the same in a simpler way.
LEFT_OUT = {
    'dcim.devicebay': ('installed_device',),  # the device of the row
    'dcim.device': ('parent', 'device_bay'),
    'virtualization.cluster': ('scope_type', 'scope_name', 'scope_id'),  # see "site"
    'extras.configtemplate': ('data_source', 'data_file', 'auto_sync_enabled'),
}
#: A form with this many fields or less shows all of them at once.
FEW_FIELDS = 6
#: Different for every object, so they are not asked for when many are added together.
OWN_FIELDS = ('slug', 'serial', 'asset_tag', 'facility', 'facility_id', 'part_number')
#: What an object can belong to. The form that adds an object by its name has the answer already.
BELONGS_TO = ('site', 'manufacturer')
#: Needs more than a name to be of use, so it is only added in a form of its own.
NOT_BY_NAME = ('dcim.devicetype',)


def is_addable(model):
    """Whether objects of this type can be added here by a user with the permission."""
    return addable_type(model._meta.label_lower) is not None


def can_add(user, model):
    """Whether this user can add objects of this type here."""
    return is_addable(model) and may(user, model(), 'add')


def key_field(import_type):
    """The field with the name of an object."""
    return 'model' if 'model' in import_type.fields and 'name' not in import_type.fields else 'name'


def all_fields(model):
    """([Field] of the Add form, [Field] under "Additional fields")."""
    import_type = addable_type(model._meta.label_lower)
    extra = (*EXTRA_FIELDS.get(import_type.label, ()), *COMMON_FIELDS)
    left_out = LEFT_OUT.get(import_type.label, ())
    shown, more, slug = [], [], []
    for name, info in import_type.fields.items():
        # Tags as text belong to a form that would create new tags without asking for the permission.
        if not info.is_value or not info.native or name in left_out or (name == 'tags' and info.kind != 'objects'):
            continue
        if name == 'slug':
            slug = [replace(info, required=False)]  # made from the name
        elif name == key_field(import_type):
            shown.insert(0, replace(info, required=True))
        else:
            (shown if info.required or name in extra else more).append(info)
    more += slug
    return (shown + more, []) if len(shown) + len(more) <= FEW_FIELDS else (shown, more)


def shared_fields(model, scope):
    """[Field] that many new objects can have in common. `scope`: fields that the file has a value for."""
    shown, more = all_fields(model)
    key = key_field(addable_type(model._meta.label_lower))
    return [replace(info, required=False) for info in (*shown, *more)
            if info.name not in (key, *OWN_FIELDS, *scope)]


def initial(info, model, value, record):
    """What the Add form has in a field before anything is entered: from the row, or NetBox's own default."""
    if info.name in ('name', 'model'):
        return value
    if info.name in record:
        return record[info.name]
    if info.name == 'device' and record.get('parent'):
        return record['parent']  # a device bay belongs to the parent device of the row
    if info.kind == 'choice' and info.name == 'status':
        return 'active'
    if info.name == 'color':
        return ColorChoices.COLOR_GREY
    if hasattr(model, info.name) and info.kind in ('choice', 'integer', 'decimal', 'boolean'):
        default = model._meta.get_field(info.name).get_default()
        if info.kind == 'boolean':
            return 'true' if default else 'false'
        return '' if default is None else str(default)
    return ''


def complete_data(model, value, record):
    """The data for a new object when nothing has to be asked, or None."""
    data = {}
    for info in all_fields(model)[0]:  # everything that is required is among the first
        text = initial(info, model, value, record)
        if info.required and not text:
            return None
        if text:
            data[info.name] = text
    return data


def data_by_name(model, name, form):
    """
    The data for a new object that another new one refers to, or None when a name
    is not enough. A location needs the site that `form` ({field: text}) has.
    """
    required = {info.name for info in all_fields(model)[0] if info.required}
    data = complete_data(model, name, {field: form[field] for field in BELONGS_TO if form.get(field)})
    return {field: text for field, text in data.items() if field in required or field not in BELONGS_TO} \
        if data else None


def can_add_by_name(user, model, fields=BELONGS_TO):
    """Whether this user can add such an object by its name, in a form with these fields."""
    return model._meta.label_lower not in NOT_BY_NAME and can_add(user, model) and \
        data_by_name(model, 'x', dict.fromkeys(fields, 'x')) is not None


def read_form(post, model):
    """({field: text}, {field: name}) from the Add form: its values, and the names of new objects among them."""
    data, new = {}, {}
    for info in (field for fields in all_fields(model) for field in fields):
        name = f'data-{info.name}'
        text = ','.join(post.getlist(name)) if info.kind == 'objects' else inputs.read(post, name)
        if text := text.strip().replace('\r\n', '\n'):
            data[info.name] = text
            if post.get(name) == inputs.NEW:
                new[info.name] = text
    return data, new


def reference(info, data):
    """The text by which a field finds the object with this data: its name, or the slug of a tag."""
    name = data.get('name') or data.get('model') or ''
    if info.lookup == 'slug':
        return data.get('slug') or slugify(name)
    return data.get(info.lookup) or name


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
    if record.get('site') and 'scope_name' in import_type.fields:
        # NetBox's form has a field for the site of a cluster, but does not save it.
        record.update(scope_type='dcim.site', scope_name=record['site'])
    form = view.model_form(data=record)
    if 'tags' in form.fields:
        form.fields['tags'].required = False  # NetBox's form for config templates requires a tag by mistake
    restrict_form_fields(form, request.user)
    steady_clean(form)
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


def create(all_fixes, request, import_type=None, built=None, sites=(), added=None):
    """
    Save the additions among these fixes, in the order they were made. With
    `built` (the rows of an import of `import_type`), only those that a row uses, and
    those among `sites`, the names of the sites of new prefixes. A failure is left to the
    rows: they still miss the object and say so. The new objects are appended to
    the list `added`.
    """
    from django.db import transaction

    wanted = [fix for fix in all_fixes if fix['kind'] == 'add']
    if built is not None:
        wanted = used_by(wanted, import_type, built, sites)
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


def name_of(fix):
    """The name of the new object, as the rows refer to it."""
    return fix['to'][fix['field']]


def target(fix, info):
    """{field: text} that gives a row the new object in this field. It may have been added for another field."""
    return dict(fix['to']) if fix['field'] == info.name else {info.name: name_of(fix)}


def planned(import_, info, group):
    """The additions of this import that the rows of a group could use."""
    if info.model is None:
        return []
    label = info.model._meta.label_lower
    # A new location or rack belongs to one site. A device type brings its manufacturer along.
    return [fix for fix in import_.fixes if fix['kind'] == 'add' and fix['type'] == label
            and (info.name == 'device_type' or _scope(fix, info) == list(group['scope']))]


def _scope(fix, info):
    """The values of the fields that the new object is searched within. See SCOPES."""
    if not fix.get('nested') and fix['field'] == info.name:
        return list(fix['scope'])
    return [fix['data'].get(name, '') for name in SCOPES.get(info.name, ())]


def planned_options(import_, info, group):
    return [(f'new:{fix["id"]}', _('{name} (new)').format(
        name=' '.join(filter(None, [fix['to'].get('manufacturer') if info.name == 'device_type' else '',
                                    fix['data'].get('name') or name_of(fix)]))))
            for fix in planned(import_, info, group)]


def planned_names(all_fixes, info):
    """[(text, label)] of the new objects that another new object can refer to."""
    label = info.model._meta.label_lower
    return [(name_of(fix), _('{name} (new)').format(name=fix['data'].get('name') or name_of(fix)))
            for fix in all_fixes if fix['kind'] == 'add' and fix['type'] == label]


def used_by(wanted, import_type, built, sites=()):
    """The additions that these rows need, directly or through another addition."""
    labels = {name: info.model._meta.label_lower for name, info in import_type.fields.items()
              if info.model is not None}
    needed = {('dcim.site', name) for name in sites}
    for data in built:
        needed |= _references(labels, data.record)
    used = []
    for fix in reversed(wanted):
        if not needed.isdisjoint(((fix['type'], name_of(fix)), ('', name_of(fix)))):
            used.append(fix)
            needed |= _references(related_labels(fix['type']), fix['data'])
    return used[::-1]


def _references(labels, record):
    """{(type, text)} of the objects that these values refer to. Tags are several in one text."""
    # Which type a custom field refers to can change while NetBox runs, so `labels` may not have it.
    return {(labels.get(name, ''), item) for name, text in record.items() if name in labels or name.startswith('cf_')
            for item in (text, *text.split(','))}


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
