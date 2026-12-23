from django import forms
from django.utils.translation import gettext_lazy as _

from core.forms.mixins import SyncedDataMixin
from utilities.forms import FilterForm

from .choices import ImportStatusChoices
from .models import Import, SavedMatch
from .settings import get_number


class UploadForm(SyncedDataMixin, forms.Form):
    """Step 1: a file, cells copied from a spreadsheet, or a file of one of NetBox's data sources."""
    file = forms.FileField(required=False)
    cells = forms.CharField(required=False, strip=False, widget=forms.Textarea)

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        for name in ('data_source', 'data_file'):
            field = self.fields[name]
            field.queryset = field.queryset.restrict(user, 'view')

    def clean_file(self):
        return self._not_too_large(self.cleaned_data['file'])

    def clean_data_file(self):
        return self._not_too_large(self.cleaned_data['data_file'])

    @staticmethod
    def _not_too_large(file):
        limit = get_number('max_upload_mb')
        if file and file.size > limit * 1024 * 1024:
            raise forms.ValidationError(_('The file is larger than {limit} MB.').format(limit=limit))
        return file

    def clean(self):
        super().clean()
        found = self.cleaned_data
        if not self.errors and not (found.get('file') or found.get('data_file') or found.get('cells', '').strip()):
            raise forms.ValidationError(_('Select a file, or paste cells from a spreadsheet.'))
        return found


class ImportFilterForm(FilterForm):
    model = Import
    q = forms.CharField(required=False, label=_('Search'))
    status = forms.MultipleChoiceField(choices=ImportStatusChoices, required=False, label=_('Status'))


class SavedMatchForm(forms.ModelForm):
    #: Positions in SavedMatch.values of the fixes to forget.
    forget = forms.MultipleChoiceField(required=False, widget=forms.CheckboxSelectMultiple)

    class Meta:
        model = SavedMatch
        fields = ('name',)
        widgets = {'name': forms.TextInput(attrs={'class': 'form-control'})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['forget'].choices = [(str(index), '') for index in range(len(self.instance.values))]

    def save(self, commit=True):
        forget = {int(index) for index in self.cleaned_data['forget']}
        self.instance.values = [item for index, item in enumerate(self.instance.values) if index not in forget]
        return super().save(commit)
