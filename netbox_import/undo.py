"""
Undoing an import, from NetBox's own change log.

Everything an import writes has its request ID in the change log. Undo goes
through those entries, newest first: added objects are deleted and changed
ones get their earlier values. It happens completely or not at all, and never
when somebody has changed one of the objects since.

NetBox does not log owners, so the import itself remembers those that it added.
"""
import json

from django.apps import apps
from django.contrib.contenttypes.models import ContentType
from django.core.serializers.json import DjangoJSONEncoder
from django.db import transaction
from django.db.models.deletion import Collector, ProtectedError
from django.utils.translation import gettext as _
from rq.timeouts import JobTimeoutException

from core.choices import ObjectChangeActionChoices as Action
from core.models import ObjectChange
from utilities.serialization import deserialize_object, serialize_object

from . import approvals
from .access import error_text, may, require
from .choices import ImportStatusChoices, RowStateChoices
from .known import counter_names
from .models import Import
from .progress import set_progress

#: Rows that belong to an object and are not anybody's work.
NOT_WORK = {'extras.taggeditem', 'extras.cachedvalue', 'extras.bookmark', 'extras.subscription', 'extras.notification'}


class UndoError(Exception):
    """Nothing was undone. The message is for the user."""


def request_ids(import_):
    return [item['request'] for item in import_.request_ids]


def unlogged(objects):
    """What to remember of the new objects that NetBox keeps no change log for."""
    return [{'type': obj._meta.label_lower, 'id': obj.pk, 'data': _plain(serialize_object(obj))}
            for obj in objects if not hasattr(obj, 'to_objectchange')]


def _plain(data):
    """The data as it is after it was stored as JSON."""
    return json.loads(json.dumps(data, cls=DjangoJSONEncoder))


def added_without_log(import_):
    """[(object, its data after the import)] of those that still exist, newest first."""
    found = []
    for item in reversed([item for entry in import_.request_ids for item in entry.get('unlogged', ())]):
        if obj := apps.get_model(item['type']).objects.filter(pk=item['id']).first():
            found.append((obj, item['data']))
    return found


def changes_of(import_):
    """Change log entries of everything the import wrote, newest first."""
    return ObjectChange.objects.filter(request_id__in=request_ids(import_)).exclude(
        changed_object_type__app_label='netbox_change_approval',
    ).select_related('changed_object_type').order_by('-time', '-pk')


def _names(items):
    items = sorted(set(items))
    text = ', '.join(items[:10])
    return text if len(items) <= 10 else _('{names} and {count} more').format(names=text, count=len(items) - 10)


def has_effect(import_):
    """False when nothing is left of what the import wrote, because none of it was approved."""
    if not import_.has_written or not approvals.has_removed(import_) or added_without_log(import_):
        return import_.has_written
    found = {}
    for kind, pk in changes_of(import_).order_by().values_list('changed_object_type', 'changed_object_id').distinct():
        found.setdefault(kind, []).append(pk)
    return any(ContentType.objects.get_for_id(kind).model_class().objects.filter(pk__in=numbers).exists()
               for kind, numbers in found.items())


def _changed_since(import_, changes):
    """Names of the objects that something else changed after the import."""
    objects = {(change.changed_object_type_id, change.changed_object_id) for change in changes}
    later = ObjectChange.objects.filter(
        time__gt=min(change.time for change in changes),
        changed_object_type_id__in={kind for kind, _pk in objects},
        changed_object_id__in={pk for _kind, pk in objects},
    ).exclude(request_id__in=request_ids(import_))
    # A new object that was not approved is gone already, so there is nothing of it to protect.
    removed = {(change.changed_object_type_id, change.changed_object_id) for change in changes
               if change.action == Action.ACTION_CREATE} if approvals.has_removed(import_) else set()
    last = {}
    for change in changes:  # newest first
        last.setdefault((change.changed_object_type_id, change.changed_object_id), change)
    found = []
    for key in {(change.changed_object_type_id, change.changed_object_id) for change in later} & objects:
        change = last[key]
        obj = change.changed_object_type.model_class().objects.filter(pk=key[1]).first()
        if obj is None and key in removed:
            continue
        # A later change that was taken back is no reason to refuse.
        if obj is None or not _same_data(obj.serialize_object(), change.postchange_data, counter_names(type(obj))):
            found.append(change.object_repr)
    return found


def _same_data(now, then, ignored=()):
    """Compare two serialized objects. A number may be written as 40 in one and as 40.0 in the other."""
    def plain(value):
        try:
            return float(value) if isinstance(value, str) else value
        except ValueError:
            return value

    then = then or {}
    names = {*now, *then} - {'last_updated', 'created', *ignored}
    return all(plain(now.get(name)) == plain(then.get(name)) for name in names)


