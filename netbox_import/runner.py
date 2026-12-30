"""
Checking and importing rows.

A check is a rehearsal: it saves every row exactly as an import would, looks
at what happened, and then rolls everything back. So a row that is shown as
ready really can be saved, also when it depends on another row of the file.

Each row has its own savepoint. One bad row never stops the others.
"""
import hashlib
import json
import logging
import time
import uuid
from collections import Counter
from decimal import Decimal

from django.contrib.messages.storage.fallback import FallbackStorage
from django.core.exceptions import FieldDoesNotExist, PermissionDenied, ValidationError
from django.db import DatabaseError, router, transaction
from django.utils import timezone
from django.utils.translation import gettext as _
from rq.timeouts import JobTimeoutException

from dcim.models import Device, DeviceType, Rack
from extras.choices import CustomFieldUIEditableChoices
from extras.models import CustomField
from ipam.models import IPAddress
from netbox.context import events_queue
from utilities.exceptions import AbortRequest
from utilities.forms.utils import restrict_form_fields

from . import (  # noqa: F401 (hooks works by itself)
    additions,
    approvals,
    fixes,
    freshness,
    hooks,
    lifecycle,
    masks,
    prefixes,
    undo,
    values,
    words,
)
from .access import error_text, may, require
from .choices import ImportStatusChoices, RowStateChoices
from .groups import Groups
from .import_types import LIFECYCLE, SCOPES, get_type
from .known import Known
from .management_ip import AddressTaken, ManagementWriter, taken_text
from .models import Import, ImportRow, SavedMatch
from .progress import set_progress
from .rowdata import Problem, RowBuilder, add_slug, remark_problem, scope_of
from .taken import TakenNames

#: Fields that stand for the same object under another attribute.
ATTRIBUTES = {
    ('dcim.device', 'manufacturer'): 'device_type.manufacturer',
    ('ipam.ipaddress', 'interface'): 'assigned_object',
}
#: Taken from the existing object when the row leaves them blank, because other fields are searched within them.
CONTEXT = {
    'dcim.device': {'site': 'site', 'manufacturer': 'device_type.manufacturer'},
    'dcim.rack': {'site': 'site'},
    'dcim.moduletype': {'manufacturer': 'manufacturer'},
}
#: Fields whose errors only follow from an error in one of these others.
FOLLOWS = {
    'position': ('site', 'location', 'rack', 'manufacturer', 'device_type'),
    'face': ('site', 'location', 'rack', 'manufacturer', 'device_type'),
}
#: Many-to-many fields that an import adds to. It never removes a tag.
ADDED_TO = ('tags',)
#: Remark on parts, such as interfaces, in the row of an object that exists.
ONLY_NEW = 'only_new'
#: Remark on a DNS name in a row without an IP address.
NO_ADDRESS = 'no_address'

logger = logging.getLogger('netbox.plugins.netbox_import')

STATES = RowStateChoices
#: Rows in these states are not checked again as long as nothing about them changes...
CHECKED_STATES = (STATES.NEW, STATES.CHANGE, STATES.SAME, STATES.SKIPPED)
#: ...and the last check of all rows is not older than this. Changes in NetBox are found earlier, see freshness.py.
TRUST_SECONDS = 1800

#: Other users keep working during an import. Ask again after this time which names and addresses are taken.
LOOK_UP_SECONDS = 5
#: A check that the user has overtaken with another change stops after this time.
ASK_SECONDS = 1


class _RollBack(Exception):
    """Ends a transaction without keeping anything."""


class _Replaced(Exception):
    """Ends a check that has not seen the latest change of the user."""


class RowFailed(Exception):
    def __init__(self, problems):
        self.problems = problems
        super().__init__()


def get_attribute(obj, path):
    for part in path.split('.'):
        obj = getattr(obj, part, None)
        if obj is None:
            return None
    return obj


