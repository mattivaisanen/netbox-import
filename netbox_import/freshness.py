"""
Has NetBox changed since the last check?

The answer comes from the change log, so asking is cheap. Only the types that
an import reads or writes count. Everything else in NetBox can change freely.
"""
from datetime import UTC, datetime

from django.contrib.contenttypes.models import ContentType

from core.choices import ObjectChangeActionChoices
from core.models import ObjectChange
from dcim.models import Interface, MACAddress
from extras.models import CustomField, CustomFieldChoiceSet
from ipam.models import IPAddress, Prefix
from users.models import Owner
from virtualization.models import VMInterface

from .import_types import get_type
from .values import PLACES

#: Read or written without being a field of the row.
ALWAYS = (CustomField, CustomFieldChoiceSet)
FOR_ADDRESSES = (Prefix, IPAddress)
FOR_MANAGEMENT = (Interface, VMInterface, MACAddress)


def _changes(since, models):
    types = ContentType.objects.get_for_models(*models).values()
    return ObjectChange.objects.filter(
        time__gt=datetime.fromtimestamp(since, UTC), changed_object_type__in=[item.pk for item in types])


def _related(import_type):
    """The models that the fields of a row refer to."""
    return {info.model for info in import_type.fields.values() if info.model is not None} - {import_type.model}


def is_outdated(import_):
    """True if something was changed in NetBox that can change the outcome of the last check."""
    import_type = get_type(import_.model._meta.label_lower)
    models = {import_type.model, *_related(import_type), *ALWAYS}
    if import_type.has_management:
        models.update(FOR_ADDRESSES, FOR_MANAGEMENT)
    elif any(info.kind == 'address' for info in import_type.fields.values()):
        models.update(FOR_ADDRESSES)
    return _is_remark_solved(import_, import_type) or _is_owner_solved(import_) or \
        _changes(import_.check_result.get('time', 0), models).exists()


def _is_remark_solved(import_, import_type):
    """True if a version before 0.12.0 took a long name for a remark, such as the name of a site."""
    return any(group['kind'] == 'remark' and group['field'] not in PLACES
               and import_type.fields[group['field']].kind == 'object'
               for group in import_.check_result.get('groups', []) if group['field'] in import_type.fields)


def _is_owner_solved(import_):
    """True if a check would no longer find a problem with an owner. NetBox keeps no change log for owners."""
    names = set()
    for group in import_.check_result.get('groups', []):
        if group['field'] == 'owner':
            if group['kind'] == 'missing':
                names.add(group['details'].get('current') or group['value'])
    # Only owners that the check can see, or else it would start again and again.
    return bool(names) and import_.checked_by is not None and \
        Owner.objects.restrict(import_.checked_by, 'view').filter(name__in=names).exists()


def is_related_changed(import_type, since):
    """
    True if an object that rows refer to was changed or deleted, for example a
    site. Then a row that was good may not be. A new object only helps rows
    with problems, and those are checked every time.
    """
    return _changes(since, _related(import_type)).exclude(action=ObjectChangeActionChoices.ACTION_CREATE).exists()


def changed_objects(import_type, since):
    """IDs of the changed objects of the type that is imported."""
    return set(_changes(since, [import_type.model]).values_list('changed_object_id', flat=True))
