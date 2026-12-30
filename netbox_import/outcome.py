"""What an import has changed in NetBox so far, for the result page."""
from urllib.parse import urlencode

from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import FieldDoesNotExist
from django.urls import reverse

from core.choices import ObjectChangeActionChoices as Action
from dcim.models import Device
from utilities.views import get_viewname
from virtualization.models import VirtualMachine

from . import approvals, undo
from .tables import type_name


def _new_item():
    return {'added': set(), 'changed': set(), 'waiting': set()}


def summarize(import_, user, entries):
    """
    One item for each type: how many objects were added, changed, or wait for
    approval. No object is counted twice. entries: the change log entries that
    this user may view, or None.
    """
    found, lists = {}, {}
    if entries is not None:
        created = set()
        for kind, pk, action in entries.order_by('time').values_list(
                'changed_object_type', 'changed_object_id', 'action'):
            item = found.setdefault(kind, _new_item())
            if action == Action.ACTION_CREATE:
                created.add((kind, pk))
                item['added'].add(pk)
            elif (kind, pk) not in created:
                item['changed'].add(pk)
    # An owner has no change log. Its list opens instead.
    for obj, _data in undo.added_without_log(import_):
        if type(obj).objects.restrict(user, 'view').filter(pk=obj.pk).exists():
            kind = ContentType.objects.get_for_model(obj).pk
            found.setdefault(kind, _new_item())['added'].add(obj.pk)
            lists[kind] = reverse(get_viewname(obj, 'list'))
    _separate_waiting(import_, user, found)

    types = {kind.pk: kind for kind in ContentType.objects.filter(pk__in=found)}
    summary = [{
        'type': types[kind], 'name': type_name(types[kind]),
        **{name: len(numbers) for name, numbers in item.items()},
        'list': f'{lists[kind]}?{urlencode({"id": sorted(item["added"])}, doseq=True)}' if kind in lists else '',
        # A change that waits is not in the change log.
        'is_logged': bool(item['added'] or item['changed'] or item['waiting'] & item['logged']),
    } for kind, item in found.items() if item['added'] or item['changed'] or item['waiting']]
    # The type of the import first, then what came with it.
    summary.sort(key=lambda item: (
        item['type'].pk != import_.object_type_id, -item['added'] - item['waiting'], item['name']))
    return summary


def _separate_waiting(import_, user, found):
    """Move the objects that wait for approval to their own count, and leave out those that were not approved."""
    for item in found.values():
        item['logged'] = item['added'] | item['changed']
    waiting = approvals.waiting_objects(import_)
    _add_parts(waiting, found)
    for kind, numbers in approvals.waiting_objects(import_, user).items():
        found.setdefault(kind, {**_new_item(), 'logged': set()})['waiting'] |= numbers
    for kind, numbers in waiting.items():
        if item := found.get(kind):
            item['waiting'] |= numbers & item['logged']
            item['added'] -= numbers
            item['changed'] -= numbers
    if approvals.has_removed(import_):
        for kind, item in found.items():
            if item['added']:
                model = ContentType.objects.get_for_id(kind).model_class()
                item['added'] &= set(model.objects.filter(pk__in=item['added']).values_list('pk', flat=True))
    for kind, numbers in approvals.revised_objects(import_, user).items():
        found.setdefault(kind, {**_new_item(), 'logged': set()})['added'] |= numbers


def _add_parts(waiting, found):
    """
    The parts of a new device or virtual machine, such as its interfaces and
    their addresses, have no request of their own. They wait together with it.
    """
    owners = {name: waiting.get(ContentType.objects.get_for_model(model).pk)
              for name, model in (('device', Device), ('virtual_machine', VirtualMachine))}
    models = {kind: ContentType.objects.get_for_id(kind).model_class() for kind in found}
    if not any(owners.values()):
        return
    for name, numbers in owners.items():
        for kind, model in models.items():
            if numbers and _has_field(model, name):
                _add(waiting, kind, model.objects.filter(pk__in=found[kind]['added'], **{f'{name}__in': numbers}))
    # After the interfaces are known: what is assigned to them.
    for kind, model in models.items():
        if _has_field(model, 'assigned_object_type'):
            for other, numbers in list(waiting.items()):
                _add(waiting, kind, model.objects.filter(
                    pk__in=found[kind]['added'], assigned_object_type=other, assigned_object_id__in=numbers))


def _add(waiting, kind, queryset):
    if numbers := set(queryset.values_list('pk', flat=True)):
        waiting.setdefault(kind, set()).update(numbers)


def _has_field(model, name):
    try:
        return model._meta.get_field(name).concrete
    except FieldDoesNotExist:
        return False
