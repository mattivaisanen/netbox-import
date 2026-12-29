"""Importing, undoing and following the progress."""
from django.contrib import messages
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.views.generic import View

from .. import jobs
from ..choices import ImportStatusChoices, RowStateChoices
from ..progress import get_progress
from .shared import StepMixin, keep_filter, steps, subtitle


class RunView(StepMixin, View):
    """Import the rows that are ready."""

    def post(self, request, pk):
        import_ = self.get_import(request, pk)
        ready = import_.rows.filter(state__in=RowStateChoices.READY)
        if not import_.is_checked or import_.checked_by_id != request.user.pk or not ready.exists():
            messages.warning(request, _('Check the rows again before you import them.'))
            return redirect('plugins:netbox_import:import_check', pk=pk)
        if jobs.start(import_, jobs.IMPORT, request) or not import_.error:
            return redirect(import_)
        messages.error(request, import_.error)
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
