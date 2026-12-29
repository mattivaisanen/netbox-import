"""Saved matches."""
from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import gettext as _
from django.views.generic import View

from netbox.object_actions import BulkDelete
from netbox.views import generic
from utilities.views import ConditionalLoginRequiredMixin, register_model_view

from .. import cleanup, filtersets, forms, tables
from ..import_types import get_type
from ..models import SavedMatch


@register_model_view(SavedMatch, 'list', path='', detail=False)
class SavedMatchListView(generic.ObjectListView):
    queryset = SavedMatch.objects.select_related('object_type', 'user')
    table = tables.SavedMatchTable
    filterset = filtersets.SavedMatchFilterSet
    template_name = 'netbox_import/savedmatch_list.html'
    actions = (BulkDelete,)


@register_model_view(SavedMatch, 'edit')
class SavedMatchEditView(ConditionalLoginRequiredMixin, View):
    template_name = 'netbox_import/savedmatch.html'

    def render(self, request, saved, form):
        model = saved.object_type.model_class()
        import_type = get_type(model._meta.label_lower) if model else None
        fields = import_type.fields if import_type else {}
        rules = saved.options.get('cleanup', {})
        labels = {name: info.label for name, info in fields.items()}

        def shown(item):
            name, value = item['field'], item['to'].get(item['field'], '')
            return dict(fields[name].choices).get(value, value) if name in fields else value

        return render(request, self.template_name, {
            'object': saved, 'form': form, 'type_name': tables.type_name(saved.object_type),
            'columns': [(header, labels.get(name), cleanup.describe(rules.get(name, {})))
                        for header, name in saved.columns.items()],
            'values': [(index, labels.get(item['field'], item['field']), item['value'],
                        shown(item)) for index, item in enumerate(saved.values)],
        })

    def get_object(self, request, pk):
        return get_object_or_404(SavedMatch.objects.restrict(request.user, 'change'), pk=pk)

    def get(self, request, pk):
        saved = self.get_object(request, pk)
        return self.render(request, saved, forms.SavedMatchForm(instance=saved))

    def post(self, request, pk):
        saved = self.get_object(request, pk)
        form = forms.SavedMatchForm(request.POST, instance=saved)
        if form.is_valid():
            form.save()
            messages.success(request, _('Saved match {name} was changed.').format(name=saved.name))
            return redirect('plugins:netbox_import:savedmatch_list')
        return self.render(request, saved, form)


@register_model_view(SavedMatch, 'delete')
class SavedMatchDeleteView(generic.ObjectDeleteView):
    queryset = SavedMatch.objects.all()


@register_model_view(SavedMatch, 'bulk_delete', path='delete', detail=False)
class SavedMatchBulkDeleteView(generic.BulkDeleteView):
    queryset = SavedMatch.objects.all()
    filterset = filtersets.SavedMatchFilterSet
    table = tables.SavedMatchTable