def _also_deleted(obj, own):
    """Objects outside the import that deleting `obj` would delete or change."""
    collector = Collector(using=obj._state.db or 'default')
    collector.collect([obj])
    found = []

    def look(instance):
        meta = instance._meta
        if meta.auto_created or meta.label_lower in NOT_WORK:
            return
        if (ContentType.objects.get_for_model(instance).pk, instance.pk) not in own:
            found.append(f'{meta.verbose_name} {instance}')

    for instances in collector.data.values():
        for instance in instances:
            look(instance)
    for queryset in collector.fast_deletes:
        for instance in queryset[:50]:
            look(instance)
    for batches in collector.field_updates.values():
        for batch in batches:
            for instance in list(batch)[:50]:
                look(instance)
    return found


def _undo_one(change, user, created):
    model = change.changed_object_type.model_class()
    key = (change.changed_object_type_id, change.changed_object_id)
    obj = model.objects.filter(pk=change.changed_object_id).first()
    if change.action == Action.ACTION_CREATE:
        if obj is None:
            return  # gone together with the object it belonged to
        require(user, obj, 'delete')
        if others := _also_deleted(obj, created):
            raise UndoError(_('{name} is now used by other objects: {others}. Remove or reassign them first.').format(
                name=change.object_repr, others=_names(others)))
        obj.snapshot()
        obj.delete()
        return
    if key in created or obj is None or not change.prechange_data:
        return  # an added object is deleted anyway
    require(user, obj, 'change')
    earlier = deserialize_object(model, change.prechange_data, pk=change.changed_object_id)
    earlier.object._state.adding = False
    earlier.object._state.db = obj._state.db
    earlier.object._prechange_snapshot = obj.serialize_object()
    for name in counter_names(model):
        setattr(earlier.object, name, getattr(obj, name))
    earlier.object.full_clean()
    earlier.save()
    if not may(user, model.objects.get(pk=obj.pk), 'change'):
        require(user, obj, 'change')


def _delete_unlogged(obj, user):
    """Delete an added object, after everything of the import that used it."""
    require(user, obj, 'delete')
    try:
        with transaction.atomic():
            obj.delete()
    except ProtectedError as exc:
        names = _names(f'{item._meta.verbose_name} {item}' for item in exc.protected_objects)
        raise UndoError(_('{name} is now used by other objects: {others}. Remove or reassign them first.').format(
            name=obj, others=names)) from exc


def undo(import_, user):
    """Undo everything. Raises UndoError and changes nothing when that is not possible."""
    with transaction.atomic():
        import_ = Import.objects.select_for_update().get(pk=import_.pk)
        if not import_.has_written:
            raise UndoError(_('There is nothing to undo.'))
        if approvals.open_batches([item['batch'] for item in import_.request_ids]):
            raise UndoError(_(
                'Some changes from this import are waiting for approval. Approve, reject or withdraw them first.'))
        changes = list(changes_of(import_))
        if not changes:
            raise UndoError(_('The changes from this import are no longer in the change log and cannot be undone.'))
        if approvals.revised_objects(import_):
            raise UndoError(_(
                'Some new objects from this import were revised in their change request. They are not part of the '
                'import anymore, so it cannot be undone. Delete the objects in NetBox instead.'))
        others = added_without_log(import_)
        edited = _changed_since(import_, changes) + [
            str(obj) for obj, data in others if _plain(serialize_object(obj)) != data]
        if edited:
            raise UndoError(_(
                'These objects have been changed since the import: {names}. Undoing the import would overwrite those '
                'changes.').format(names=_names(edited)))
        created = {(change.changed_object_type_id, change.changed_object_id) for change in changes
                   if change.action == Action.ACTION_CREATE}
        for count, change in enumerate(changes):
            if count % 20 == 0:
                set_progress(import_, count, len(changes))
            try:
                _undo_one(change, user, created)
            except (UndoError, JobTimeoutException):
                raise
            except Exception as exc:  # any failure must end the whole undo
                raise UndoError(f'{change.object_repr}: {error_text(exc)}') from exc
        for obj, _data in others:
            try:
                _delete_unlogged(obj, user)
            except (UndoError, JobTimeoutException):
                raise
            except Exception as exc:  # any failure must end the whole undo
                raise UndoError(f'{obj}: {error_text(exc)}') from exc
        # A rejection is final, also after an undo.
        import_.rows.filter(state__in=RowStateChoices.DONE).exclude(state=RowStateChoices.REJECTED).update(
            state=RowStateChoices.UNCHECKED, object_id=None, requests=[])
        import_.status = ImportStatusChoices.UNDONE
        import_.request_ids = []
        import_.is_checked = False
        import_.error = ''
        import_.save(update_fields=['status', 'request_ids', 'is_checked', 'error'])
