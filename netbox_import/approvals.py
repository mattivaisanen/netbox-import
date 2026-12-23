"""
Working with netbox-change-approval, when it is installed.

Only its public interface is used. All changes of an import share one batch,
so approvers decide them together. New objects are saved and marked as pending
by that plugin. A change to an existing object is stored as a request and the
object stays as it is.
"""
from contextlib import nullcontext

from django.apps import apps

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


def follow(import_):
    """
    Update the rows of an import once all of its requests are decided. Rows
    are done when everything was approved. The others are checked again: a
    rejected change is offered once more, and an address that had to wait for
    the change to its device can be set now.
    """
    from .runner import status_of

    batches = [item['batch'] for item in import_.request_ids]
    waiting = import_.rows.filter(state=RowStateChoices.WAITING)
    if not waiting.exists() or open_batches(batches):
        return
    if is_active() and not _requests().filter(batch_id__in=batches).exclude(status=public.STATUS_APPLIED).exists():
        later = waiting.filter(preview__mgmt_ip__note=LATER).values_list('pk', flat=True)
        waiting.exclude(pk__in=list(later)).update(state=RowStateChoices.IMPORTED)
    if waiting.update(state=RowStateChoices.UNCHECKED, checked=''):
        import_.is_checked = False
    import_.status = status_of(import_)
    import_.save(update_fields=['status', 'is_checked'])
