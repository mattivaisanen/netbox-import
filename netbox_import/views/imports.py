"""The list of imports, and step 4: the result."""
from django.db.models import Count, Q, Subquery
from django.shortcuts import redirect

from netbox.object_actions import BulkDelete, DeleteObject
from netbox.views import generic
from utilities.views import register_model_view

from .. import approvals, filtersets, forms, jobs, outcome, tables, undo
from ..choices import ImportStatusChoices, RowStateChoices
from ..models import Import, ImportRow
from .shared import is_owner, steps


def with_counts(queryset):
    return queryset.annotate(
        row_total=Count('rows'), done_count=Count('rows', filter=Q(rows__state=RowStateChoices.IMPORTED)))


@register_model_view(Import, 'list', path='', detail=False)
class ImportListView(generic.ObjectListView):
    # The file's cells can be large and are not needed here.
    queryset = with_counts(Import.objects.defer('sheets', 'check_result', 'fixes', 'options')
                           .select_related('object_type', 'user'))
    table = tables.ImportTable
    filterset = filtersets.ImportFilterSet
    filterset_form = forms.ImportFilterForm
    template_name = 'netbox_import/import_list.html'
    actions = (BulkDelete,)

    def get(self, request):
        waiting = Import.objects.filter(
            pk__in=ImportRow.objects.filter(state__in=RowStateChoices.UNDECIDED).values('parent')).defer('sheets')
        for import_ in waiting:
            approvals.follow(import_)
        return super().get(request)


@register_model_view(Import)
class ImportView(generic.ObjectView):
    queryset = Import.objects.select_related('object_type', 'user', 'job')
    actions = (DeleteObject,)
    template_name = 'netbox_import/import.html'

    def get(self, request, **kwargs):
        import_ = self.get_object(**kwargs)
        jobs.settle(import_)
        may_work = is_owner(request.user, import_) or \
            Import.objects.restrict(request.user, 'change').filter(pk=import_.pk).exists()
        if may_work and import_.is_busy:
            return redirect('plugins:netbox_import:import_check', pk=import_.pk)
        if may_work and not import_.has_written and import_.status != ImportStatusChoices.UNDONE:
            # Nothing is imported yet: continue where it was left.
            name = 'import_check' if 'columns' in import_.options else 'import_file'
            return redirect(f'plugins:netbox_import:{name}', pk=import_.pk)
        self.may_work = may_work
        return super().get(request, **kwargs)

    def get_extra_context(self, request, instance):
        approvals.follow(instance)
        counts = dict(instance.rows.values_list('state').annotate(count=Count('pk')).order_by())
        entries = undo.changes_of(instance).restrict(request.user, 'view') if instance.has_written else None
        decisions = approvals.decisions(instance, request.user)
        summary = outcome.summarize(instance, request.user, entries)
        return {
            'steps': steps(instance, 4), 'sheets': other_sheets(instance, request.user),
            'summary': summary, 'may_work': self.may_work, 'imported': counts.get(RowStateChoices.IMPORTED, 0),
            'waiting': counts.get(RowStateChoices.WAITING, 0),
            'returned': counts.get(RowStateChoices.RETURNED, 0), 'decisions': decisions,
            'can_revise': self.may_work and approvals.can_revise(instance, request.user),
            'rejected': counts.get(RowStateChoices.REJECTED, 0), 'withdrawn': counts.get(RowStateChoices.WITHDRAWN, 0),
            'has_waiting_objects': any(item['waiting'] for item in summary),
            'request_list': approvals.list_url(instance, request.user),
            'problems': counts.get(RowStateChoices.PROBLEM, 0),
            'open_rows': sum(counts.get(state, 0) for state in (RowStateChoices.UNCHECKED, *RowStateChoices.READY)),
            # Undo is refused as long as something waits, and pointless when nothing was approved.
            'must_wait': bool(approvals.open_batches([item['batch'] for item in instance.request_ids])),
            'can_undo': self.may_work and undo.has_effect(instance),
            'skipped': counts.get(RowStateChoices.SKIPPED, 0), 'same': counts.get(RowStateChoices.SAME, 0),
            'entry_count': entries.count() if entries is not None else 0,
            'requests': undo.request_ids(instance), 'type_name': tables.type_name(instance.object_type),
            'may_view_log': request.user.has_perm('core.view_objectchange'),
        }


def other_sheets(import_, user):
    """The other sheets of the same file, with the import of each if there is one."""
    if len(import_.sheets) < 2:
        return []
    # The database compares the files, so that they do not have to be loaded.
    same_file = Import.objects.restrict(user, 'view').filter(
        name=import_.name, sheets=Subquery(Import.objects.filter(pk=import_.pk).values('sheets')[:1]),
    ).exclude(sheet='').defer('sheets', 'check_result', 'fixes', 'options')
    # The latest one counts, but an import that has saved something comes first.
    found = {item.sheet: item for item in sorted(same_file, key=lambda item: (item.has_written, item.pk))}
    return [{
        'index': index, 'name': sheet['name'], 'rows': max(len(sheet['rows']) - sheet['header_row'], 0),
        'import': found.get(sheet['name'][:255]),
    } for index, sheet in enumerate(import_.sheets) if sheet['name'][:255] != import_.sheet]


@register_model_view(Import, 'delete')
class ImportDeleteView(generic.ObjectDeleteView):
    queryset = Import.objects.all()


@register_model_view(Import, 'bulk_delete', path='delete', detail=False)
class ImportBulkDeleteView(generic.BulkDeleteView):
    queryset = with_counts(Import.objects.all())
    filterset = filtersets.ImportFilterSet
    table = tables.ImportTable
