"""Importing, undoing and following the progress."""
from django.contrib import messages
from django.http import HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.views.generic import View

from .. import approvals, jobs
from ..access import error_text
from ..choices import ImportStatusChoices, RowStateChoices
from ..models import Import
from ..progress import get_progress
from .shared import StepMixin, keep_filter, steps, subtitle


class RunView(StepMixin, View):
    """Import the rows that are ready."""

    def post(self, request, pk):
        import_ = self.get_import(request, pk)
        ready = import_.rows.filter(state__in=RowStateChoices.READY)
        if not import_.is_checked or import_.checked_by_id != request.user.pk or not ready.exists():
            messages.warning(request, _('The rows have changed and are checked again. Import them when the check is '
                                        'complete.'))
            return redirect('plugins:netbox_import:import_check', pk=pk)
        if jobs.start(import_, jobs.IMPORT, request) or not import_.error:
            return redirect(import_)
        messages.error(request, import_.error)
        return redirect('plugins:netbox_import:import_check', pk=pk)


class ReopenView(StepMixin, View):
    """Correct the rows that were sent back for changes or withdrawn, to send them for approval again."""

    def post(self, request, pk):
        import_ = self.get_import(request, pk)
        approvals.follow(import_)  # the decision may be newer than the page
        if request.POST.get('rows') == 'returned':
            try:
                approvals.revise(import_, request.user)
            except Exception as exc:  # the approval plugin refuses, for example when another object uses a new site
                messages.error(request, error_text(exc))
                return redirect(import_)
        elif request.POST.get('rows') == 'withdrawn':
            approvals.reopen_withdrawn(import_)
        return redirect('plugins:netbox_import:import_check', pk=pk)


class UndoView(StepMixin, View):
    def post(self, request, pk):
        import_ = self.get_import(request, pk)
        if not import_.has_written:
            messages.info(request, _('There is nothing to undo.'))
        elif jobs.start(import_, jobs.UNDO, request):
            messages.success(request, _('The import was undone. The file and your column matches have been kept.'))
        elif import_.error:
            messages.error(request, _('Nothing was undone. {reason}').format(reason=import_.error))
        return redirect(import_)


def progress_context(import_, request):
    progress = get_progress(import_)
    done, total = progress or (0, 0)
    return {
        'import': import_, 'subtitle': subtitle(import_), 'done': done, 'total': total,
        'is_started': progress is not None, 'is_undo': import_.status == ImportStatusChoices.UNDOING,
        'percent': round(100 * done / total) if total else 0,
        'steps': steps(import_, 3 if import_.status == ImportStatusChoices.CHECKING else 4),
    }


class ProgressView(StepMixin, View):
    """Asked every two seconds while a job runs. Sends the browser on when it is done."""
    needs_idle = False

    def get(self, request, pk):
        import_ = self.get_import(request, pk)
        if import_.is_busy:
            return render(request, 'netbox_import/inc/progress.html', progress_context(import_, request))
        response = HttpResponse('')
        if import_.error:
            messages.error(request, import_.error)
        to_result = import_.has_written or import_.status == ImportStatusChoices.UNDONE
        response['HX-Redirect'] = import_.get_absolute_url() if to_result else \
            keep_filter(request, pk, reverse('plugins:netbox_import:import_check', args=[pk]))
        return response


class CheckAgainView(StepMixin, View):
    """
    Keeps the open Check Rows page up to date. The page sends a POST request
    when it is opened, after a change, and when the user returns to it. As long
    as a check is running, it asks for the progress.
    """
    needs_idle = False
    #: This is asked often, and the sheets of a large file need much memory.
    queryset = Import.objects.defer('sheets', 'fixes', 'check_result')

    def get(self, request, pk):
        return self.answer(self.get_import(request, pk))

    def post(self, request, pk):
        import_ = self.get_import(request, pk)
        is_done = jobs.check_again(import_, request)
        return self.answer(self.get_import(request, pk), is_done)

    @staticmethod
    def answer(import_, is_done=False):
        """is_checking: ask again later. is_done: the page has to show new results."""
        text = ''
        if import_.is_checking_again:
            progress = get_progress(import_)
            text = _('Waiting for the background worker') if progress is None else _('Checking the rows')
            if progress and progress[1]:
                text = _('Checking the rows: {done} of {total}').format(done=progress[0], total=progress[1])
        return JsonResponse({'is_checking': import_.is_checking_again, 'is_done': is_done, 'text': text})
