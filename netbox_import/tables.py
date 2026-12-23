import django_tables2 as tables
from django.utils.text import capfirst
from django.utils.translation import gettext_lazy as _

from netbox.tables import NetBoxTable, columns

from .models import Import, SavedMatch


def type_name(object_type):
    """The plural name of a type, such as "Devices"."""
    model = object_type.model_class() if object_type else None
    return capfirst(model._meta.verbose_name_plural) if model else '—'


class ImportTable(NetBoxTable):
    name = tables.Column(linkify=True)
    object_type = tables.Column(verbose_name=_('Type'))
    status = columns.ChoiceFieldColumn()
    rows_imported = tables.Column(verbose_name=_('Rows Imported'), empty_values=(), order_by=('done_count',))
    actions = columns.ActionsColumn(actions=('delete',))

    class Meta(NetBoxTable.Meta):
        model = Import
        fields = ('pk', 'id', 'name', 'object_type', 'status', 'rows_imported', 'sheet', 'user', 'created', 'imported')
        default_columns = ('pk', 'name', 'object_type', 'status', 'rows_imported', 'user', 'created')

    def render_object_type(self, value):
        return type_name(value)

    def render_rows_imported(self, record):
        return _('{done} of {total}').format(done=record.done_count, total=record.row_total)


class SavedMatchTable(NetBoxTable):
    name = tables.Column(linkify=True)
    object_type = tables.Column(verbose_name=_('Type'))
    column_total = tables.Column(verbose_name=_('Columns'), empty_values=(), orderable=False)
    value_total = tables.Column(verbose_name=_('Value Corrections'), empty_values=(), orderable=False)
    actions = columns.ActionsColumn(actions=('edit', 'delete'))

    class Meta(NetBoxTable.Meta):
        model = SavedMatch
        fields = ('pk', 'id', 'name', 'object_type', 'column_total', 'value_total', 'user', 'last_used')
        default_columns = ('pk', 'name', 'object_type', 'column_total', 'value_total', 'last_used')

    def render_object_type(self, value):
        return type_name(value)

    def render_column_total(self, record):
        return len([name for name in record.columns.values() if name])

    def render_value_total(self, record):
        return len(record.values)
