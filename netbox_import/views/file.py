"""Step 1: add a file, and say what is in it."""
from django.contrib import messages
from django.contrib.auth.mixins import PermissionRequiredMixin
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import NoReverseMatch, reverse
from django.utils.translation import gettext as _
from django.views.generic import View

from utilities.views import ConditionalLoginRequiredMixin, get_action_url

from .. import columns, exports, forms, readers
from ..import_types import available_types, get_type
from ..middleware import ORIGINAL
from ..models import Import, ImportRow
from ..settings import get_number
from .shared import StepMixin, steps, whole_number


class NewImportView(ConditionalLoginRequiredMixin, PermissionRequiredMixin, View):
    permission_required = ('netbox_import.add_import', 'netbox_import.view_import')
    template_name = 'netbox_import/new.html'

    def render(self, request, form):
        # Import buttons all over NetBox lead here with the type of their page.
        allowed = allowed_labels(request.user)
        label = request.GET.get('type', '')
        import_type = get_type(label) if label in allowed else None
        selected = request.POST.get('type', label)
        return render(request, self.template_name, {
            'type': import_type, 'list_url': list_url(import_type) if import_type else None,
            'original_url': original_url(import_type) if import_type else None,
            'has_data_files': form.fields['data_file'].queryset.exists(),
            'form': form, 'steps': steps(None, 1), 'max_upload_mb': get_number('max_upload_mb'),
            'types': available_types(request.user),
            'selected_type': selected if selected in allowed else '',
        })

    def get(self, request):
        return self.render(request, forms.UploadForm(user=request.user))

    def post(self, request):
        form = forms.UploadForm(request.POST, request.FILES, user=request.user)
        label = request.POST.get('type', '')
        if form.is_valid() and label not in allowed_labels(request.user):
            form.add_error(None, _('Select an object type.'))
        if form.is_valid():
            file, data_file = form.cleaned_data['file'], form.cleaned_data['data_file']
            try:
                if file:
                    name = file.name[:255]
                    sheets = readers.read(name, file.read())
                elif data_file:
                    name = data_file.path.rsplit('/', 1)[-1][:255]
                    sheets = readers.read(name, bytes(data_file.data))
                else:
                    name = _('Pasted cells')
                    sheets = readers.read(name, form.cleaned_data['cells'].encode())
            except readers.ReadError as exc:
                form.add_error(None, str(exc))
            else:
                object_type = ContentType.objects.get_for_model(get_type(label).model)
                import_ = Import.objects.create(name=name, sheets=sheets, user=request.user, object_type=object_type)
                return redirect('plugins:netbox_import:import_file', pk=import_.pk)
        return self.render(request, form)


class TemplateView(ConditionalLoginRequiredMixin, PermissionRequiredMixin, View):
    permission_required = 'netbox_import.add_import'

    def get(self, request):
        label = request.GET.get('type', '')
        if label not in allowed_labels(request.user):
            raise Http404
        return exports.template(get_type(label, request.user), request.user)


class SheetView(StepMixin, View):
    """Start an import of another sheet, without adding the file again."""

    def post(self, request, pk):
        source = self.get_import(request, pk)
        index = whole_number(request.POST.get('sheet'), 0, len(source.sheets) - 1)
        if index is None:
            raise Http404
        if not request.user.has_perm('netbox_import.add_import'):
            raise PermissionDenied
        import_ = Import.objects.create(name=source.name, sheets=source.sheets, user=request.user)
        page = reverse('plugins:netbox_import:import_file', args=[import_.pk])
        return redirect(f'{page}?sheet={index}')


def list_url(import_type):
    """The list that the Import button was on, or the plugin's own list for a type without one."""
    try:
        return get_action_url(import_type.model, action='list')
    except NoReverseMatch:
        return reverse('plugins:netbox_import:import_list')


def original_url(import_type):
    """NetBox's own import page, past middleware.py."""
    try:
        return f'{get_action_url(import_type.model, action="bulk_import")}?{ORIGINAL}=1'
    except NoReverseMatch:
        return None


def allowed_labels(user):
    return {label for _group, types in available_types(user) for label, _name in types}


