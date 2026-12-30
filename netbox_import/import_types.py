"""
What can be imported, and into which fields.

The list comes from NetBox itself: every type with an import page can be
imported here, with the same form behind it. So required fields, allowed
values and all validation are NetBox's own, and types from other plugins
work too.
"""
from dataclasses import dataclass, field, replace
from functools import cached_property, lru_cache
from importlib import import_module
from importlib.util import find_spec

from django import forms
from django.apps import apps
from django.contrib.contenttypes.models import ContentType
from django.urls import NoReverseMatch, Resolver404, resolve, reverse
from django.utils.text import capfirst
from django.utils.translation import gettext_lazy as _

from dcim.models import Manufacturer
from netbox.registry import registry
from netbox.views.generic import BulkImportView
from utilities.permissions import get_permission_for_model

#: Shown first. The rest is listed under "Other types".
MAIN_TYPES = (
    'dcim.device', 'virtualization.virtualmachine', 'dcim.interface', 'virtualization.vminterface', 'ipam.ipaddress',
    'ipam.prefix', 'ipam.vlan', 'dcim.rack', 'dcim.site', 'dcim.location',
)
#: Accounts and passwords do not belong in a spreadsheet.
EXCLUDED_APPS = ('users', 'account', 'netbox_import')
#: Types of those apps that a row can refer to. They can be added with the row, see addable_type().
OWNERS = ('users.owner', 'users.ownergroup')
#: Form fields that are not data.
EXCLUDED_FIELDS = ('_init_time', 'changelog_message', 'id')

#: A field is looked up within these others, so it can only be found once they are right.
SCOPES = {
    'location': ('site',),
    'rack': ('site', 'location'),
    'parent': ('site', 'device', 'virtual_machine'),
    'device_type': ('manufacturer',),
    'module_type': ('manufacturer',),
    'device_bay': ('parent',),
    'interface': ('device', 'virtual_machine'),
    'bridge': ('device', 'virtual_machine'),
    'lag': ('device',),
    'vlan': ('vlan_group', 'vlan_site'),
    'untagged_vlan': ('vlan_group',),
}

#: The type of the plugin netbox-lifecycle. One object has the dates of one device type or module type.
LIFECYCLE = 'netbox_lifecycle.hardwarelifecycle'
#: Its dates and texts. They can also be columns of a list of devices, with this prefix. See lifecycle.py.
LIFECYCLE_DATES = ('end_of_sale', 'end_of_maintenance', 'end_of_security', 'last_contract_attach',
                   'last_contract_renewal', 'end_of_support')
LIFECYCLE_TEXTS = ('notice', 'documentation')
LIFECYCLE_PREFIX = 'lifecycle_'

#: Columns shown first in the list of rows.
SHOW_FIRST = ('name', 'address', 'prefix', 'vid', 'model', 'device', 'virtual_machine', 'role', 'device_type', 'type',
              'site', 'cluster', 'location', 'rack', 'position', 'status', 'mgmt_ip', 'mgmt_dns', 'vrf', 'serial',
              'asset_tag')


@dataclass(frozen=True)
class MatchRule:
    """How to find the NetBox object that a row is about."""
    key: str
    label: str
    #: Must have a value in the row.
    required: tuple
    #: Narrow the search when the row has a value for them.
    narrow: tuple = ()
    #: Compared even when blank: no VRF means the global table.
    exact: tuple = ()
    #: Take the place of `required` when the row has no value for that.
    instead: tuple = ()

    def required_in(self, record):
        """The fields that identify this row."""
        return self.instead if self.instead and not record.get(self.required[0]) else self.required


MATCH_RULES = {
    'dcim.device': (
        MatchRule('name', _('Name and site'), ('name',), ('site', 'tenant')),
        MatchRule('serial', _('Serial number'), ('serial',)),
        MatchRule('asset_tag', _('Asset tag'), ('asset_tag',)),
    ),
    'virtualization.virtualmachine': (
        MatchRule('name', _('Name, with site and cluster if given'), ('name',), ('site', 'cluster', 'tenant')),
        MatchRule('serial', _('Serial number'), ('serial',)),
    ),
    'ipam.ipaddress': (MatchRule('address', _('Address and VRF'), ('address',), (), ('vrf',)),),
    'ipam.prefix': (MatchRule('prefix', _('Prefix and VRF'), ('prefix',), (), ('vrf',)),),
    LIFECYCLE: (MatchRule('hardware', _('Device type or module type'), ('device_type',), instead=('module_type',)),),
    'ipam.vlan': (MatchRule('vid', _('VLAN ID, with group and site if given'), ('vid',), ('group', 'site')),),
}

#: For other types: the first of these fields that the type has.
KEY_FIELDS = ('name', 'model', 'cid', 'asn', 'prefix', 'mac_address', 'label')
#: These narrow the search. The first group is required where the field is.
NARROW_FIELDS = ('device', 'virtual_machine', 'manufacturer', 'provider', 'site', 'location', 'group', 'vrf', 'rir')


