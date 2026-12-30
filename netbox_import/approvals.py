"""
Working with netbox-change-approval, when it is installed.

Only its public interface is used. All changes of an import share one batch,
so approvers decide them together. New objects are saved and marked as pending
by that plugin. A change to an existing object is stored as a request and the
object stays as it is.
"""
from contextlib import nullcontext

from django.apps import apps
from django.db import transaction
from django.urls import reverse
from django.utils.http import urlencode

from core.choices import ObjectChangeActionChoices
from core.models import ObjectChange

from .choices import RowStateChoices

try:
    from netbox_change_approval import public
except ImportError:
    public = None


#: Remark on a row whose management address can only be set once the change to its device is approved.
LATER = 'after_approval'


def is_active():
    return public is not None and apps.is_installed('netbox_change_approval')


def batch(batch_id):
    """Group the change requests made inside this block."""
    return public.batch(batch_id) if is_active() else nullcontext()


def _requests():
    return apps.get_model('netbox_change_approval', 'ChangeRequest').objects.all()


def last_request(batch_id):
    """The highest request ID in this batch, to notice new ones later."""
    if not is_active():
        return 0
    return _requests().filter(batch_id=batch_id).order_by('-pk').values_list('pk', flat=True).first() or 0


def requests_since(batch_id, after):
    """IDs of the requests in this batch that are newer than `after`."""
    return list(_requests().filter(batch_id=batch_id, pk__gt=after).order_by('pk').values_list('pk', flat=True))


def is_waiting(batch_id, after):
    """True if a request newer than `after` waits for a decision."""
    return is_active() and _requests().filter(
        batch_id=batch_id, pk__gt=after, status__in=public.OPEN_STATUSES).exists()


def open_batches(batch_ids):
    """The batches that still have requests without a decision."""
    if not is_active() or not batch_ids:
        return set()
    return {str(value) for value in _requests().filter(
        batch_id__in=batch_ids, status__in=public.OPEN_STATUSES).values_list('batch_id', flat=True)}


def _requests_of(import_):
    return _requests().filter(batch_id__in=[item['batch'] for item in import_.request_ids])


def has_removed(import_):
    """True if new objects of the import may be gone: not approved, sent back, or saved again in a revision."""
    if not is_active() or not import_.request_ids:
        return False
    known = (public.STATUS_PENDING, public.STATUS_APPLIED)
    return _requests_of(import_).exclude(status__in=known).exists() or bool(_saved_again(import_, known))


def waiting_objects(import_, user=None):
    """
    {content type ID: IDs of the objects} with a request that waits for a
    decision. With `user`, only the requests that this user may see.
    """
    found = {}
    if is_active() and import_.request_ids:
        requests = _requests_of(import_).filter(status=public.STATUS_PENDING)
        if user is not None:
            requests = _visible(user, requests)
        for kind, pk in requests.exclude(object_id=None).values_list('content_type', 'object_id'):
            found.setdefault(kind, set()).add(pk)
    return found


def _visible(user, requests):
    return public.visible_change_requests(user, requests.restrict(user, 'view'))


def list_url(import_, user):
    """The list with all requests of this import, or None if there is none that the user may open."""
    if not is_active() or not import_.request_ids or not user.has_perm('netbox_change_approval.view_changerequest'):
        return None
    batches = [('batch_id', item['batch']) for item in import_.request_ids]
    return f'{reverse("plugins:netbox_change_approval:changerequest_list")}?{urlencode(batches)}'


def follow(import_):
    """
    Update the rows of an import from the state of their requests. A row is done when
    everything about it was approved. A rejected or withdrawn row stays that
    way. An address that had to wait for the change to its device can be set now.
    """
    from .runner import status_of

    rows = list(import_.rows.filter(state__in=RowStateChoices.UNDECIDED).defer('values', 'edits', 'problems'))
    if not rows:
        return
    requests = {pk: (status, target) for pk, status, *target in _requests_of(import_).values_list(
        'pk', 'status', 'content_type', 'object_id')} if is_active() else {}
    changed = []
    for row in rows:
        state = _state_of(row, requests, import_.object_type_id) if is_active() else RowStateChoices.UNCHECKED
        if state != row.state:
            row.state, row.checked = state, ''
            changed.append(row)
    if not changed:
        return
    type(changed[0]).objects.bulk_update(changed, ['state', 'checked'], batch_size=500)
    if any(row.state == RowStateChoices.UNCHECKED for row in changed):
        import_.save_change()
    import_.status = status_of(import_)
    import_.save(update_fields=['status'])