class Runner:
    def __init__(self, import_, request, save=False, job=None):
        """job: this check runs while the user keeps working, until the import has another job or none."""
        self.import_ = import_
        self.job = job
        self.started = time.time()
        self.request = request
        self.user = request.user
        self.save = save
        self.type = get_type(import_.object_type.model_class()._meta.label_lower)
        self.view = self.type.view_class()
        self.options = import_.options
        self.fixes = fixes.Fixes(import_.fixes)
        self.masks = masks.Masks(self.user, self.options.get('mask') != 'host', self.fixes.masks, self.fixes.prefixes)
        self.builder = RowBuilder(import_, self.type, self.fixes, self.masks)
        self.groups = Groups(self.type, self.user)
        if save:
            # Only the good rows are imported. The problems of the others stay on the page.
            self.groups.keep(import_.check_result.get('groups', []))
        self.using = router.db_for_write(self.type.model)
        self.known = Known(self.using, is_check=not save)
        self.batch_id = str(uuid.uuid4())
        self.management = ManagementWriter(
            self.user, self.options, self.masks.vrf(self.options.get('mgmt_vrf')), self.known, self.batch_id)
        self.lifecycle = lifecycle.LifecycleWriter(self.user, self.type, self.fixes, self.management.change)
        self.rule = self.type.match_rule(self.options.get('match_by'))
        self.notes = Counter()
        self.mask_prefixes = Counter()
        self.no_prefix = Counter()
        self.networks = []  # without a prefix, see prefixes.missing()
        self.names = TakenNames()
        self.added = []  # new objects that rows refer to
        self.all_checked = import_.check_result.get('all_checked', 0)
        self._ask_again = 0  # when to ask again if this check is still wanted
        self._look_again = 0  # when to ask again what is taken
        self._known = {}
        self._defaults = None

    # The whole file

    def run(self):
        """Check or import every open row, and store the outcome."""
        queue = events_queue.get()
        # Other plugins may add a message for every row, also during a check. The result page says it once.
        shown_messages = getattr(self.request, '_messages', None)
        self.request._messages = FallbackStorage(self.request) if hasattr(self.request, 'session') else None
        try:
            # The objects can be in another database than the import itself. A check rolls back both.
            with transaction.atomic(), transaction.atomic(using=self.using):
                # A second click or another user waits here and then finds nothing left to do.
                # A check that runs while the user works must not keep them waiting.
                if self.job is None:
                    Import.objects.select_for_update().only('pk').get(pk=self.import_.pk)
                rows = list(self.import_.rows.exclude(state__in=STATES.DONE).order_by('number'))
                if self.save:
                    rows = [row for row in rows if row.state in STATES.READY]
                with approvals.batch(self.batch_id), self.known.active():
                    self._rows(rows)
                if not self.save:
                    raise _RollBack()
                self._store(rows)
        except _RollBack:
            # The rehearsal must not send webhooks or notifications.
            if queue is not None:
                queue.clear()
            with transaction.atomic():
                if self.job is None or self._is_current(lock=True):
                    self._store(rows)
        except _Replaced:
            if queue is not None:
                queue.clear()
        finally:
            self.request._messages = shown_messages

    def _is_current(self, lock=False):
        """False when the user has changed something since this check started, so that nobody needs its outcome."""
        found = Import.objects.filter(pk=self.import_.pk, job=self.job)
        # Counted by the database, because known.py answers other questions from memory.
        return bool(found.select_for_update().values_list('pk', flat=True)) if lock else found.count() > 0

    def _rows(self, rows):
        built = [self.builder.build(row) for row in rows]
        active = [data for data in built if not self._is_skipped(data.row)]
        if self.fixes.rack_location:
            self._use_rack_locations(active)
        self._find_duplicates(active)
        self._create_missing(active)
        self._prepare_lifecycle(active)
        todo = built if self.save else self._not_checked_yet(built)
        for count, data in enumerate(todo, start=1):
            if self.job is not None and time.monotonic() > self._ask_again:
                if not self._is_current():
                    raise _Replaced()
                self._ask_again = time.monotonic() + ASK_SECONDS
            if time.monotonic() > self._look_again:
                self._look_up(todo[count - 1:])
                self._look_again = time.monotonic() + LOOK_UP_SECONDS
            self._row(data)
            self.known.after_row()
            if count % 20 == 0:
                set_progress(self.import_, count, len(todo))
        # Remarks are about the whole file, also about rows that did not have to be checked again.
        for data in built:
            self._count(data)
        self.networks = prefixes.missing([data for data in built if data.row.state != STATES.SKIPPED], self.masks)

    def _create_missing(self, active):
        """Save the new objects of this import. A new prefix can belong to a new site, so prefixes come last."""
        wanted = prefixes.used_by(self.fixes.prefixes, active) if self.save else self.fixes.prefixes
        additions.create(self.import_.fixes, self.request, self.type, built=active if self.save else None,
                         sites={fix['site'] for fix in wanted}, added=self.added)
        for fix, error in prefixes.create(wanted, self.user, self.masks):
            # The addresses must not be imported as if their prefix existed.
            message = _('Prefix {prefix} cannot be added: {error}').format(prefix=fix['prefix'], error=error)
            for data in prefixes.rows_of(fix, active):
                name = 'mgmt_ip' if 'mgmt_ip' in data.record else 'address'
                data.problems.append(Problem('other', name, fix['prefix'], message=message))

    def _prepare_lifecycle(self, built):
        """Read the lifecycle dates of the device types, and find device types with different ones."""
        built = [data for data in built if lifecycle.names_in(data.record)]
        if not built:
            return
        self._look_up([data for data in built if not data.record.get('device_type')])
        self.notes['lifecycle'] = self.lifecycle.prepare([(self._device_type_of(data), data) for data in built])

    def _device_type_of(self, data):
        """(manufacturer, model) of the device in a row, or None."""
        record = self._form_record(data)
        self._canonical(record)
        if record.get('device_type'):
            return record.get('manufacturer', ''), record['device_type']
        self._form = None
        try:
            device = self._existing(data, record)
        except RowFailed:
            return None  # reported when the row is saved
        return (device.device_type.manufacturer.name, device.device_type.model) if device else None

    def _look_up(self, built):
        """Ask for many rows at once which of their names and addresses NetBox has already. Returns those."""
        found = set()
        if names := self._names_of(built):
            found |= self.names.look_up(self.type.model, names)
        if self.type.has_management:
            found |= self.management.taken.look_up(self._addresses_of(built))
        return found

    def _names_of(self, built):
        if self.rule is None or 'name' not in self.rule.required:
            return set()
        # A device can be in NetBox with the domain that the clean-up removes.
        return {name for data in built if data.record.get('name')
                for name in (data.record['name'], data.uncleaned.get('name')) if name}

    @staticmethod
    def _addresses_of(built):
        return {network.ip for data in built for network, _given in data.addresses}

    def _not_checked_yet(self, built):
        """
        The rows a check has to go through: those that had a problem or whose
        values have changed. Saving is slow, and most fixes concern few rows.
        """
        fields = {name for data in built for name in data.record}
        depends = any(self.type.fields[name].model is self.type.model for name in fields)
        last = self.import_.check_result.get('time', 0)
        self.all_checked = self.import_.check_result.get('all_checked', last)
        trust = not depends and self.all_checked > self.started - TRUST_SECONDS and \
            not freshness.is_related_changed(self.type, last)
        if not trust:
            self.all_checked = self.started
        changed = self._changed_in_netbox(built, last) if trust else set()
        basis = json.dumps([self.options, self.user.pk], sort_keys=True)
        todo, racks = [], set()
        for data in built:
            before, data.row.checked = data.row.checked, self._fingerprint(data, basis)
            if not trust or data.row.number in changed or data.row.checked != before or \
                    data.row.state not in CHECKED_STATES:
                todo.append(data)
                racks.add(self._rack(data))
        # Devices of the same file can be in each other's way, so a rack is checked as a whole.
        racks.discard(None)
        numbers = {data.row.number for data in todo}
        return [data for data in built if data.row.number in numbers or self._rack(data) in racks]

    def _changed_in_netbox(self, built, since):
        """Numbers of the rows whose object was changed or added in NetBox after the last check."""
        changed = freshness.changed_objects(self.type, since)
        new = [data for data in built if data.row.state == STATES.NEW]
        if changed and (self.rule is None or 'name' not in self.rule.required):
            # Without names there is no quick way to see which rows the new objects are about.
            return {data.row.number for data in built
                    if data.row.state == STATES.NEW or data.row.object_id in changed}
        found = self._look_up(new) if new else set()
        return {data.row.number for data in built if data.row.state != STATES.NEW and data.row.object_id in changed} | {
            data.row.number for data in new
            if found.intersection(self.names.keys(self._names_of([data])) | self._addresses_of([data]))}

    def _fingerprint(self, data, basis):
        parts = [basis, data.record, data.comments, [str(item) for item in data.addresses], data.vlan_name,
                 self._is_skipped(data.row),
                 [self.groups.key(problem) for problem in data.problems],
                 # Another new object matters only to the rows that use it.
                 [fix['id'] for fix in additions.used_by(self.fixes.additions, self.type, [data])]]
        return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()

    @staticmethod
    def _rack(data):
        record = data.record
        return (record.get('site'), record['rack']) if record.get('rack') and record.get('position') else None

    def _is_skipped(self, row):
        return row.skip or row.number in self.fixes.skipped

    def _row(self, data):
        row = data.row
        before = row.preview
        row.problems, row.preview = [], {}
        data.interface_name = ''
        if self._is_skipped(row):
            row.state = STATES.SKIPPED
            self._preview(data)
            for name, shown in row.preview.items():
                # What the last check found out stays, so that the row keeps its height in the list.
                if before.get(name, {}).get('text') == shown['text']:
                    shown.update({**before[name], **shown})
            return
        free = self.names.free(self._names_of([data])) | self.management.taken.free(self._addresses_of([data]))
        problems = self._try(data)
        if problems and not data.problems and free and free & self._look_up([data]):
            # Another user has added the same name or address a moment ago. Now the row can take that into account.
            problems = self._try(data)
        if problems:
            self._failed(data, problems)

    def _try(self, data):
        """Save one row, or nothing of it. Returns its problems."""
        row = data.row
        # Every row collects its own events. Those of a failed row are dropped.
        queue = events_queue.get()
        token = events_queue.set({})
        try:
            try:
                with transaction.atomic(using=self.using):
                    row.state = self._write(data)
                kept = events_queue.get()
            finally:
                events_queue.reset(token)
            if queue is not None:
                merge_events(queue, kept)
            return []
        except RowFailed as exc:
            return exc.problems
        except JobTimeoutException:
            raise  # ends the whole job, not only this row
        except AddressTaken as exc:
            return [Problem('taken', 'mgmt_ip', str(exc.address), message=taken_text(exc))]
        except PermissionDenied as exc:
            return [Problem('permission', message=error_text(exc))]
        except (ValidationError, AbortRequest, DatabaseError) as exc:
            return [Problem('other', message=error_text(exc))]
        except Exception as exc:
            # The forms of some types fail on unusual rows instead of reporting an error.
            logger.warning('Row %s of import %s failed', row.number, self.import_.pk, exc_info=True)
            return [Problem('other', message=error_text(exc))]

    def _failed(self, data, problems):
        data.row.state = STATES.PROBLEM
        data.row.object_id = None
        data.row.problems = [
            {'key': self.groups.add(problem, data), 'field': problem.field} for problem in problems
        ]
        self._preview(data)

    # One row

    @staticmethod
    def _form_record(data):
        """The values for NetBox's import form."""
        others = {'id', 'mgmt_ip', 'mgmt_dns', 'mgmt_mac', 'mgmt_interface', 'mac_address', *data.parts,
                  *lifecycle.names_in(data.record)}
        return {name: text for name, text in data.record.items() if name not in others}

    def _write(self, data):
        """Save one row. Returns its state, or raises RowFailed."""
        record = self._form_record(data)
        self._canonical(record)
        self._form = None
        instance = self._existing(data, record)
        is_new = instance is None
        if not is_new and self.options.get('existing') == 'skip':
            data.notes['name'] = 'exists'
            self._preview(data, instance)
            return STATES.SKIPPED
        if is_new:
            # The form of the search is still unused, and making one takes time.
            form = self._new_form(record)
            instance = self.known.new(form.instance)
            self.names.without_name_rules(instance)
            self._new_defaults(record)
            record.update(data.parts)
        else:
            require(self.user, instance, 'change')
            instance.snapshot()
            self._keep_existing(data, record, instance)
            data.notes.update(dict.fromkeys(data.parts, ONLY_NEW))
        self._keep_dns_name(data, record, instance)
        instance._changelog_message = f'Import: {self.import_.name}'[:200]

        before = {} if is_new else self._shown_values(data, instance)
        last_request = approvals.last_request(self.batch_id)
        if not is_new:
            logged = self.known.logged
            form = self._make_form(record, instance)
            # Only what the file says is changed.
            for name in [name for name in form.fields if name not in record]:
                del form.fields[name]
        is_valid = form.is_valid()
        if data.problems or not is_valid:
            if not data.problems and approvals.is_waiting(self.batch_id, last_request):
                # The approval plugin stored the change as a request instead of letting it through.
                data.row.object_id = instance.pk
                has_dns = data.record.get('mgmt_dns') and data.notes.get('mgmt_dns') != NO_ADDRESS
                if data.addresses or data.record.get('mgmt_mac') or has_dns:
                    # A device with a waiting change cannot be changed further. See approvals.follow().
                    data.notes['mgmt_ip'] = approvals.LATER
                old = self._write_lifecycle(data, instance)
                self._preview(data, instance)
                self._preview_lifecycle(data, old, is_new)
                if self.save:
                    data.row.requests = approvals.requests_since(self.batch_id, last_request)
                    return STATES.WAITING
                return STATES.CHANGE
            raise RowFailed(self._problems(data, form, record))
        for name in ADDED_TO:
            if is_new and not form.cleaned_data.get(name):
                form.cleaned_data.pop(name, None)  # a new object has nothing to remove
            elif not is_new and name in form.cleaned_data:
                form.cleaned_data[name] = form.cleaned_data[name] | form.fields[name].queryset.filter(
                    pk__in=getattr(instance, name).values('pk'))
        if data.parts and is_new:
            # Also saves the parts, as NetBox's own import page does.
            obj = self.view._save_object(form, self.request, data.row.number)
        else:
            obj = self.view.save_object(form, self.request)
        self.names.add(getattr(obj, 'name', None) or '')
        require(self.user, obj, 'add' if is_new else 'change')
        if self.type.has_management:
            self.management.write(obj, data, is_new)
        elif mac := data.record.get('mac_address'):
            # Loaded again: NetBox takes a second save of a new component for a move to another device.
            self.management.mac(self.type.model.objects.get(pk=obj.pk), mac)

        old = self._write_lifecycle(data, obj)

        data.row.object_id = obj.pk
        self._preview(data, obj, before)
        self._preview_lifecycle(data, old, is_new)
        if data.old_dns and (any(data.old_dns) or not is_new):
            data.row.preview['mgmt_dns']['old'] = ', '.join(filter(None, dict.fromkeys(data.old_dns)))[:200]
        if approvals.is_waiting(self.batch_id, last_request):
            if self.save:
                data.row.requests = approvals.requests_since(self.batch_id, last_request)
                return STATES.WAITING
            return STATES.NEW if is_new else STATES.CHANGE
        if self.save:
            return STATES.IMPORTED
        if is_new:
            return STATES.NEW
        return STATES.CHANGE if old or self.known.logged > logged else STATES.SAME

    def _keep_dns_name(self, data, record, instance):
        """
        NetBox has DNS names on IP addresses only. Without an address in the
        row, the name goes to the primary address that the object has. If there
        is none, or the row is about another address, it is kept in Comments.
        """
        name = data.record.get('mgmt_dns')
        if not name or data.addresses:
            return
        if instance.pk and self.management.primary_of(instance) and not data.address_left_out:
            return
        data.notes['mgmt_dns'] = NO_ADDRESS
        line = f'{self.builder.names.get("mgmt_dns") or self.type.fields["mgmt_dns"].label}: {name}'
        comments = record.get('comments', instance.comments or '')
        if line not in comments:
            record['comments'] = '\n\n'.join(filter(None, [comments.rstrip(), line]))

    def _write_lifecycle(self, data, obj):
        """Save the lifecycle dates of the device's type. Returns {field: value before this import} of changed ones."""
        if not lifecycle.names_in(data.record):
            return {}
        return self.lifecycle.write(obj.device_type, data.record, obj._changelog_message)

    @staticmethod
    def _preview_lifecycle(data, old, is_new):
        for name, text in old.items():
            if text or not is_new:
                data.row.preview[name]['old'] = text[:200]

    def _make_form(self, record, instance=None):
        form = self.view.model_form(data=record, instance=instance)
        restrict_form_fields(form, self.user)
        if self.type.label == LIFECYCLE:
            lifecycle.narrow(form, record)
        self.known.remember_choices(form)
        _report_value_errors(form)
        return form

    def _new_form(self, record):
        """The form for a new object with the values of the current row."""
        if self._form is None:
            self._form = self._make_form(record)
        return self._form

    def _canonical(self, record):
        """
        Write related objects the way the import form expects them. Files also
        use slugs and part numbers, and tags by name instead of slug.
        """
        for name, text in record.items():
            info = self.type.fields[name]
            if info.model is None:
                continue
            if info.kind == 'objects':
                record[name] = ','.join(self._known_as(info, item) for item in text.split(','))
            else:
                record[name] = self._known_as(info, text)
        if 'device_type' in record and 'manufacturer' in self.type.fields and not record.get('manufacturer'):
            # The model alone is enough when only one manufacturer has it.
            key = ('manufacturer', record['device_type'])
            if key not in self._known:
                names = set(DeviceType.objects.restrict(self.user, 'view').filter(
                    model=record['device_type']).values_list('manufacturer__name', flat=True))
                self._known[key] = names.pop() if len(names) == 1 else ''
            if self._known[key]:
                record['manufacturer'] = self._known[key]

    def _known_as(self, info, text):
        key = (info.name, text)
        if key not in self._known:
            self._known[key] = text
            queryset = info.model.objects.all()
            if hasattr(queryset, 'restrict'):
                queryset = queryset.restrict(self.user, 'view')
            fields = {field.name for field in info.model._meta.get_fields()}
            if not queryset.filter(**{info.lookup: text}).exists():
                for other in ('name', 'slug', 'part_number'):
                    if other in fields and other != info.lookup:
                        found = list(queryset.filter(**{other: text})[:2])
                        if len(found) == 1:
                            self._known[key] = str(getattr(found[0], info.lookup))
                            break
        return self._known[key]

    def _new_defaults(self, record):
        """What NetBox's own import does for new objects, and slugs."""
        add_slug(record, self.type.fields)
        if self._defaults is None:
            self._defaults = {
                f'cf_{field.name}': field.default for field in CustomField.objects.get_for_model(self.type.model)
                if field.ui_editable == CustomFieldUIEditableChoices.YES
            }
            # A missing yes or no field would be read as no, also where NetBox's default is yes.
            for name, info in self.type.fields.items():
                if info.kind == 'boolean' and info.native and not name.startswith('cf_'):
                    try:
                        if self.type.model._meta.get_field(name).default is True:
                            self._defaults[name] = 'true'
                    except FieldDoesNotExist:
                        pass
        for name, value in self._defaults.items():
            record.setdefault(name, value)

    # Objects that NetBox already has

    def _existing(self, data, record):
        """The object this row is about, or None for a new one."""
        if number := data.record.get('id'):
            found = self.type.model.objects.filter(pk=number).first()
            if found is None:
                raise RowFailed([Problem('other', 'id', number, message=_(
                    'No {type} with ID {id} exists in NetBox').format(type=self.type.singular, id=number))])
            return found
        if self.rule is None:
            return None
        found = self._search(self.rule, data, record)
        if not found and 'name' in self.rule.required and (full := data.uncleaned.get('name')):
            # Saved earlier with its domain. The form is made first, because it must have the new name.
            self._new_form(record)
            found = self._search(self.rule, data, {**record, 'name': full}) or found
        if found is None and self.type.has_management and not record.get('name'):
            # Without a name, anything that belongs to one device only is as good.
            found = self._search_nameless(data, record)
        if not found:
            return None
        if len(found) > 1:
            name = self.rule.required_in(record)[0]
            raise RowFailed([Problem('several', name, record.get(name, ''))])
        return found[0]

    def _search(self, rule, data, record):
        """Up to two objects that fit, or None when the row has no value to search with."""
        if 'name' in rule.required and record.get('name'):
            if record['name'] not in self.names:
                return []
        query, required = {}, rule.required_in(record)
        for name in (*required, *rule.exact, *rule.narrow):
            text = record.get(name)
            if not text:
                if name in required:
                    return None
                if name in rule.exact:
                    query[f'{name}__isnull'] = True
                continue
            info = self.type.fields[name]
            if info.kind == 'object':
                try:
                    query[name] = self._new_form(record).fields[name].clean(text)
                except ValidationError:
                    return []  # reported when the row itself is validated
            elif info.kind == 'address':
                query['address__net_host'] = str(data.addresses[0][0].ip) if data.addresses else None
            elif name == 'name':
                query['name__iexact'] = text  # NetBox does not allow names that differ in capitals only
            elif self._ignores_case(name):
                query[f'{name}__iexact'] = text
            else:
                query[name] = text
        try:
            return list(self.type.model.objects.filter(**query)[:2])
        except (ValueError, ValidationError):
            return []

    def _ignores_case(self, name):
        """True for a column whose capitals are changed. NetBox may have the value as it was in the file."""
        return self.type.fields[name].model is None and 'case' in self.options.get('cleanup', {}).get(name, {})

    def _search_nameless(self, data, record):
        objects = self.type.model.objects
        for name in ('id', 'serial', 'asset_tag'):
            if record.get(name) and name in self.type.fields:
                lookup = f'{name}__iexact' if self._ignores_case(name) else name
                if found := list(objects.filter(**{lookup: record[name]})[:2]):
                    return found
        interfaces = 'interfaces'
        if mac := data.record.get('mgmt_mac'):
            if found := list(objects.filter(**{f'{interfaces}__mac_addresses__mac_address': mac}).distinct()[:2]):
                return found
        for network, _given in data.addresses:
            for address in IPAddress.objects.filter(address__net_host=str(network.ip), vrf=self.management.vrf):
                owner = self.management.owner(address)
                if isinstance(owner, self.type.model):
                    return [owner]
        return []

    def _keep_existing(self, data, record, instance):
        """Adjust the values for an object that exists, so that nothing is lost."""
        for name in data.defaulted:
            # The value is for rows without one. This object may have its own.
            if get_attribute(instance, ATTRIBUTES.get((self.type.label, name), name)) not in (None, ''):
                record.pop(name, None)
                data.record.pop(name, None)
        for name, path in CONTEXT.get(self.type.label, {}).items():
            current = get_attribute(instance, path)
            if name not in record and current is not None:
                record[name] = str(getattr(current, self.type.fields[name].lookup))
        for name, text in record.items():
            # NetBox takes 40 instead of 40.0 for a change.
            current = getattr(instance, name, None)
            if self.type.fields[name].kind == 'decimal' and isinstance(current, Decimal) and \
                    text.replace('.', '', 1).isdecimal() and Decimal(text) == current:
                record[name] = str(current)
        if data.comments and self.options.get('comments') != 'replace' and hasattr(instance, 'comments'):
            new = [text for text in data.comments if text not in (instance.comments or '')]
            text = '\n\n'.join(filter(None, [(instance.comments or '').rstrip(), *new]))
            record['comments'] = text if new else instance.comments
        if self.type.label == LIFECYCLE:
            lifecycle.keep_hardware(record, instance)
        if self.type.label == 'ipam.ipaddress' and not data.has_mask:
            # The mask was added here. The one in NetBox is better.
            record['address'] = str(instance.address)

    # Problems

    def _problems(self, data, form, record):
        """What is wrong with a row, without errors that only follow from another one."""
        problems = list(data.problems)
        fields = data.problem_fields()
        errors = self._errors_by_field(form)
        missing = set()
        for name, found in errors.items():
            if name != '__all__' and name not in fields:
                for error in found:
                    problem = self._field_problem(name, error, data, record)
                    problems.append(problem)
                    if problem.kind == 'missing':
                        missing.add(name)
        with_errors = {problem.field for problem in problems}
        for name, others in FOLLOWS.items():
            if with_errors.intersection(others):
                problems = [problem for problem in problems if problem.field != name]
        if conflict := self._rack_conflict(data, record):
            # The location of the rack will be used, so the one in the file does not have to exist.
            problems = [problem for problem in problems if problem.field not in ('rack', 'location')] + [conflict]
        if 'manufacturer' in with_errors and ('device_type' in missing or any(
                problem.field == 'device_type' and problem.kind == 'required' for problem in problems)):
            # A device type brings its manufacturer along.
            problems = [problem for problem in problems if problem.field != 'manufacturer']
            with_errors = with_errors - {'manufacturer'}
        if 'location' in missing and not record.get('site') and self.groups.places.find(record['location'])[0]:
            # The address in the location says which site it is, so that is the question to answer.
            problems = [problem for problem in problems if problem.field != 'site']
            with_errors = with_errors - {'site'}
        problems = [problem for problem in problems if problem.kind != 'missing'
                    or not with_errors.intersection(SCOPES.get(problem.field, ()))]
        if self.type.label == LIFECYCLE and not problems and (text := lifecycle.hardware_error(record)):
            problems.append(Problem('other', message=text))
        if not problems:
            for error in errors.get('__all__', ()):
                problems.append(Problem('other', message=error_text(error)))
        for problem in problems:
            if problem.field == 'position' and problem.kind == 'other':
                self._explain_position(problem, form, record)
        return problems

    def _rack_conflict(self, data, record):
        """The problem of a rack that NetBox has in another location than the file, or None."""
        if self.fixes.rack_location or not all(record.get(name) for name in ('site', 'rack', 'location')):
            return None
        found = self._racks(record)
        if not found or record['location'] in found:
            return None
        return Problem('rack_location', 'rack', details={
            'rack': record['rack'], 'location': record['location'], 'place': found[0]})

    def _use_rack_locations(self, built):
        """Devices take the location of their rack. NetBox does not accept another one."""
        for data in built:
            if all(data.record.get(name) for name in ('site', 'rack', 'location')):
                found = self._racks(data.record)
                if len(found) == 1:
                    data.record['location'] = found[0]

    def _racks(self, record):
        """The locations of the racks with this name at this site. A rack without a location has ''."""
        key = ('rack', record['site'], record['rack'])
        if key not in self._known:
            self._known[key] = [name or '' for name in Rack.objects.restrict(self.user, 'view').filter(
                site__name=record['site'], name=record['rack']).values_list('location__name', flat=True)]
        return self._known[key]

    def _errors_by_field(self, form):
        """
        {field: errors}. NetBox reports an error about a field that the file
        does not have as a general one, with the name of the field in front.
        """
        errors = {name: list(found) for name, found in form.errors.as_data().items()}
        for error in errors.pop('__all__', []):
            name, separator, message = error_text(error).partition(': ')
            if separator and name in self.type.fields and name not in form.fields:
                errors.setdefault(name, []).append(ValidationError(message, code=error.code))
            else:
                errors.setdefault('__all__', []).append(error)
        return errors

    def _field_problem(self, name, error, data, record):
        info = self.type.fields.get(name)
        value = record.get(name, '')
        original = data.original.get(name, value)
        if info is None:
            return Problem('other', name, message=error_text(error))
        if error.code == 'required' and not value:
            if name != 'device_type':
                return Problem('required', name)
            # Rows of different manufacturers need different answers.
            scope = scope_of(name, data.record)
            return Problem('required', name, scope=scope, details={'record': dict(zip(SCOPES[name], scope))})
        if error.code == 'invalid' and info.kind == 'date':
            return Problem('value', name, original, message=values.not_a_date(original))
        if name == 'face' and not value and record.get('position'):
            return Problem('required', name)  # NetBox requires it only together with a position
        if error.code == 'invalid_choice' and info.kind == 'choice':
            if values.split_remark(info, original) and not values.alike_choices(info, original):
                return remark_problem(name, original)
            return Problem('choice', name, original)
        if error.code == 'invalid_choice' and info.model is not None:
            if info.kind == 'objects':
                item = str((error.params or {}).get('value', value))
                return Problem('missing', name, item, details={'current': item})
            if info.kind == 'object' and name not in data.kept | data.edited and values.split_remark(info, original):
                return remark_problem(name, original)
            scope = data.scopes.get(name, ())
            # A fix may already have changed the value; then the changed one is what does not exist.
            return Problem('missing', name, original, scope, details={'current': value, 'record': {
                other: record.get(other, '') for other in SCOPES.get(name, ())}})
        return Problem('other', name, value if name != 'comments' else '', message=error_text(error))

    def _explain_position(self, problem, form, record):
        """Say which device is in the way and which unit is free."""
        rack, position = form.cleaned_data.get('rack'), form.cleaned_data.get('position') or record.get('position')
        device_type = form.cleaned_data.get('device_type')
        if rack is None or device_type is None:
            return
        try:
            position = float(position)
        except (TypeError, ValueError):
            return
        height = float(device_type.u_height)
        for device in Device.objects.filter(rack=rack, position__isnull=False).select_related('device_type'):
            if float(device.position) < position + height and \
                    position < float(device.position) + float(device.device_type.u_height):
                problem.details['occupant'] = str(device) if may(self.user, device, 'view') else ''
                break
        else:
            return
        problem.kind = 'position'
        problem.value = f'{position:g}'
        problem.scope = (rack.name,)
        exclude = [form.instance.pk] if form.instance.pk else []
        free = rack.get_available_units(u_height=height, rack_face=form.cleaned_data.get('face') or None,
                                        exclude=exclude)
        if free:
            nearest = min(free, key=lambda unit: (abs(float(unit) - position), float(unit)))
            problem.details['free'] = f'{float(nearest):g}'

    # Rows that are about the same thing

    def _find_duplicates(self, built):
        keys = {}
        for data in built:
            for kind, name, value in self._duplicate_keys(data):
                keys.setdefault((kind, name, value), []).append(data)
        for (kind, name, value), rows in keys.items():
            if len(rows) < 2:
                continue
            shown = value if kind == 'address' else rows[0].record.get(name, '')
            problem = Problem('duplicate', name, shown, scope=(kind, value),
                              details={'numbers': [data.row.number for data in rows]})
            in_file = dict.fromkeys(data.uncleaned.get(name, data.original.get(name, '')) for data in rows)
            if len(in_file) > 1 and any(name in data.uncleaned for data in rows):
                problem.details['in_file'] = list(in_file)
            if self.groups.key(problem) in self.fixes.allowed:
                continue
            for data in rows:
                data.problems.append(problem)

    def _duplicate_keys(self, data):
        record = data.record
        rule = self.rule
        required = rule.required_in(record) if rule is not None else ()
        if required and all(record.get(name) for name in required):
            # Two manufacturers can have the same model, so what a field is looked up within counts too.
            names = (*required, *rule.exact, *rule.narrow, *SCOPES.get(required[0], ()))
            if self.type.fields[required[0]].kind == 'address':
                values = [str(data.addresses[0][0].ip) if data.addresses else '']
                values += [record.get(name, '') for name in names[1:]]
            else:
                values = [words.simplify(record.get(name, '')) if name != 'name' else record['name'].casefold()
                          for name in names]
            yield 'match', required[0], '|'.join(values)
        for name in ('serial', 'asset_tag'):
            if record.get(name) and name in self.type.fields and (rule is None or rule.key != name):
                yield 'value', name, record[name]
        if self.type.has_management:
            for network, _given in data.addresses:
                yield 'address', 'mgmt_ip', str(network.ip)
            if record.get('mgmt_mac'):
                yield 'value', 'mgmt_mac', record['mgmt_mac']

    # What the page shows

    def _shown_values(self, data, obj):
        values = {}
        for name in data.record:
            info = self.type.fields[name]
            path = ATTRIBUTES.get((self.type.label, name), name)
            if name == 'mgmt_ip':
                value = obj.primary_ip4 or obj.primary_ip6
            elif self.type.label == LIFECYCLE and info.kind == 'object':
                continue  # what the row was found by, so it does not change
            elif name in ('mgmt_dns', 'mgmt_mac', 'mgmt_interface', 'mac_address', *data.parts) or \
                    not hasattr(obj, path.split('.')[0]):
                continue
            elif info.kind == 'objects':
                value = ', '.join(sorted(str(item) for item in getattr(obj, name).all()))
            elif info.kind == 'choice' and hasattr(obj, f'get_{name}_display'):
                value = getattr(obj, f'get_{name}_display')()
            else:
                value = get_attribute(obj, path)
                if info.kind == 'decimal' and value is not None:
                    value = f'{float(value):.15g}'  # 14.0 and 14 are the same
            values[name] = '' if value is None else str(value)
        return values

    def _preview(self, data, obj=None, before=None):
        """{field: {'text', 'old', 'note'}} for the list of rows."""
        after = self._shown_values(data, obj) if obj is not None and before else {}
        preview = {}
        for name, text in data.record.items():
            info = self.type.fields[name]
            if info.kind == 'choice':
                text = dict(info.choices).get(text, text)
            shown = {'text': after.get(name) or text}
            if name in after and before.get(name, '') != after[name]:
                shown = {'text': after[name], 'old': before.get(name, '')}
            preview[name] = shown
        for problem in data.problems:
            # A value that could not be read is still shown.
            if problem.field and problem.field not in preview and data.original.get(problem.field):
                preview[problem.field] = {'text': data.original[problem.field]}
        for name, note in data.notes.items():
            preview.setdefault(name, {'text': ''})['note'] = note
        if data.dhcp and 'mgmt_ip' in self.type.fields and not data.addresses:
            preview['mgmt_ip'] = {'text': 'DHCP'}
        if data.interface_name and data.addresses and 'mgmt_ip' in preview:
            preview['mgmt_ip']['interface'] = data.interface_name
        for shown in preview.values():
            shown['text'] = shown['text'][:200]
            if 'old' in shown:
                shown['old'] = shown['old'][:200]
        data.row.preview = preview

    def _count(self, data):
        if data.row.state == STATES.SKIPPED:
            return
        # The last one is known only for rows that were saved in this check, so it is read from what is stored.
        for source in set(data.notes.values()) - {NO_ADDRESS}:
            self.notes[source] += 1
        if data.row.preview.get('mgmt_dns', {}).get('note') == NO_ADDRESS:
            self.notes[NO_ADDRESS] += 1
        for name, source in data.notes.items():
            if source == masks.FROM_PREFIX and data.addresses:
                self.mask_prefixes[str(data.addresses[0][0].cidr)] += 1
            elif source == masks.SINGLE_HOST and data.addresses:
                self.no_prefix[str(masks.nearby(data.addresses[0][0].ip))] += 1
        if 'name' in self.type.fields and not data.record.get('name') and data.row.state in STATES.READY:
            self.notes['nameless'] += 1
        for name in ('name', 'serial', 'asset_tag'):
            if name in data.original and is_damaged(data.original[name]):
                self.notes['damaged'] += 1
                break

    # Storing the outcome

    def _store(self, rows):
        ImportRow.objects.bulk_update(
            rows, ['state', 'checked', 'problems', 'preview', 'object_id', 'requests'], batch_size=500)
        import_ = self.import_
        import_.check_result = {
            # Changes made in NetBox during a check may be too late for it. Those of an import are its own.
            'time': time.time() if self.save else self.started,
            'all_checked': self.all_checked,
            'groups': self.groups.as_list(),
            'notes': dict(self.notes),
            'mask_prefixes': dict(self.mask_prefixes.most_common(5)),
            'no_prefix': dict(self.no_prefix.most_common(5)),
            'networks': self.networks,
        }
        import_.checked_by = self.user
        import_.is_checked = True
        import_.error = ''
        fields = ['check_result', 'checked_by', 'is_checked', 'error', 'status']
        if self.save:
            if any(row.state in STATES.DONE for row in rows):
                import_.request_ids = [*import_.request_ids, {
                    'request': str(self.request.id), 'batch': self.batch_id, 'unlogged': undo.unlogged(self.added)}]
                import_.imported = timezone.now()
                import_.review = []
                fields += ['request_ids', 'imported', 'review']
            if saved := SavedMatch.objects.filter(pk=self.options.get('saved_match')).first():
                fixes.remember(import_, saved)
        import_.status = status_of(import_)
        import_.save(update_fields=fields)


