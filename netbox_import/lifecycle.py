"""
Hardware lifecycle dates, such as the end of support, when the plugin
netbox-lifecycle is installed.

That plugin keeps one object with dates for each device type or module type.
They can be imported in two ways:

- From a list of models, as a type of its own. Its form looks for the model
  alone, so the manufacturer is added here.
- From columns in a list of devices. The dates go to the type of the device.
  Many rows share one, so they must agree on every date.

netbox-lifecycle is never imported, only looked up in NetBox.
"""
from collections import Counter

from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.utils.translation import gettext as _

from . import values
from .access import error_text, save
from .import_types import LIFECYCLE, LIFECYCLE_DATES, LIFECYCLE_PREFIX, LIFECYCLE_TEXTS, get_type
from .rowdata import Problem

#: The fields in a list of devices.
DEVICE_FIELDS = tuple(LIFECYCLE_PREFIX + name for name in (*LIFECYCLE_DATES, *LIFECYCLE_TEXTS))


def names_in(record):
    """The lifecycle fields among the fields of a list of devices."""
    return [name for name in DEVICE_FIELDS if name in record]


class LifecycleWriter:
    """The lifecycle columns in a list of devices."""

    def __init__(self, user, import_type, fixes, change):
        """`change` saves an object that exists. It returns False when the change waits for approval."""
        self.user = user
        self.fields = import_type.fields
        self.fixes = fixes
        self.change = change
        self._before = {}      # {device type: {field: text}} from before this check or import
        self._waiting = set()  # what waits for approval already: (device type, field, value)

    def prepare(self, rows):
        """
        Read the values of [((manufacturer, model), RowData)], and report
        device types with several values for one field. Returns the number of
        device types that have a value.
        """
        found = {}
        for device_type, data in rows:
            for name in names_in(data.record):
                self._read(data, name)
                if device_type and name in data.record:
                    found.setdefault((name, *device_type), []).append(data)
        for (name, *device_type), shared in found.items():
            counts = Counter(data.record[name] for data in shared)
            if len(counts) < 2:
                continue
            chosen = self.fixes.lifecycle.get((name, *device_type))
            if chosen is not None:
                for data in shared:
                    data.record[name] = chosen
                continue
            problem = Problem('lifecycle', name, scope=tuple(device_type), details={
                'values': [list(item) for item in counts.most_common()]})
            for data in shared:
                data.problems.append(problem)
        return len({key[1:] for key in found})

    def _read(self, data, name):
        """Write a value the way NetBox does, so that equal dates are equal texts."""
        text = data.record[name]
        try:
            data.record[name] = str(self.fields[name].form_field.clean(text))
        except ValidationError as exc:
            del data.record[name]
            text = data.original.get(name, text)
            message = values.not_a_date(text) if self.fields[name].kind == 'date' else error_text(exc)
            data.problems.append(Problem('value', name, text, message=message))

    def write(self, device_type, record, message):
        """
        Give the device type what a row says. Returns {field: earlier text} of
        everything that this check or import changes, also when an earlier row
        has saved it already.
        """
        model = get_type(LIFECYCLE).model
        kind = ContentType.objects.get_for_model(device_type)
        found = model.objects.filter(assigned_object_type=kind, assigned_object_id=device_type.pk).first()
        before = self._before.setdefault(device_type.pk, {
            name: _text(getattr(found, name.removeprefix(LIFECYCLE_PREFIX), None)) for name in DEVICE_FIELDS})
        names = names_in(record)
        changed = {name for name in names
                   if _text(getattr(found, name.removeprefix(LIFECYCLE_PREFIX), None)) != record[name]
                   and (device_type.pk, name, record[name]) not in self._waiting}
        if changed:
            obj = found or model(assigned_object=device_type)
            if found:
                obj.snapshot()
            obj._changelog_message = message
            for name in changed:
                setattr(obj, name.removeprefix(LIFECYCLE_PREFIX), self.fields[name].form_field.clean(record[name]))
            if not found:
                save(self.user, obj)
            elif not self.change(obj):
                self._waiting |= {(device_type.pk, name, record[name]) for name in changed}
        return {name: before[name] for name in names if before[name] != record[name]}


def _text(value):
    return '' if value is None else str(value)


# The type of its own

def narrow(form, record):
    """Look for the device type or module type of the manufacturer in the row."""
    if maker := record.get('manufacturer'):
        for name in {'device_type', 'module_type'} & set(form.fields):
            form.fields[name].queryset = form.fields[name].queryset.filter(manufacturer__name=maker)


def hardware_error(record):
    """What is wrong with the device type and module type of a row, or None."""
    given = [name for name in ('device_type', 'module_type') if record.get(name)]
    if not given:
        return _('The device type or module type is missing')
    if len(given) > 1:
        return _('A row cannot have both a device type and a module type')
    return None


def keep_hardware(record, instance):
    """A row that was found by its ID does not have to name the device type or module type. The form needs it."""
    hardware = instance.assigned_object
    if hardware is not None and not record.get('device_type') and not record.get('module_type'):
        record[hardware._meta.model_name.replace('type', '_type')] = hardware.model
        record['manufacturer'] = hardware.manufacturer.name