def _state_of(row, requests, object_type):
    """
    The state of a row whose requests were open. requests: {ID: (status,
    [content type ID, object ID])} of its import.
    """
    # Rows from before version 0.13.0 do not know their requests. Those about the same object are used then.
    own = [requests[pk][0] for pk in row.requests if pk in requests] if row.requests else [
        status for status, target in requests.values() if target == [object_type, row.object_id]
    ] or [status for status, _target in requests.values()]
    if public.STATUS_RETURNED in own:
        return RowStateChoices.RETURNED
    if any(status in public.OPEN_STATUSES for status in own):
        return RowStateChoices.WAITING
    if any(status in (public.STATUS_REJECTED, public.STATUS_EXPIRED) for status in own):
        return RowStateChoices.REJECTED
    if public.STATUS_RETRACTED in own:
        return RowStateChoices.WITHDRAWN
    if row.preview.get('mgmt_ip', {}).get('note') == LATER:
        return RowStateChoices.UNCHECKED
    return RowStateChoices.IMPORTED


def _reopen(import_, rows):
    from .runner import status_of

    if rows.update(state=RowStateChoices.UNCHECKED, object_id=None, checked='', requests=[]):
        import_.save_change('review')
        import_.status = status_of(import_)
        import_.save(update_fields=['status'])


def reopen_withdrawn(import_):
    """Let the user correct the rows that were withdrawn. A rejected row is never opened again."""
    _reopen(import_, import_.rows.filter(state=RowStateChoices.WITHDRAWN))


def _returned_rows(import_):
    """IDs of the rows with a request that was sent back for changes, and the requests that these rows still have."""
    returned = set(_requests_of(import_).filter(status=public.STATUS_RETURNED).values_list('pk', flat=True))
    rows = {pk: set(numbers) for pk, numbers in import_.rows.filter(
        state=RowStateChoices.RETURNED).values_list('pk', 'requests')}
    return list(rows), returned.union(*rows.values())


def can_revise(import_, user):
    """True if rows were sent back for changes, and all requests about them are from this user."""
    if not is_active() or not import_.request_ids:
        return False
    rows, numbers = _returned_rows(import_)
    return bool(rows) and not _requests().filter(
        pk__in=numbers, status__in=public.OPEN_STATUSES).exclude(submitted_by=user).exists()


def revise(import_, user):
    """
    Open the rows that were sent back for changes. Their requests are
    withdrawn, because the next import makes new ones: the form of the approval
    plugin holds one object only, without the interfaces and new sites of the row.
    """
    with transaction.atomic():
        type(import_).objects.select_for_update().only('pk').get(pk=import_.pk)
        if not can_revise(import_, user):
            return
        rows, numbers = _returned_rows(import_)
        import_.review = [{'by': str(item['by'] or ''), 'comment': item['comment']}
                          for item in decisions(import_, user)['returned']]
        # The newest first: a device before the site that was added for it.
        for request in _requests().filter(pk__in=numbers, status__in=public.OPEN_STATUSES).order_by('-pk'):
            request.retract(user)
        _reopen(import_, import_.rows.filter(pk__in=rows))


def _saved_again(import_, statuses):
    """
    [(request ID, content type ID, object ID)] of new objects that were revised
    in the approval plugin. It saves them again, so the change log of the import
    has only their first version, which is gone. The revision number does not
    tell: it also goes up when the import adds an interface to its new device.
    """
    logged = set(ObjectChange.objects.filter(
        request_id__in=[item['request'] for item in import_.request_ids],
        action=ObjectChangeActionChoices.ACTION_CREATE,
    ).values_list('changed_object_type', 'changed_object_id'))
    return [(number, kind, pk) for number, kind, pk in _requests_of(import_).filter(
        status__in=statuses, action=public.ACTION_CREATE).exclude(object_id=None).values_list(
        'pk', 'content_type', 'object_id') if (kind, pk) not in logged]


def revised_objects(import_, user=None):
    """{content type ID: IDs} of the approved objects that were revised, see _saved_again()."""
    found = {}
    if is_active() and import_.request_ids:
        items = _saved_again(import_, [public.STATUS_APPLIED])
        if user is not None and items:
            visible = set(_visible(user, _requests().filter(
                pk__in=[item[0] for item in items])).values_list('pk', flat=True))
            items = [item for item in items if item[0] in visible]
        for _number, kind, pk in items:
            found.setdefault(kind, set()).add(pk)
    return found


def decisions(import_, user):
    """
    Why rows are not in NetBox: {'rejected', 'withdrawn', 'returned': [{'by', 'comment', 'is_expired'}]}, each
    decision once. Only what the user may see.
    """
    names = {} if not is_active() else {
        public.STATUS_REJECTED: 'rejected', public.STATUS_EXPIRED: 'rejected', public.STATUS_RETRACTED: 'withdrawn',
        public.STATUS_RETURNED: 'returned'}
    found = {'rejected': [], 'withdrawn': [], 'returned': []}
    if not names:
        return found
    rows = [set(numbers) for numbers in import_.rows.exclude(state=RowStateChoices.IMPORTED).exclude(
        requests=[]).values_list('requests', flat=True)]
    numbers = set().union(*rows)
    requests = _requests().filter(pk__in=numbers, status__in=names)
    for request in _visible(user, requests).order_by('pk'):
        item = {'by': request.decided_by_label, 'comment': request.decision_comment,
                'is_expired': request.status == public.STATUS_EXPIRED}
        if item not in found[names[request.status]]:
            found[names[request.status]].append(item)
    return found
