"""The list of imports, and step 4: the result."""
from django.contrib.contenttypes.models import ContentType
from django.db.models import Count, Q, Subquery
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.http import urlencode

from core.choices import ObjectChangeActionChoices
from netbox.object_actions import BulkDelete, DeleteObject
from netbox.views import generic
from utilities.views import get_viewname, register_model_view

from .. import approvals, filtersets, forms, jobs, tables, undo
from ..choices import ImportStatusChoices, RowStateChoices
from ..models import Import
from .shared import is_owner, steps


def with_counts(queryset):
    return queryset.annotate(
        row_total=Count('rows'), done_count=Count('rows', filter=Q(rows__state__in=RowStateChoices.DONE)))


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
        waiting = Import.objects.filter(status=ImportStatusChoices.WAITING)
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
        changed = {}
        if entries is not None:
            Action = ObjectChangeActionChoices
            created = set()
            for kind, pk, action in entries.order_by('time').values_list(
                    'changed_object_type', 'changed_object_id', 'action'):
                item = changed.setdefault(kind, {'added': set(), 'changed': set()})
                if action == Action.ACTION_CREATE:
                    created.add((kind, pk))
                    item['added'].add(pk)
                elif (kind, pk) not in created:
                    item['changed'].add(pk)
        # An owner has no change log. Its list opens instead.
        lists = {}
        for obj, _data in undo.added_without_log(instance):
            if type(obj).objects.restrict(request.user, 'view').filter(pk=obj.pk).exists():
                kind = ContentType.objects.get_for_model(obj).pk
                changed.setdefault(kind, {'added': set(), 'changed': set()})['added'].add(obj.pk)
                lists[kind] = reverse(get_viewname(obj, 'list'))
        types = {kind.pk: kind for kind in ContentType.objects.filter(pk__in=changed)}
        summary = [{
            'type': types[kind], 'name': tables.type_name(types[kind]), 'added': len(item['added']),
            'changed': len(item['changed']),
            'list': f'{lists[kind]}?{urlencode({"id": sorted(item["added"])}, doseq=True)}' if kind in lists else '',
        } for kind, item in changed.items()]
        # The type of the import first, then what came with it.
        summary.sort(key=lambda item: (item['type'].pk != instance.object_type_id, -item['added'], item['name']))
        done = sum(counts.get(state, 0) for state in RowStateChoices.DONE)
        return {
            'steps': steps(instance, 4), 'sheets': other_sheets(instance, request.user),
            'summary': summary, 'done': done, 'may_work': self.may_work,
            'waiting': counts.get(RowStateChoices.WAITING, 0),
            'left': sum(counts.get(state, 0) for state in (
                RowStateChoices.PROBLEM, RowStateChoices.UNCHECKED, *RowStateChoices.READY)),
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