class FileView(StepMixin, View):
    """Which sheet, what the rows are and where the column names are."""
    template_name = 'netbox_import/file.html'

    def get_context(self, request, import_, data):
        sheets = import_.sheets
        index = whole_number(data.get('sheet'), 0, len(sheets) - 1)
        if index is None:
            # The sheet used before, or else the one with the most rows.
            index = next((i for i, sheet in enumerate(sheets) if sheet['name'] == import_.sheet), None)
        if index is None:
            index = max(range(len(sheets)), key=lambda i: len(sheets[i]['rows']))
        sheet = sheets[index]
        header_row = sheet['header_row']
        # Only the header row of the sheet that is shown counts, not the one of a sheet selected before.
        if str(index) == data.get('shown_sheet'):
            header_row = whole_number(data.get('header_row'), 1, len(sheet['rows'])) or header_row
        headers, rows, _left_out = readers.split_sheet(sheet, header_row)
        allowed = allowed_labels(request.user)
        # Another sheet can hold another type, so it is guessed again.
        same_sheet = str(index) == data.get('shown_sheet')
        label = data.get('type') if same_sheet and data.get('type') in allowed else None
        guessed = label is None and not import_.object_type_id
        if label is None:
            current = import_.model._meta.label_lower if import_.object_type_id else None
            label = current or columns.guess_type(headers, allowed) or next(iter(sorted(allowed)), None)
        return {
            'import': import_, 'steps': steps(import_, 1), 'index': index, 'sheet': sheet, 'header_row': header_row,
            'sheets': [(i, item['name'], max(len(item['rows']) - item['header_row'], 0))
                       for i, item in enumerate(sheets)],
            'headers': headers[:12], 'more_columns': max(len(headers) - 12, 0),
            'rows': [(number, cells[:12]) for number, cells in rows[:5]], 'row_count': len(rows),
            'types': available_types(request.user), 'type': label, 'guessed': guessed,
        }

    def get(self, request, pk):
        import_ = self.get_import(request, pk)
        if import_.has_written or not import_.sheets:
            return redirect('plugins:netbox_import:import_check', pk=pk)
        context = self.get_context(request, import_, request.GET)
        template = 'netbox_import/inc/file_fields.html' if request.htmx else self.template_name
        return render(request, template, context)

    def post(self, request, pk):
        import_ = self.get_import(request, pk)
        if import_.has_written or not import_.sheets:
            return redirect('plugins:netbox_import:import_check', pk=pk)
        if request.POST.get('action') in ('cancel', 'another'):
            import_type = get_type(import_.model._meta.label_lower) if import_.object_type_id else None
            is_new = not import_.headers
            if is_new:
                import_.delete()  # nothing has been done with it yet
            if request.POST['action'] == 'cancel':
                back = list_url(import_type) if import_type and is_new else 'plugins:netbox_import:import_list'
                return redirect(back)
            page = reverse('plugins:netbox_import:import_new')
            return redirect(f'{page}?type={import_type.label}' if import_type else page)
        context = self.get_context(request, import_, request.POST)
        if str(context['index']) != request.POST.get('shown_sheet'):
            return render(request, self.template_name, context)  # show the sheet before it is used
        import_type = get_type(context['type'])
        if import_type is None or import_type.label not in allowed_labels(request.user):
            messages.error(request, _('You do not have permission to add objects of this type.'))
            return render(request, self.template_name, context)
        sheet = context['sheet']
        headers, rows, left_out = readers.split_sheet(sheet, context['header_row'])
        if not rows:
            messages.error(request, _('There are no rows below the header row.'))
            return render(request, self.template_name, context)
        object_type = ContentType.objects.get_for_model(import_type.model)
        same = (import_.object_type_id == object_type.pk and import_.sheet == sheet['name']
                and import_.headers == headers and import_.rows.count() == len(rows))
        if not same:
            import_.rows.all().delete()
            ImportRow.objects.bulk_create([
                ImportRow(parent=import_, number=number, values=cells) for number, cells in rows
            ], batch_size=1000)
            import_.object_type = object_type
            import_.sheet = sheet['name'][:255]
            import_.headers = headers
            import_.options = {'sheet_notes': {**sheet['notes'], 'left_out': left_out}}
            import_.fixes, import_.check_result, import_.is_checked, import_.job = [], {}, False, None
            import_.save(update_fields=[
                'object_type', 'sheet', 'headers', 'options', 'fixes', 'check_result', 'is_checked', 'job'])
        return redirect('plugins:netbox_import:import_columns', pk=pk)