def _report_value_errors(form):
    """
    Some plugins raise ValueError when a combination of values is wrong. That
    would end the validation and hide what is wrong with single fields.
    """
    clean = form.clean

    def reporting():
        try:
            return clean()
        except ValueError as exc:
            raise ValidationError(str(exc)) from exc

    form.clean = reporting


def is_damaged(text):
    from .readers import SCIENTIFIC

    return bool(SCIENTIFIC.match(text))


def merge_events(queue, events):
    """Add the events of one row to those of the request. NetBox sends one event for each object."""
    for key, event in events.items():
        if key in queue:
            queue[key]['snapshots']['postchange'] = event['snapshots']['postchange']
            if hasattr(queue[key], 'refresh_serialization_source'):
                queue[key].refresh_serialization_source(event['object'])
        else:
            queue[key] = event


def status_of(import_):
    """The status that fits the states of the rows."""
    states = set(import_.rows.values_list('state', flat=True).distinct())
    if not import_.request_ids:
        return ImportStatusChoices.DRAFT
    if states & {STATES.PROBLEM, STATES.UNCHECKED, *STATES.READY}:
        return ImportStatusChoices.PARTIAL
    if STATES.RETURNED in states:
        return ImportStatusChoices.RETURNED
    if STATES.WAITING in states:
        return ImportStatusChoices.WAITING
    if declined := states & {*STATES.DECLINED}:
        if STATES.IMPORTED in states:
            return ImportStatusChoices.PARTIAL
        return ImportStatusChoices.REJECTED if STATES.REJECTED in declined else ImportStatusChoices.WITHDRAWN
    return ImportStatusChoices.IMPORTED