@dataclass
class Field:
    """One NetBox field that a column can be matched to."""
    name: str
    label: str
    kind: str
    required: bool = False
    form_field: object = None
    help_text: str = ''
    #: False for what this plugin adds, such as the management IP address.
    native: bool = True
    #: Heading in the list of fields, for fields that belong to another object than the row.
    group: str = ''
    choices: list = field(default_factory=list)

    @property
    def is_value(self):
        """False for what can only come from a file: the ID of an object and lists of its parts."""
        return self.kind not in ('id', 'parts')

    @property
    def model(self):
        """The related model, for a field that refers to another object."""
        queryset = getattr(self.form_field, 'queryset', None)
        return queryset.model if queryset is not None and self.kind in ('object', 'objects') else None

    @property
    def lookup(self):
        """The related model's field that the import form compares a value with."""
        return getattr(self.form_field, 'to_field_name', None) or 'pk'


def _kind(model, name, form_field):
    if model._meta.label_lower == 'ipam.ipaddress' and name == 'address':
        return 'address'
    if isinstance(form_field, (forms.ModelMultipleChoiceField, forms.ModelChoiceField)):
        if form_field.queryset.model is ContentType:
            return 'text'  # written as app.model; NetBox's form reads it
        return 'objects' if isinstance(form_field, forms.ModelMultipleChoiceField) else 'object'
    if isinstance(form_field, forms.MultipleChoiceField):
        return 'text'
    if isinstance(form_field, forms.ChoiceField):
        return 'choice'
    if isinstance(form_field, (forms.BooleanField, forms.NullBooleanField)):
        return 'boolean'
    if isinstance(form_field, (forms.DecimalField, forms.FloatField)):
        return 'decimal'
    if isinstance(form_field, forms.IntegerField):
        return 'integer'
    if isinstance(form_field, forms.DateTimeField):
        return 'datetime'
    if isinstance(form_field, forms.DateField):
        return 'date'
    return 'text'


class ImportType:
    """One type of object, with NetBox's import view for it."""

    def __init__(self, view_class, user=None):
        self.view_class = view_class
        self.user = user
        self.model = view_class.queryset.model
        self.label = self.model._meta.label_lower

    def __str__(self):
        return capfirst(str(self.model._meta.verbose_name_plural))

    @property
    def singular(self):
        return self.model._meta.verbose_name

    @property
    def plural(self):
        return self.model._meta.verbose_name_plural

    def can_add(self, user):
        return user.has_perm(get_permission_for_model(self.model, 'add'))

    @property
    def has_management(self):
        """Devices and virtual machines can get their IP address from the same row."""
        return self.label in ('dcim.device', 'virtualization.virtualmachine')

    @property
    def has_mac(self):
        return self.has_management or self.label in ('dcim.interface', 'virtualization.vminterface')

    @cached_property
    def fields(self):
        """{name: Field}, in the order of NetBox's form."""
        found = {}
        for name, form_field in self.view_class.model_form().fields.items():
            if name in EXCLUDED_FIELDS or form_field.widget.is_hidden:
                continue
            label = capfirst(str(form_field.label or name.replace('_', ' ')))
            kind = _kind(self.model, name, form_field)
            choices = []
            if kind == 'choice':
                choices = [(str(value), str(text)) for value, text in form_field.choices if value not in ('', None)]
            found[name] = Field(name, label, kind, form_field.required, form_field, str(form_field.help_text or ''),
                                choices=choices)
        if self.has_management:
            found['mgmt_ip'] = Field('mgmt_ip', _('Management IP address'), 'address', native=False)
            # NetBox has DNS names on IP addresses only, not on devices or interfaces.
            found['mgmt_dns'] = Field('mgmt_dns', _('DNS name'), 'dns', native=False)
            found['mgmt_mac'] = Field('mgmt_mac', _('MAC address'), 'mac', native=False)
            found['mgmt_interface'] = Field('mgmt_interface', _('Management interface name'), 'text', native=False)
        elif self.has_mac:
            found['mac_address'] = Field('mac_address', _('MAC address'), 'mac', native=False)
        if self.label == 'dcim.device':
            found.update(_lifecycle_fields(self.user))
        elif self.label == LIFECYCLE and 'manufacturer' not in found:
            # Its form finds a device type by the model only, but several manufacturers can have the same model.
            by_name = forms.ModelChoiceField(Manufacturer.objects.all(), to_field_name='name', required=False)
            found = {'manufacturer': Field('manufacturer', _('Manufacturer'), 'object', form_field=by_name,
                                           native=False), **found}
        for name in self.view_class.related_object_forms:
            found[name] = Field(name, capfirst(name.replace('-', ' ')), 'parts', native=False)
        found['id'] = Field('id', _('NetBox ID'), 'id', native=False)
        return found

    @property
    def match_rules(self):
        if rules := MATCH_RULES.get(self.label):
            return rules
        key = next((name for name in KEY_FIELDS if name in self.fields), None)
        if key is None:
            return ()
        others = [name for name in NARROW_FIELDS if name in self.fields and name != key]
        required = [name for name in others if name in ('device', 'virtual_machine') and self.fields[name].required]
        narrow = tuple(name for name in others if name not in required)
        labels = [str(self.fields[name].label) for name in (key, *required)]
        label = _(' and ').join([labels[0], *(text.lower() for text in labels[1:])])
        return (MatchRule(key, label, (key, *required), narrow),)

    def match_rule(self, key):
        rules = self.match_rules
        return next((rule for rule in rules if rule.key == key), rules[0] if rules else None)

    def column_order(self, names):
        """Which of these fields the list of rows shows, most useful first."""
        order = {name: index for index, name in enumerate(dict.fromkeys((*SHOW_FIRST, *self.fields)))}
        return sorted(names, key=lambda name: order.get(name, len(order)))


