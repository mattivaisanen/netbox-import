"""What the pages of an import have in common."""
from urllib.parse import urlsplit

from django.contrib import messages
from django.core.exceptions import BadRequest
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils.translation import gettext as _

from utilities.views import ConditionalLoginRequiredMixin

from .. import jobs
from ..models import Import


def is_owner(user, import_):
    return import_.user_id == user.pk and user.has_perm('netbox_import.add_import')


class StepMixin(ConditionalLoginRequiredMixin):
    """Finds the import and makes sure that this user may work on it."""
    #: Views that change something must wait until a background job is done.
    needs_idle = True
    queryset = Import.objects.defer('sheets')

    def get_import(self, request, pk):
        # The whole file is read from the database only by the pages that use it.
        import_ = get_object_or_404(
            self.queryset.select_related('object_type', 'job', 'user'), pk=pk)
        if not is_owner(request.user, import_) and \
                not Import.objects.restrict(request.user, 'change').filter(pk=pk).exists():
            raise Http404
        jobs.settle(import_)
        return import_

    def dispatch(self, request, *args, **kwargs):
        if any('\0' in value for data in (request.GET, request.POST) for values in data.lists() for value in values[1]):
            raise BadRequest('A null character is not text.')  # the database cannot store it
        if request.user.is_authenticated and self.needs_idle and 'pk' in kwargs:
            import_ = self.get_import(request, kwargs['pk'])
            if import_.is_busy:
                return redirect('plugins:netbox_import:import_check', pk=import_.pk)
        response = super().dispatch(request, *args, **kwargs)
        if 'pk' in kwargs and 300 <= response.status_code < 400:
            response['Location'] = keep_filter(request, kwargs['pk'], response['Location'])
        return response


def keep_filter(request, pk, url):
    """
    The address of Check Rows with the filter that was on when the user left the
    page. So a corrected row leads back to the same list.
    """
    page = reverse('plugins:netbox_import:import_check', args=[pk])
    before = urlsplit(request.headers.get('Referer', ''))
    return f'{page}?{before.query}' if url == page and before.path == page and before.query else url


def steps(import_, current):
    """The tabs above every step. Steps that are done can be opened again until rows are imported."""
    fixed = import_ is not None and import_.has_written
    names = (
        ('import_file', _('Add File')), ('import_columns', _('Match Columns')), ('import_check', _('Check Rows')),
        ('import', _('Result')),
    )
    found = []
    for number, (name, label) in enumerate(names, start=1):
        reachable = import_ is not None and number < current and not (fixed and number < 3)
        found.append({
            'number': number, 'label': label, 'done': number < current, 'current': number == current,
            'url': reverse(f'plugins:netbox_import:{name}', args=[import_.pk]) if reachable else None,
        })
    return found


def subtitle(import_):
    parts = [import_.name]
    if import_.sheet and import_.sheet != import_.name:
        parts.append(_('sheet "{name}"').format(name=import_.sheet))
    if import_.object_type_id:
        count = import_.rows.count()
        meta = import_.model._meta
        parts.append(f'{count} {meta.verbose_name if count == 1 else meta.verbose_name_plural}')
    return ', '.join(parts)


def check(import_, request):
    """Check the rows now or in the background, and show where that leads."""
    if not jobs.start(import_, jobs.CHECK, request) and import_.error:
        messages.error(request, import_.error)
    return redirect('plugins:netbox_import:import_check', pk=import_.pk)


def whole_number(text, lowest, highest):
    """A whole number from a request, or None when it is not one or out of range."""
    text = str(text or '')
    if not text.isdecimal() or len(text) > 9 or not lowest <= int(text) <= highest:
        return None
    return int(text)
