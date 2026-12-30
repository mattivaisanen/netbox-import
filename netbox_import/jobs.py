"""Background work: checking, importing and undoing large files, and deleting old imports."""
import logging
from datetime import timedelta

from django.db import IntegrityError, transaction
from django.utils import timezone
from django.utils.translation import gettext as _
from rq.timeouts import JobTimeoutException

from core.choices import JobNotificationChoices, JobStatusChoices
from netbox.jobs import JobRunner, system_job
from utilities.request import apply_request_processors, copy_safe_request

from .access import error_text
from .choices import ImportStatusChoices
from .freshness import is_outdated
from .models import Import
from .progress import clear_progress, set_progress
from .settings import get_number

logger = logging.getLogger('netbox.plugins.netbox_import')

CHECK, IMPORT, UNDO = 'check', 'import', 'undo'
#: A check in the background while the user keeps working on the import.
CHECK_AGAIN = 'check_again'
BUSY_STATUS = {
    CHECK: ImportStatusChoices.CHECKING, IMPORT: ImportStatusChoices.IMPORTING, UNDO: ImportStatusChoices.UNDOING,
}


def perform(import_, action, request, job=None):
    """Do the work now, in this process. job: ends early when it is no longer the job of the import."""
    from .runner import Runner
    from .undo import undo

    if action == UNDO:
        undo(import_, request.user)
    else:
        Runner(import_, request, save=action == IMPORT, job=job).run()


def job_request(request):
    """
    The copy of the request that a background job works with. NetBox's copy has
    no content type. Plugins that read it when an object is saved would work for
    a small file, but fail for every row of a file that is checked in the background.
    """
    copy = copy_safe_request(request, False)
    copy.content_type = request.content_type
    return copy


def start(import_, action, request):
    """
    Do the work now for a small file, or queue it. Returns True when it is
    done, False when it is queued or failed; import_.error then says why.
    """
    # Deleting takes NetBox about three times as long as adding.
    Import.objects.filter(pk=import_.pk).update(job=None)  # ends a check that is running
    import_.job = None
    work = import_.rows.count() * (3 if action == UNDO else 1)
    if work <= get_number('background_rows'):
        try:
            perform(import_, action, request)
            return True
        except Exception as exc:  # shown to the user instead of a server error
            _record_failure(import_, exc)
            return False
    Import.objects.filter(pk=import_.pk).update(status=BUSY_STATUS[action], error='')
    clear_progress(import_)
    try:
        job = ImportJob.enqueue(
            user=request.user, import_id=import_.pk, action=action, request=job_request(request),
            job_timeout=get_number('job_timeout'),
        )
    except Exception as exc:  # Redis may be down
        _record_failure(import_, exc)
        return False
    Import.objects.filter(pk=import_.pk).update(job=job)
    import_.refresh_from_db()
    return False


def check_again(import_, request):
    """
    Check the rows again if a change was made since the last check, in the
    import or in NetBox. A small file is checked now. Returns True if it was.
    """
    # The lock makes sure that two open pages do not start the same check.
    with transaction.atomic():
        if not Import.objects.select_for_update(skip_locked=True).only('pk').filter(pk=import_.pk).exists():
            return False
        import_ = Import.objects.defer('sheets').get(pk=import_.pk)
        # After a failure the user decides, or else a check that cannot succeed would start again and again.
        if import_.is_busy or import_.is_checking_again or import_.error or 'columns' not in import_.options or \
                import_.is_checked and not is_outdated(import_):
            return False
        if import_.rows.count() <= get_number('background_rows'):
            start(import_, CHECK, request)
            return True
        clear_progress(import_)
        # Sent to the worker at the end of the transaction, so the job finds itself on the import.
        import_.job = ImportJob.enqueue(
            user=request.user, import_id=import_.pk, action=CHECK_AGAIN, request=job_request(request),
            job_timeout=get_number('job_timeout'), notifications=JobNotificationChoices.NOTIFICATION_NEVER,
        )
        import_.save(update_fields=['job'])
    return False


def _record_failure(import_, exc):
    from .runner import status_of
    from .undo import UndoError

    if isinstance(exc, JobTimeoutException):
        text = _('The job exceeded the time limit (job_timeout). Nothing was saved.')
    elif isinstance(exc, UndoError):
        text = str(exc)
    elif isinstance(exc, IntegrityError):
        logger.exception('Import %s failed', import_.pk)
        text = _('Something that this import uses was changed or deleted in NetBox at the same time. '
                 'Nothing was saved. Try again.')
    else:
        logger.exception('Import %s failed', import_.pk)
        text = _('An error occurred and nothing was saved: {error}').format(error=error_text(exc)[:500])
    import_.refresh_from_db()
    import_.status = status_of(import_)
    import_.error = text
    import_.save(update_fields=['status', 'error'])


def settle(import_):
    """Free an import whose job has ended without saying so, for example because the worker was stopped."""
    if not import_.is_busy:
        return
    job = import_.job
    if job is not None and job.status in JobStatusChoices.ENQUEUED_STATE_CHOICES:
        return
    # The job may have finished between two queries.
    import_.refresh_from_db()
    if import_.is_busy and job is not None:
        _record_failure(import_, RuntimeError(_('The background job stopped before it was completed.')))


class ImportJob(JobRunner):
    class Meta:
        name = 'Import'

    def run(self, import_id, action, request, *args, **kwargs):
        import_ = Import.objects.defer('sheets').get(pk=import_id)
        is_again = action == CHECK_AGAIN
        if is_again and import_.job_id != self.job.pk:
            self.logger.info(f'{import_}: a newer check replaces this one')
            return
        set_progress(import_, 0, 0)
        try:
            with apply_request_processors(request):
                perform(import_, action, request, self.job if is_again else None)
        except Exception as exc:
            if not is_again or Import.objects.filter(pk=import_.pk, job=self.job).exists():
                _record_failure(import_, exc)
            raise
        finally:
            clear_progress(import_)
        self.logger.info(f'{import_}: {action} done')


@system_job(interval=24 * 60)
class PruneImportsJob(JobRunner):
    """Every day: delete old imports. What they wrote to NetBox stays."""

    class Meta:
        name = 'Delete old imports'

    def run(self, *args, **kwargs):
        days = get_number('retention_days')
        if not days:
            self.logger.info('retention_days is 0: all imports are kept')
            return
        old = Import.objects.filter(created__lt=timezone.now() - timedelta(days=days)).exclude(
            status__in=(*ImportStatusChoices.BUSY, ImportStatusChoices.WAITING, ImportStatusChoices.RETURNED))
        count = old.count()
        old.delete()
        self.logger.info(f'Deleted {count} imports older than {days} days')