def has_fixed_type(view_class):
    """
    False for an import page that serves several types, such as the one of a
    plugin for custom objects. Its model and form are only known per request.
    """
    return view_class.queryset is not None and view_class.model_form is not None


def _lifecycle_fields(user):
    """The fields of a hardware lifecycle, for a list of devices. None without netbox-lifecycle or the permission."""
    source = get_type(LIFECYCLE)
    if source is None or user is not None and not any(
            user.has_perm(get_permission_for_model(source.model, action)) for action in ('add', 'change')):
        return {}
    found = {}
    for name in (*LIFECYCLE_DATES, *LIFECYCLE_TEXTS):
        if info := source.fields.get(name):
            # "Documentation" alone could be about the device.
            label = info.label if name in LIFECYCLE_DATES else _('Lifecycle {name}').format(name=info.label.lower())
            found[LIFECYCLE_PREFIX + name] = replace(
                info, name=LIFECYCLE_PREFIX + name, label=label, required=False, native=False,
                group=_('Hardware Lifecycle Of The Device Type'))
    return found


def get_type(label, user=None):
    """
    The ImportType of 'app.model', or None. With `user`, its fields are those
    that this user may import.
    """
    label = str(label)
    return None if label.partition('.')[0] in EXCLUDED_APPS else _import_type(label, user)


def addable_type(label):
    """
    The ImportType of an object that a row refers to and that can be added with
    it, or None. An owner is one, although a file of owners is not imported here.
    """
    return _import_type(label) if label in OWNERS else get_type(label)


@lru_cache(maxsize=None)
def related_labels(label):
    """{field: 'app.model'} of an addable type, for the fields that refer to another object."""
    import_type = addable_type(label)
    return {name: info.model._meta.label_lower for name, info in import_type.fields.items()
            if info.model is not None} if import_type else {}


def _import_type(label, user=None):
    view_class = _import_view(label)
    return ImportType(view_class, user) if view_class and has_fixed_type(view_class) else None


@lru_cache(maxsize=None)
def _import_view(label):
    """The class behind a type's import page. The same as long as NetBox runs."""
    app, _dot, model = label.partition('.')
    if app in apps.app_configs:
        # Views register themselves. A background worker has not loaded them yet, and loading all addresses is slow.
        module = f'{apps.get_app_config(app).name}.views'
        if find_spec(module):
            import_module(module)
    if model not in registry['views'].get(app, {}):
        return None
    for view in registry['views'][app][model]:
        if view['name'] == 'bulk_import' and issubclass(view['view'], BulkImportView):
            return view['view']
    # Some pages are only in the URLs, such as the one for virtual circuit terminations.
    try:
        view_class = getattr(resolve(reverse(f'{app}:{model}_bulk_import')).func, 'view_class', None)
    except (NoReverseMatch, Resolver404):
        return None
    return view_class if view_class and issubclass(view_class, BulkImportView) else None


def part_names():
    """Names of the lists that a record can hold, such as the interfaces of a device type."""
    return {name for models in registry['views'].values() for views in models.values() for view in views
            if view['name'] == 'bulk_import' and issubclass(view['view'], BulkImportView)
            for name in view['view'].related_object_forms}


def available_types(user):
    """Types this user may add, as [(group, [(label, name)])] for a select."""
    found = {}
    for app, models in registry['views'].items():
        for model in models:
            import_type = get_type(f'{app}.{model}')
            if import_type and import_type.can_add(user):
                found[import_type.label] = str(import_type)
    # Devices and virtual machines both have "Interfaces". The name of the app tells them apart.
    names = list(found.values())
    for label, name in found.items():
        if names.count(name) > 1:
            found[label] = f'{name} ({apps.get_app_config(label.split(".")[0]).verbose_name})'
    main = [(label, found.pop(label)) for label in MAIN_TYPES if label in found]
    others = sorted(found.items(), key=lambda item: item[1])
    return [(_('Common Types'), main), (_('Other Types'), others)]
