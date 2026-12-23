import django_filters
from django.utils.translation import gettext_lazy as _

from netbox.filtersets import BaseFilterSet

from .choices import ImportStatusChoices
from .models import Import, SavedMatch


class NameFilterSet(BaseFilterSet):
    q = django_filters.CharFilter(method='search', label=_('Search'))

    def search(self, queryset, name, value):
        return queryset.filter(name__icontains=value.strip()) if value.strip() else queryset


class ImportFilterSet(NameFilterSet):
    status = django_filters.MultipleChoiceFilter(choices=ImportStatusChoices)

    class Meta:
        model = Import
        fields = ('id', 'name', 'object_type', 'user')


class SavedMatchFilterSet(NameFilterSet):
    class Meta:
        model = SavedMatch
        fields = ('id', 'name', 'object_type', 'user')
