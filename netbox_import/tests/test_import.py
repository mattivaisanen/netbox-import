"""One import from file to undo, and the rules that protect NetBox's data."""
import datetime
import io
import uuid
from unittest import mock

import netaddr
from django.contrib.contenttypes.models import ContentType
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse
from openpyxl import Workbook, load_workbook
from openpyxl.comments import Comment

from core.models import ObjectChange
from dcim.models import (
    ConsolePortTemplate,
    Device,
    DeviceRole,
    DeviceType,
    Interface,
    InterfaceTemplate,
    Location,
    MACAddress,
    Manufacturer,
    Rack,
    Site,
)
from extras.models import CachedValue, ConfigTemplate, Tag
from ipam.models import VLAN, VRF, IPAddress, Prefix
from netbox.registry import registry
from netbox.views.generic import BulkImportView
from users.models import ObjectPermission, Owner, OwnerGroup, User
from virtualization.models import Cluster, ClusterType, VirtualMachine

from .. import fixes, readers
from ..columns import guess_type, suggest
from ..import_types import get_type
from ..jobs import ImportJob, job_request
from ..masks import Masks
from ..middleware import ImportPageMiddleware
from ..models import Import, SavedMatch
from ..runner import Runner

HEADERS = ['Name', 'Site', 'Manufacturer', 'Model', 'Role', 'Status', 'IP', 'Notes']


def excel(*rows):
    book = Workbook()
    for row in rows:
        book.active.append(row)
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


class ImportTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.create_superuser('admin')
        cls.site = Site.objects.create(name='Birch Hall', slug='birch-hall')
        cls.other_site = Site.objects.create(name='Pine Yard', slug='pine-yard')
        maker = Manufacturer.objects.create(name='Acme', slug='acme')
        cls.device_type = DeviceType.objects.create(manufacturer=maker, model='Switch 24', slug='switch-24')
        cls.role = DeviceRole.objects.create(name='Access', slug='access')
        Prefix.objects.create(prefix='192.0.2.0/25')

    def setUp(self):
        self.client.force_login(self.admin)

    def page(self, name, import_=None, **kwargs):
        return reverse(f'plugins:netbox_import:{name}', kwargs={'pk': import_.pk, **kwargs} if import_ else kwargs)

    def check(self, *rows, headers=HEADERS, name='list.xlsx', content=None, label='dcim.device', **options):
        """Go through steps 1 and 2 the way a browser does. Returns the import and the Check Rows page."""
        file = SimpleUploadedFile(name, content or excel(headers, *rows))
        shown = self.client.post(self.page('import_new'), {'file': file, 'type': label}, follow=True).context
        import_ = Import.objects.latest('pk')
        columns = self.client.post(self.page('import_file', import_), {
            'shown_sheet': shown['index'], 'sheet': shown['index'], 'type': shown['type'],
            'header_row': shown['header_row'],
        }, follow=True).context['rows']
        page = self.client.post(self.page('import_columns', import_), {
            **{f'column-{row["index"]}': row['field'] for row in columns}, 'remember': 'on', **options,
        }, follow=True)
        import_.refresh_from_db()
        return import_, page

    def fix(self, import_, action, key='', **data):
        return self.client.post(
            self.page('import_fix', import_), {'action': action, 'key': key, **data}, follow=True)

    def import_rows(self, import_):
        response = self.client.post(self.page('import_run', import_), follow=True)
        import_.refresh_from_db()
        return response

    def device(self, name='sw-1', **kwargs):
        return Device.objects.create(name=name, site=self.site, device_type=self.device_type, role=self.role, **kwargs)


class FlowTest(ImportTestCase):
    def test_check_import_and_undo(self):
        rows = [
            ['sw-1', 'Birch Hall', 'Acme', 'Switch 24', 'Access', 'active', '192.0.2.10', None],
            ['sw-2', 'birch hal', 'Acme', 'Switch 24', 'Access', 'In use', '198.51.100.9', None],
        ]
        import_, page = self.check(*rows)
        # A check saves nothing, not even in the change log.
        self.assertFalse(Device.objects.exists())
        self.assertFalse(ObjectChange.objects.exists())
        self.assertEqual([row.state for row in import_.rows.all()], ['new', 'problem'])

        # The good row goes in, the other one stays.
        self.import_rows(import_)
        device = Device.objects.get()
        self.assertEqual(str(device.primary_ip4), '192.0.2.10/25')  # the mask of the prefix
        self.assertEqual(import_.status, 'partial')

        self.assertEqual(self.client.get(self.page('import_row', import_, number=3)).status_code, 200)
        found = self.client.get(self.page('import_check', import_)).context['suggested']
        self.assertEqual({item['new'] for item in found}, {'Birch Hall', 'Active'})
        self.fix(import_, 'suggestions', use=[item['key'] for item in found])
        self.import_rows(import_)
        self.assertEqual(str(Device.objects.get(name='sw-2').primary_ip4), '198.51.100.9/32')
        self.assertEqual(import_.status, 'imported')

        # The next file with these columns knows the answers.
        self.assertEqual(len(SavedMatch.objects.get().values), 2)
        self.assertEqual([row.state for row in self.check(*rows)[0].rows.all()], ['same', 'same'])

        self.client.post(self.page('import_undo', import_))
        self.assertFalse(Device.objects.exists() or Interface.objects.exists() or IPAddress.objects.exists())

    def test_background_job_knows_the_content_type(self):
        # Plugins that read it when an object is saved must work for large files too.
        request = RequestFactory().post('/', {'a': 'b'})
        request.user = self.admin
        self.assertEqual(job_request(request).content_type, 'multipart/form-data')

    def test_skip_from_the_list(self):
        rows = [[f'sw-{number}', 'Nowhere', 'Acme', 'Switch 24', 'Access', 'active', None, None] for number in (1, 2)]
        import_, _page = self.check(*rows)
        for limit in (50, 1):  # a large file is not checked again after every click
            with self.subTest(limit=limit), mock.patch('netbox_import.views.fixes.get_number', return_value=limit):
                url = self.page('import_row', import_, number=2)
                shown = {'referer': self.page('import_check', import_) + '?state=problem&page=1'}
                page = self.client.post(url, {'action': 'skip'}, headers=shown, follow=True)
                self.assertEqual(page.context['state'], 'problem')  # still the same part of the list
                self.assertEqual([item['row'].number for item in page.context['rows']], [3])
                # The script asks for the same rows again, so that nothing moves. Links must not repeat that.
                page = self.client.get(self.page('import_check', import_), {'state': 'problem', 'rows': '2,3,x'})
                self.assertEqual([item['row'].number for item in page.context['rows']], [2, 3])
                self.assertNotContains(page, 'rows=')
                page = self.client.get(self.page('import_check', import_), {'state': 'skipped'})
                self.assertContains(page, 'Include row 2')
                self.client.post(url, {'action': 'use'})
                self.assertFalse(import_.rows.filter(state='skipped').exists())

    def test_undo_keeps_later_work(self):
        import_, _page = self.check(['sw-1', 'Birch Hall', 'Acme', 'Switch 24', 'Access', 'active', None, None])
        self.import_rows(import_)
        change = ObjectChange.objects.get()
        change.pk, change.request_id, change.action = None, '00000000-0000-0000-0000-000000000001', 'update'
        change.save()
        Device.objects.update(serial='B-77')
        self.client.post(self.page('import_undo', import_))
        self.assertTrue(Device.objects.exists())

    def test_undo_on_an_existing_device(self):
        device = self.device()
        Interface.objects.create(device=device, name='eth0', type='other')
        row = ['sw-1', 'Birch Hall', 'Acme', 'Switch 24', 'Access', 'active', '192.0.2.10', None]
        import_, _page = self.check(row)
        counts = []
        for page in ('import_run', 'import_undo'):
            self.client.post(self.page(page, import_))
            device.refresh_from_db()
            counts.append((device.interface_count, str(device.primary_ip4)))
        self.assertEqual(counts, [(2, '192.0.2.10/25'), (1, 'None')])

    def test_failed_row_leaves_nothing_behind(self):
        """Many things are saved together, but a row that fails must not take others along or leave a part."""
        import_, _page = self.check(*(
            [f'sw-{number}', 'Birch Hall', 'Acme', 'Switch 24', 'Access', 'active', f'192.0.2.{number}', None]
            for number in (1, 2, 3)))
        # Somebody takes the second address after the check.
        taken = Interface.objects.create(device=self.device('owner'), name='eth0', type='other')
        IPAddress.objects.create(address='192.0.2.2/25', assigned_object=taken)
        # NetBox leaves the search index to a background worker if one is running on this computer.
        no_worker = mock.patch('netbox.search.deferred.any_workers_for_queue', return_value=False)
        with no_worker, self.captureOnCommitCallbacks(execute=True):
            self.import_rows(import_)
        self.assertEqual([row.state for row in import_.rows.all()], ['imported', 'problem', 'imported'])
        log = list(ObjectChange.objects.order_by('time').values_list('pk', 'object_repr', 'action'))
        self.assertEqual([entry[1:] for entry in log], [
            entry for number in (1, 3) for entry in (
                (f'sw-{number}', 'create'), ('mgmt0', 'create'), (f'192.0.2.{number}/25', 'create'),
                (f'sw-{number}', 'update'))])
        self.assertEqual(log, sorted(log))
        self.assertEqual(set(Device.objects.values_list('name', 'interface_count')), {
            ('owner', 1), ('sw-1', 1), ('sw-3', 1)})
        self.assertEqual(set(CachedValue.objects.filter(value__startswith='sw-').values_list('value', flat=True)), {
            'sw-1', 'sw-3'})

    def test_existing_device(self):
        device = self.device(comments='Old text', serial='A-1')
        import_, _page = self.check(['SW-1', 'Birch Hall', 'Acme', 'Switch 24', 'Access', None, None, 'New text'])
        self.assertEqual(import_.rows.get().state, 'change')
        self.import_rows(import_)
        device.refresh_from_db()
        self.assertEqual((device.comments, device.serial, device.status), ('Old text\n\nNew text', 'A-1', 'active'))

    def test_value_for_blank_rows_keeps_existing_values(self):
        core = DeviceRole.objects.create(name='Core', slug='core')
        self.device()
        import_, page = self.check(*(
            [name, 'Birch Hall', 'Acme', 'Switch 24', None, 'active', None, None] for name in ('sw-1', 'sw-2')))
        key = page.context['groups'][0]['key']
        self.fix(import_, 'default', key, **{f'value-{key}': core.name})
        self.import_rows(import_)
        self.assertEqual(
            dict(Device.objects.values_list('name', 'role__name')), {'sw-1': 'Access', 'sw-2': 'Core'})

    def test_value_for_every_row(self):
        old = Device.objects.create(name='sw-1', site=self.site, device_type=self.device_type, role=self.role)
        other = DeviceRole.objects.create(name='Core', slug='core')
        headers = ['Name', 'Manufacturer', 'Model', 'Status', 'Role']
        rows = [['sw-1', 'Acme', 'Switch 24', 'Active', ''], ['sw-2', 'Acme', 'Switch 24', 'Active', ''],
                ['sw-3', 'Acme', 'Switch 24', 'Active', 'Access']]
        values = {'constant': ['site', 'role', 'description'], 'constant-role': 'Core', 'constant-description': 'New'}
        # A field without a value is reported, and the others keep theirs.
        import_, page = self.check(*rows, headers=headers, **values)
        self.assertContains(page, 'Enter a value for Site')
        self.assertContains(page, '<option value="Core" selected>')
        self.assertFalse(import_.is_checked)
        import_, page = self.check(*rows, headers=headers, **values, **{'constant-site': 'Birch Hall'})
        line = self.client.get(self.page('import_constant', import_), {'constant': 'site'})
        self.assertContains(line, 'name="constant-site"')
        # What is cleared in Edit Row stays blank.
        row = import_.rows.order_by('number').last()
        self.client.post(self.page('import_row', import_, number=row.number), {'field-description': ''}, follow=True)
        self.import_rows(import_)
        old.refresh_from_db()
        # Without a column, existing objects get the value too. With one, they keep their own.
        self.assertEqual((old.description, old.role), ('New', self.role))
        new, edited = Device.objects.get(name='sw-2'), Device.objects.get(name='sw-3')
        self.assertEqual((new.site, new.role, new.description), (self.site, other, 'New'))
        self.assertEqual((edited.site, edited.role, edited.description), (self.site, self.role, ''))

    def test_new_device_type_is_saved_with_the_import(self):
        import_, page = self.check(['hub-1', 'Birch Hall', 'Newco', 'Hub 9', 'Access', 'active', None, None])
        group = page.context['groups'][0]
        page = self.fix(import_, 'add', group['key'], **{
            'data-manufacturer': 'Newco', 'data-model': 'Hub 9', 'data-u_height': '0'})
        self.assertEqual(page.context['groups'], [])
        self.assertFalse(DeviceType.objects.filter(model='Hub 9').exists())
        self.import_rows(import_)
        self.assertEqual(Device.objects.get().device_type.manufacturer.name, 'Newco')

    def test_device_types_from_the_library(self):
        """Models of the library are added together. The manufacturer keeps the name that it has in NetBox."""
        Manufacturer.objects.create(name='Cisco Systems', slug='cisco-systems')
        DeviceType.objects.create(manufacturer=Manufacturer.objects.get(name='Acme'), model='C9300-24P', slug='c9300')
        import_, page = self.check(
            ['sw-1', 'Birch Hall', 'Cisco Systems', 'C9300-24T', 'Access', 'active', None, None],
            ['sw-2', 'Birch Hall', 'Juniper Networks', 'ex4300 48t', 'Access', 'active', None, None])
        found = page.context['in_library']
        self.assertEqual({item['name'] for item in found}, {'Cisco Catalyst 9300-24T', 'Juniper EX4300-48T'})
        self.assertEqual(page.context['suggested'], [])
        page = self.fix(import_, 'libraries', use=[item['key'] for item in found])
        self.assertEqual(page.context['group_count'], 0)
        self.assertFalse(DeviceType.objects.filter(model='EX4300-48T').exists())
        self.import_rows(import_)
        self.assertEqual(
            set(Device.objects.values_list('name', 'device_type__manufacturer__name', 'device_type__model')),
            {('sw-1', 'Cisco Systems', 'Catalyst 9300-24T'), ('sw-2', 'Juniper', 'EX4300-48T')})
        self.assertGreater(Device.objects.get(name='sw-2').interfaces.count(), 48)

    def test_search_library_for_rows_without_a_device_type(self):
        import_, page = self.check(
            ['sw-1', 'Birch Hall', 'Access', 'active'], headers=['Name', 'Site', 'Role', 'Status'],
            label='dcim.device')
        group, = page.context['groups']
        self.assertTrue(group['can_add'])
        found = self.client.get(self.page('import_panel', import_), {
            'key': group['key'], 'action': 'add', 'q': 'juniper 4300-48t'}).context['found']
        self.fix(import_, f'library:{found[0].slug}', group['key'])
        self.import_rows(import_)
        self.assertEqual(Device.objects.get().device_type.model, 'EX4300-48T')

    def test_new_objects_for_rows_without_one(self):
        """What is added for one row can be selected for rows with a blank cell, for each manufacturer."""
        import_, page = self.check(
            ['hub-1', 'Oak Court', 'Newco', 'Hub 9', 'Edge', 'active', None, None],
            ['hub-2', 'Birch Hall', None, None, 'Access', 'active', None, None],
            ['hub-3', 'Birch Hall', 'Acme', None, 'Access', 'active', None, None],
            ['sw-4', None, 'Acme', 'Switch 24', None, 'active', None, None])

        def group(kind, field, scope=()):
            groups = self.client.get(self.page('import_check', import_)).context['groups']
            return next(item for item in groups if (item['kind'], item['field']) == (kind, field)
                        and (not scope or item['scope'] == list(scope)))

        for field in ('site', 'role', 'device_type'):
            key = group('missing', field)['key']
            form = self.client.get(self.page('import_panel', import_), {'key': key, 'action': 'add'}).context
            self.fix(import_, 'add', key, **{item['name']: item['value'] for item in form['inputs']})
        self.assertContains(self.client.get(self.page('import_row', import_, number=3)), 'Newco Hub 9 (new)')
        for field, scope in (('site', ()), ('role', ()), ('device_type', ['']), ('device_type', ['Acme'])):
            shown = group('required', field, scope)
            value = next(value for value, label in shown['input']['options'] if label.endswith('(new)'))
            self.fix(import_, 'default', shown['key'], **{f'value-{shown["key"]}': value})
        self.import_rows(import_)
        self.assertEqual(
            list(Device.objects.order_by('name').values_list('site__name', 'role__name', 'device_type__model')),
            [('Oak Court', 'Edge', 'Hub 9'), *[('Birch Hall', 'Access', 'Hub 9')] * 2,
             ('Oak Court', 'Edge', 'Switch 24')])

    def test_new_device_type_that_exists(self):
        """Nothing is selected for a missing manufacturer, and an existing device type can be used instead."""
        import_, page = self.check(['sw-1', 'Birch Hall', None, 'Hub 9', 'Access', 'active', None, None])
        key = page.context['groups'][0]['key']
        form = self.client.get(self.page('import_panel', import_), {'key': key, 'action': 'add'}).context
        maker = next(item for item in form['inputs'] if item['name'] == 'data-manufacturer')
        self.assertEqual((maker['value'], maker['options'][0][0]), ('', ''))
        page = self.fix(import_, 'add', key, **{
            'data-manufacturer': 'Acme', 'data-model': 'switch-24', 'data-u_height': '1'})
        self.assertContains(page, 'Use Existing Device Type')
        self.fix(import_, f'existing:{page.context["existing"]["value"]}', key)
        self.import_rows(import_)
        self.assertEqual(Device.objects.get().device_type, self.device_type)

    def test_new_device_type_in_edit_row(self):
        """The library finds a model after the full name of its manufacturer, which NetBox may have."""
        Manufacturer.objects.create(name='Juniper Networks', slug='juniper-networks')
        import_, _page = self.check(
            ['sw-1', 'Birch Hall', None, 'Juniper Networks EX4300-48T', 'Access', 'active', None, None],
            ['sw-2', 'Birch Hall', None, 'Hub 9', 'Access', 'active', None, None])
        address = self.page('import_row', import_, number=2)
        options = next(item for item in self.client.get(address).context['inputs']
                       if item['name'] == 'field-device_type')['options']
        value = next(value for value, _label in options if value.startswith('library:'))
        self.client.post(address, {'action': 'save', 'field-device_type': value})
        response = self.client.post(
            self.page('import_row', import_, number=3), {'action': 'addtype', 'field-name': 'sw-3'}, follow=True)
        self.assertContains(response, 'Search the device type library')
        self.import_rows(import_)
        self.assertEqual(
            list(Device.objects.values_list('device_type__manufacturer__name', 'device_type__model')),
            [('Juniper Networks', 'EX4300-48T')])
        self.assertEqual(import_.rows.get(number=3).edits, {'name': 'sw-3'})

    def test_many_new_device_types_of_a_new_manufacturer(self):
        import_, page = self.check(*(
            [f'hub-{number}', 'Birch Hall', 'Newco', f'Z{number}Q', 'Access', 'active', None, None]
            for number in range(20)))
        self.assertEqual([item['count'] for item in page.context['missing']], [20])
        page = self.fix(import_, 'addall:device_type')
        self.assertEqual(page.context['group_count'], 0)

    def test_address_of_another_device_is_not_moved(self):
        owner = self.device('owner')
        interface = Interface.objects.create(device=owner, name='eth0', type='other')
        address = IPAddress.objects.create(address='192.0.2.10/25', assigned_object=interface)
        import_, page = self.check(
            ['sw-1', 'Birch Hall', 'Acme', 'Switch 24', 'Access', 'active', '192.0.2.10', None])
        self.assertEqual(page.context['groups'][0]['kind'], 'taken')
        self.import_rows(import_)
        address.refresh_from_db()
        self.assertEqual(address.assigned_object, interface)

    def test_filter_rows(self):
        import_, page = self.check(
            ['sw-1', 'Birch Hall', 'Acme', 'Switch 24', 'Access', 'active', None, None, 'AB177'],
            ['sw-2', 'Pine Yard', 'Acme', 'Switch 24', 'Access', 'active', None, None, 'AB177'],
            ['sw-3', 'Pine Yard', 'Acme', 'Switch 24', 'Access', 'planned', None, 'Near the door', None],
            ['sw-4', 'Pine Yard', 'Acme', 'Switch 24', None, 'active', None, None, None],
            headers=[*HEADERS, 'Serial'])
        url = self.page('import_check', import_)

        def numbers(**query):
            return [item['row'].number for item in self.client.get(url, query).context['rows']]

        # Every problem can show its rows, also one with a single row.
        for group in page.context['groups']:
            self.assertContains(page, f'?problem={group["key"]}#nbi-rows')
        keys = {group['kind']: group['key'] for group in page.context['groups']}
        self.assertEqual(numbers(problem=keys['duplicate']), [2, 3])
        self.assertEqual(numbers(problem=keys['duplicate'], q='pine'), [3])
        self.assertEqual(numbers(q='SW-3'), [4])
        self.assertEqual(numbers(q='5'), [5])
        self.assertEqual(numbers(q='near the'), [4])  # Comments have no column in the list
        self.assertEqual(numbers(**{'field-site': 'Pine Yard', 'field-status': 'Active'}), [3, 5])
        self.assertEqual(numbers(**{'field-role': 'null'}), [5])
        self.assertEqual(numbers(state='new', **{'field-site': 'Pine Yard'}), [4])
        self.assertContains(self.client.get(url, {'q': 'nothing'}), 'No rows match the filter.')
        # A corrected row leads back to the same list.
        page = self.client.post(
            self.page('import_row', import_, number=3), {'action': 'skip'}, headers={'referer': f'{url}?q=pine'})
        self.assertRedirects(page, f'{url}?q=pine')

    def test_skip_rows_by_a_column_that_is_not_imported(self):
        rows = [[f'sw-{number}', 'Birch Hall', 'Acme', 'Switch 24', 'Access', 'active', None, None, state]
                for number, state in enumerate(['Used', 'Scrapped', 'Scrapped', None], start=1)]
        import_, _page = self.check(*rows, headers=[*HEADERS, 'Condition'])
        options = {**import_.options, 'columns': [*import_.options['columns'][:-1], '']}
        Import.objects.filter(pk=import_.pk).update(options=options)
        query = '?column=8:Scrapped'
        page = self.client.get(self.page('import_check', import_) + query)
        self.assertEqual([item['row'].number for item in page.context['rows']], [3, 4])
        self.assertContains(page, 'Skip 2 Rows')
        url = self.page('import_fix', import_)
        for limit in (50, 1):  # a large file is not checked again after every click
            with self.subTest(limit=limit), mock.patch('netbox_import.views.fixes.get_number', return_value=limit):
                # Another number of rows than the page showed, or no filter at all.
                self.client.post(url + query, {'action': 'skiprows:3'})
                self.assertEqual(self.client.post(url, {'action': 'skiprows:4'}).status_code, 404)
                self.assertFalse(import_.rows.filter(state='skipped').exists())
                self.client.post(url + query, {'action': 'skiprows:2'})
                self.assertEqual([row.number for row in import_.rows.filter(state='skipped')], [3, 4])
                import_.refresh_from_db()
                self.client.post(url, {'action': 'undo', 'id': import_.fixes[-1]['id']})
                self.assertFalse(import_.rows.filter(state='skipped').exists())
        self.client.post(url + query, {'action': 'skiprows:2'})
        self.import_rows(import_)
        self.assertEqual(set(Device.objects.values_list('name', flat=True)), {'sw-1', 'sw-4'})

    def test_edit_rows(self):
        for site in (self.site, self.other_site):
            Rack.objects.create(name=f'{site.name} 1', site=site)
        self.device('sw-1', comments='Kept')
        import_, _page = self.check(
            ['sw-1', 'Birch Hall', 'Acme', 'Switch 24', 'Access', 'active', None, None],
            ['sw-2', None, 'Acme', 'Unknown', 'Access', 'active', None, 'Left of the door'],
            ['sw-3', 'Nowhere', None, None, 'Access', 'active', None, None])
        url = self.page('import_rows', import_)

        def shown(**data):
            page = self.client.post(url, data, headers={'HX-Request': 'true'}).context
            return {item['name']: item for item in [*page['inputs'], *page['more']]}

        # The racks are those of the selected site. Values that differ for each row are not offered.
        fields = shown(row=['3', '4'], **{'field-site': 'Pine Yard'})
        self.assertEqual([key for key, _label in fields['field-rack']['options'] if key], ['+new', 'Pine Yard 1'])
        self.assertNotIn('field-name', fields)

        def values():
            return [(row.state, row.preview.get('site', {}).get('text'), row.preview.get('device_type', {}).get('text'))
                    for row in import_.rows.all()]
        before = values()
        self.client.post(url, {'action': 'save', 'row': '3,4', 'field-site': 'Pine Yard',
                               'field-device_type': str(self.device_type.pk), 'blank-comments': 'on'})
        self.assertEqual(values(), [before[0], ('new', 'Pine Yard', 'Switch 24'), ('new', 'Pine Yard', 'Switch 24')])
        self.assertNotIn('comments', import_.rows.get(number=3).preview)

        # A later answer for one row counts, and undoing the change of several rows leaves it alone.
        self.client.post(self.page('import_row', import_, number=4), {'action': 'save', 'field-site': 'Birch Hall'})
        self.assertEqual([value[1] for value in values()], ['Birch Hall', 'Pine Yard', 'Birch Hall'])
        import_.refresh_from_db()
        self.fix(import_, 'undo', id=import_.fixes[0]['bundle'])
        self.assertEqual([value[1] for value in values()], ['Birch Hall', None, 'Birch Hall'])

        # All rows that a filter finds, in a file that is checked later: the new values show at once.
        with mock.patch('netbox_import.views.edit_rows.get_number', return_value=1):
            self.client.post(f'{url}?q=sw-2', {'action': 'save', 'all': '1', 'field-site': 'Pine Yard'})
        self.assertEqual(values()[1][:2], ('unchecked', 'Pine Yard'))
        self.assertEqual(values()[2][1], 'Birch Hall')

        # A site that is added in this import can be selected too.
        import_, _page = self.check(['sw-4', 'Nowhere', 'Acme', 'Switch 24', 'Access', 'active', None, None],
                                    ['sw-5', None, 'Acme', 'Switch 24', 'Access', 'active', None, None])
        url = self.page('import_rows', import_)
        key = next(group['key'] for group in import_.check_result['groups'] if group['kind'] == 'missing')
        self.fix(import_, 'add', key, **{'data-name': 'Nowhere', 'data-status': 'active'})
        new = next(key for key, label in shown(row='3')['field-site']['options'] if label == 'Nowhere (new)')
        self.client.post(url, {'action': 'save', 'row': '3', 'field-site': new})
        self.import_rows(import_)
        self.assertEqual(Device.objects.filter(site__name='Nowhere').count(), 2)

    def test_another_user_is_faster(self):
        """A name and an address that somebody else adds while the import is running."""
        import_, _page = self.check(*(
            [f'sw-{number}', 'Birch Hall', 'Acme', 'Switch 24', 'Access', 'active', f'192.0.2.{number}', None]
            for number in (1, 2, 3)))
        save_row, first = Runner._row, import_.rows.first()

        def slow_row(runner, data):
            save_row(runner, data)
            if data.row == first:
                self.device('sw-2', serial='B-77')
                port = Interface.objects.create(device=self.device('owner'), name='eth0', type='other')
                IPAddress.objects.create(address='192.0.2.3/25', assigned_object=port)

        with mock.patch.object(Runner, '_row', slow_row):
            self.import_rows(import_)
        self.assertEqual([row.state for row in import_.rows.all()], ['imported', 'imported', 'problem'])
        self.assertEqual(import_.check_result['groups'][0]['kind'], 'taken')
        device = Device.objects.get(name='sw-2')
        self.assertEqual((device.serial, str(device.primary_ip4)), ('B-77', '192.0.2.2/25'))


class VlanInterfaceTest(ImportTestCase):
    """The management interface is named after the VLAN of the prefix."""
    headers = ['Name', 'Site', 'Manufacturer', 'Model', 'Role', 'Status', 'IP', 'Management interface']

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.vlan = VLAN.objects.create(vid=100, name='Management')
        Prefix.objects.create(prefix='198.51.100.0/24', vlan=cls.vlan)
        Prefix.objects.create(prefix='198.51.100.128/26')  # smaller, and without a VLAN
        Prefix.objects.create(prefix='203.0.113.0/24', vlan=VLAN.objects.create(vid=200, name='Cameras'))
        # Without a VLAN, the port that this device type brings is used.
        InterfaceTemplate.objects.create(
            device_type=cls.device_type, name='oob', type='1000base-t', mgmt_only=True)

    def row(self, name, address, interface=None):
        return [name, 'Birch Hall', 'Acme', 'Switch 24', 'Access', 'active', address, interface]

    def holder(self, name):
        """The interface with the primary address of a device."""
        interface = Device.objects.get(name=name).primary_ip4.assigned_object
        return interface.name, interface.type, interface.mgmt_only

    def existing(self, name, address, interface):
        device = self.device(name)
        port = Interface.objects.create(device=device, name=interface, type='other')
        device.primary_ip4 = IPAddress.objects.create(address=address, assigned_object=port)
        device.save()

    def test_names(self):
        self.existing('sw-6', '198.51.100.6/24', 'eth0')
        self.existing('sw-7', '198.51.100.70/24', 'eth0')
        self.existing('sw-8', '198.51.100.80/24', 'Vlan100')
        import_, page = self.check(
            self.row('sw-1', '198.51.100.1'), self.row('sw-2', '198.51.100.2', 'Port 9'),
            self.row('sw-3', '198.51.100.130'), self.row('sw-4', '192.0.2.4'),
            self.row('sw-5', '198.51.100.5, 203.0.113.5'),  # two VLANs, one interface
            self.row('sw-6', '198.51.100.6'),  # has the address already
            self.row('sw-7', '198.51.100.7'),  # has an interface for management already
            self.row('sw-8', '203.0.113.8'),  # moves to another VLAN
            headers=self.headers)
        self.assertContains(page, 'Interface: Vlan100')
        names = ['Vlan100', 'Port 9', 'oob', 'oob', 'oob', 'eth0', 'eth0', 'Vlan200']
        self.assertEqual([row.preview['mgmt_ip']['interface'] for row in import_.rows.all()], names)
        self.import_rows(import_)
        self.assertEqual([self.holder(f'sw-{number}')[0] for number in range(1, 9)], names)
        self.assertEqual(self.holder('sw-1'), ('Vlan100', 'virtual', False))
        self.assertFalse(Interface.objects.filter(device__name__in=['sw-6', 'sw-7'], name__startswith='Vlan').exists())

    def test_default_name_for_all_rows(self):
        import_, _page = self.check(self.row('sw-1', '198.51.100.1'), headers=self.headers, mgmt_name='fixed')
        self.assertEqual(import_.rows.get().preview['mgmt_ip']['interface'], 'oob')

    def test_virtual_machine(self):
        cluster = Cluster.objects.create(name='C1', type=ClusterType.objects.create(name='T', slug='t'))
        self.check(['vm-1', cluster.name, 'active', '198.51.100.1'], headers=['Name', 'Cluster', 'Status', 'IP'],
                   label='virtualization.virtualmachine')
        self.import_rows(Import.objects.latest('pk'))
        self.assertEqual(VirtualMachine.objects.get().primary_ip4.assigned_object.name, 'Vlan100')

    def test_hidden_vlan_is_not_used(self):
        user = User.objects.create_user('limited')
        permission = ObjectPermission.objects.create(name='Prefixes', actions=['view'])
        permission.object_types.add(ContentType.objects.get_for_model(Prefix))
        permission.users.add(user)
        address = netaddr.IPAddress('198.51.100.1')
        self.assertEqual(Masks(self.admin).vlan_of(address, None), 100)
        self.assertIsNone(Masks(user).vlan_of(address, None))


class MissingPrefixTest(ImportTestCase):
    """Prefixes that NetBox does not have are added with the import."""

    def row(self, name, address, site='Birch Hall'):
        return [name, site, 'Acme', 'Switch 24', 'Access', 'active', address, None]

    def networks(self, import_):
        found = self.client.get(self.page('import_check', import_)).context['networks']
        return {item['prefix']: item for item in found}

    def test_add_and_undo(self):
        vlan = VLAN.objects.create(vid=100, name='Management')
        import_, _page = self.check(
            self.row('sw-1', '192.0.2.10'),  # has a prefix
            self.row('sw-2', '198.51.100.9'), self.row('sw-3', '198.51.100.10/25'),  # the mask in the file counts
            self.row('sw-4', '203.0.113.4'), self.row('sw-5', '203.0.113.5', 'Pine Yard'))
        found = self.networks(import_)
        self.assertEqual({name: (item['count'], item['site']) for name, item in found.items()}, {
            '198.51.100.0/25': (2, 'Birch Hall'), '203.0.113.0/24': (2, '')})
        key = found['198.51.100.0/25']['key']
        form = self.client.get(self.page('import_prefix', import_), {'key': key})
        self.assertContains(form, 'value="198.51.100.0/25"')
        for wrong in ('', '198.51.100.0', '10/8', '198.51.100.0/99', '192.0.2.0/25', '233.252.0.0/24'):
            page = self.fix(import_, 'prefix', key, prefix=wrong)
            self.assertTrue(page.context['errors'], wrong)
        self.fix(import_, 'prefix', key, prefix='198.51.100.7/24', site='Birch Hall', vlan=str(vlan.pk))
        self.fix(import_, 'prefixes', use=[found['203.0.113.0/24']['key']])
        self.assertEqual(self.networks(import_), {})
        self.assertEqual(Prefix.objects.count(), 1)  # nothing is saved yet
        import_.refresh_from_db()
        self.assertEqual(import_.rows.get(number=3).preview['mgmt_ip'], {
            'text': '198.51.100.9/24', 'note': 'mask_prefix', 'interface': 'Vlan100'})

        self.import_rows(import_)
        prefix = Prefix.objects.get(prefix='198.51.100.0/24')
        self.assertEqual((prefix.scope, prefix.vlan, prefix.status), (self.site, vlan, 'active'))
        self.assertIsNone(Prefix.objects.get(prefix='203.0.113.0/24').scope)
        self.assertEqual(str(Device.objects.get(name='sw-4').primary_ip4), '203.0.113.4/24')
        self.client.post(self.page('import_undo', import_))
        self.assertEqual([str(item) for item in Prefix.objects.all()], ['192.0.2.0/25'])

    def test_correct_a_wrong_mask(self):
        """A size that was corrected in the list or later also corrects the addresses."""
        import_, _page = self.check(
            self.row('sw-1', '198.51.100.9/26'), self.row('sw-2', '198.51.100.70/26'),
            self.row('sw-3', '203.0.113.3/32'))
        found = self.networks(import_)
        first, second, host = (found[name]['key'] for name in ('198.51.100.0/26', '198.51.100.64/26', '203.0.113.0/24'))
        # Nothing is saved when one of them is wrong, and what was entered stays.
        page = self.fix(import_, 'prefixes', use=[first, host], **{
            f'prefix-{first}': '198.51.100.0/24', f'replace-{first}': 'on', f'prefix-{host}': 'wrong'})
        self.assertContains(page, 'value="198.51.100.0/24"')
        self.assertContains(page, 'value="wrong"')
        import_.refresh_from_db()
        self.assertEqual(import_.fixes, [])

        # The second network is within the corrected first one.
        self.fix(import_, 'prefixes', use=[first, second, host], **{
            f'prefix-{first}': '198.51.100.0/24', f'replace-{first}': 'on',
            f'prefix-{second}': '198.51.100.64/26', f'replace-{second}': 'on', f'prefix-{host}': '203.0.113.0/24'})
        import_.refresh_from_db()
        self.assertEqual([fix['prefix'] for fix in import_.fixes], ['198.51.100.0/24', '203.0.113.0/24'])

        def shown():
            return [row.preview['mgmt_ip']['text'] for row in import_.rows.all()]
        self.assertEqual(shown(), ['198.51.100.9/24', '198.51.100.70/24', '203.0.113.3/32'])

        # Edit after it was added.
        name = import_.fixes[0]['id']
        form = self.client.get(self.page('import_prefix', import_), {'fix': name})
        self.assertContains(form, 'instead of /26 in the file')
        self.fix(import_, 'prefix', fix=name, prefix='198.51.100.0/25', replace='on')
        self.assertEqual(shown(), ['198.51.100.9/25', '198.51.100.70/25', '203.0.113.3/32'])
        self.fix(import_, 'prefix', fix=name, prefix='198.51.100.0/25')
        self.assertEqual(shown()[0], '198.51.100.9/26')
        self.fix(import_, 'prefix', fix=name, prefix='198.51.100.0/23', replace='on')
        self.import_rows(import_)
        self.assertEqual(str(Device.objects.get(name='sw-2').primary_ip4), '198.51.100.70/23')
        self.assertTrue(Prefix.objects.filter(prefix='198.51.100.0/23').exists())

    def test_failed_prefix_holds_back_its_rows(self):
        import_, _page = self.check(self.row('sw-1', '192.0.2.10'), self.row('sw-2', '198.51.100.9'))
        network, = self.networks(import_).values()
        self.fix(import_, 'prefix', network['key'], prefix='198.51.100.0/24', site='Birch Hall')
        Site.objects.filter(pk=self.site.pk).update(name='Elm Court')
        self.import_rows(import_)
        self.assertFalse(Prefix.objects.filter(prefix='198.51.100.0/24').exists())
        self.assertFalse(Device.objects.filter(name='sw-2').exists())

    def test_new_site_and_vrf(self):
        """A prefix can belong to a site that is added in the same import."""
        vrf = VRF.objects.create(name='Blue')
        import_, page = self.check(self.row('sw-1', '192.0.2.10', 'Elm Court'), mgmt_vrf='Blue')
        group, = page.context['groups']
        self.fix(import_, 'add', group['key'], **{'data-name': 'Elm Court', 'data-status': 'active'})
        network, = self.networks(import_).values()
        self.assertEqual((network['vrf'], network['site']), ('Blue', 'Elm Court'))
        self.fix(import_, 'prefixes', use=[network['key']])
        self.import_rows(import_)
        prefix = Prefix.objects.get(vrf=vrf)
        self.assertEqual((str(prefix), prefix.scope.name), ('192.0.2.0/24', 'Elm Court'))

    def test_permission(self):
        user = User.objects.create_user('limited')
        permission = ObjectPermission.objects.create(name='Import', actions=['view', 'add', 'change'])
        permission.object_types.set(ContentType.objects.get_for_models(
            Import, Site, Manufacturer, DeviceType, DeviceRole, Device, Interface, IPAddress).values())
        permission.users.add(user)
        self.client.force_login(user)
        import_, page = self.check(self.row('sw-1', '198.51.100.9'))
        self.assertEqual(page.context['networks'], [])
        self.assertContains(page, 'Use This Mask')
        key = import_.check_result['networks'][0]['key']
        self.assertEqual(self.client.get(self.page('import_prefix', import_), {'key': key}).status_code, 404)
        self.assertEqual(self.fix(import_, 'prefixes', use=[key]).status_code, 404)


class DnsNameTest(ImportTestCase):
    headers = ['Hostname', 'Site', 'Manufacturer', 'Model', 'Role', 'Status', 'IP', 'DNS name']

    def row(self, name, address=None, dns=None):
        return [name, 'Birch Hall', 'Acme', 'Switch 24', 'Access', 'active', address, dns]

    def address(self, name, address, dns=''):
        """A device with a primary IP address."""
        device = self.device(name)
        port = Interface.objects.create(device=device, name='mgmt0', type='other')
        device.primary_ip4 = IPAddress.objects.create(address=address, dns_name=dns, assigned_object=port)
        device.save()
        return device.primary_ip4

    def test_saved_on_the_address(self):
        self.address('sw-2', '192.0.2.2/25', 'old.example.com')
        self.address('sw-3', '192.0.2.3/25', 'old-3.example.com')
        self.address('sw-4', '192.0.2.4/25', 'sw-4.example.com')
        self.address('sw-5', '192.0.2.5/25', 'sw-5.example.com')
        IPAddress.objects.create(address='192.0.2.6/25', dns_name='free.example.com')
        import_, _page = self.check(
            self.row('sw-1', '192.0.2.1, 192.0.2.11, 2001:db8::1', 'SW-1.example.com.'),
            self.row('sw-2', '192.0.2.2', 'sw-2.example.com'),
            self.row('sw-3', None, 'sw-3.example.com'),  # the primary address that it has
            self.row('sw-4', '192.0.2.4', 'SW-4.example.com'),
            self.row('sw-5', '192.0.2.5'),  # a blank cell changes nothing
            self.row('sw-6', '192.0.2.6', 'sw-6.example.com'), headers=self.headers)
        rows = list(import_.rows.all())
        self.assertEqual([row.state for row in rows], ['new', 'change', 'change', 'same', 'same', 'new'])
        self.assertEqual([row.preview.get('mgmt_dns', {}).get('old') for row in rows], [
            None, 'old.example.com', 'old-3.example.com', None, None, 'free.example.com'])
        self.import_rows(import_)
        names = {str(address.address.ip): address.dns_name for address in IPAddress.objects.all()}
        self.assertEqual(names, {
            '192.0.2.1': 'sw-1.example.com', '192.0.2.11': '', '2001:db8::1': 'sw-1.example.com',
            **{f'192.0.2.{number}': f'sw-{number}.example.com' for number in range(2, 7)}})
        self.client.post(self.page('import_undo', import_))
        self.assertEqual(IPAddress.objects.get(address='192.0.2.3/25').dns_name, 'old-3.example.com')

    def test_without_an_address(self):
        """The name goes to Comments, and never to another address than the one in the row."""
        self.device('sw-2', comments='Old text')
        self.address('sw-3', '192.0.2.3/25', 'sw-3.example.com')
        self.address('owner', '192.0.2.9/25')
        import_, page = self.check(
            self.row('sw-1', 'DHCP', 'sw-1.example.com'), self.row('sw-2', None, 'sw-2.example.com'),
            self.row('sw-3', '192.0.2.9', 'other.example.com'), headers=self.headers, comments='replace')
        self.fix(import_, 'clear', page.context['groups'][0]['key'])
        page = self.client.get(self.page('import_check', import_))
        self.assertContains(page, '3 DNS names are added to Comments')
        self.import_rows(import_)
        self.assertEqual(dict(Device.objects.values_list('name', 'comments')), {
            'sw-1': 'DNS name: sw-1.example.com', 'sw-2': 'Old text\n\nDNS name: sw-2.example.com',
            'sw-3': 'DNS name: other.example.com', 'owner': ''})
        self.assertEqual(IPAddress.objects.get(address='192.0.2.3/25').dns_name, 'sw-3.example.com')
        # Nothing is added twice.
        again, _page = self.check(self.row('sw-2', None, 'sw-2.example.com'), headers=self.headers)
        self.assertEqual(again.rows.get().state, 'same')

    def test_wrong_names(self):
        import_, page = self.check(
            self.row('sw-1', '192.0.2.1', 'https://sw-1.example.com:8443/login'),
            self.row('sw-2', '192.0.2.2', 'not registered yet'), self.row('sw-3', '192.0.2.3', '192.0.2.3'),
            self.row('sw-4', '192.0.2.4', 'http://sw-4.example.com/'), headers=self.headers)
        found = page.context['suggested']
        self.assertEqual({item['new'] for item in found}, {'sw-1.example.com', 'sw-4.example.com'})
        groups = page.context['groups']
        self.assertEqual(len(groups), 2)
        self.fix(import_, 'suggestions', use=[item['key'] for item in found])
        for group in groups:
            self.assertTrue(group['can_blank'])
            self.fix(import_, 'clear', group['key'])
        self.import_rows(import_)
        self.assertEqual(set(IPAddress.objects.values_list('dns_name', flat=True)), {
            'sw-1.example.com', 'sw-4.example.com', ''})

    def test_columns(self):
        names = ['sw-1.example.com', 'sw-2.example.com']
        for headers, values, expected in (
            (['Hostname'], [names], ['name']),
            (['Hostname', 'FQDN'], [['sw-1', 'sw-2'], names], ['name', 'mgmt_dns']),
            (['Hostname', 'Name'], [names, ['sw-1', 'sw-2']], ['mgmt_dns', 'name']),
            (['Name', 'Hostname'], [['A', 'B'], names], ['name', 'mgmt_dns']),
            (['Name', 'Hostname'], [['A', 'B'], ['sw-1', 'sw-2']], ['name', 'comments']),
            (['Name', 'IP', 'DNS'], [['A', 'B'], ['192.0.2.1', '192.0.2.2'], ['198.51.100.1', '198.51.100.2']],
             ['name', 'mgmt_ip', 'comments']),
        ):
            for label in ('dcim.device', 'virtualization.virtualmachine'):
                with self.subTest(headers=headers, label=label):
                    found = suggest(get_type(label), headers, list(map(list, zip(*values))), self.admin)
                    # Without a domain, the host name of a virtual machine can be the device that it runs on.
                    fields = ['comments' if item['field'] == 'device' else item['field'] for item in found]
                    self.assertEqual(fields, expected)

    def test_virtual_machine(self):
        cluster = Cluster.objects.create(name='Cluster 1', type=ClusterType.objects.create(name='Lab', slug='lab'))
        import_, _page = self.check(
            ['vm-1', 'active', cluster.name, '192.0.2.20', 'vm-1.example.com'],
            headers=['Name', 'Status', 'Cluster', 'IP', 'FQDN'], label='virtualization.virtualmachine')
        self.import_rows(import_)
        self.assertEqual(VirtualMachine.objects.get().primary_ip4.dns_name, 'vm-1.example.com')

    def test_permission_for_the_address(self):
        """A user who may change devices only cannot change the DNS name of an address."""
        self.address('sw-1', '192.0.2.1/25', 'old.example.com')
        user = User.objects.create(username='limited')
        for model, actions in (
            (Device, ['view', 'add', 'change']), (DeviceType, ['view']), (DeviceRole, ['view']), (Site, ['view']),
            (Manufacturer, ['view']), (IPAddress, ['view']), (Import, ['view', 'add', 'change', 'delete']),
        ):
            permission = ObjectPermission.objects.create(name=model.__name__, actions=actions)
            permission.object_types.add(ContentType.objects.get_for_model(model))
            permission.users.add(user)
        self.client.force_login(user)
        import_, _page = self.check(self.row('sw-1', None, 'new.example.com'), headers=self.headers)
        self.assertEqual(import_.rows.get().state, 'problem')
        self.assertNotIn('old.example.com', str(import_.rows.get().preview))

class CleanUpTest(ImportTestCase):
    """Domains are removed and capitals are changed, as selected for each column."""
    headers = ['Name', 'Serial', 'Site', 'Manufacturer', 'Model', 'Role', 'Status', 'IP']

    def row(self, name, serial=None, ip=None, site='Birch Hall'):
        return [name, serial, site, 'Acme', 'Switch 24', 'Access', 'active', ip]

    def test_clean_up(self):
        self.device('sw-2', serial='abc2')
        self.device('sw-3.example.com')  # imported earlier, with its domain
        rows = [self.row('sw-1.lab.example.com', 'abc1', '192.0.2.1'), self.row('sw-2.example.com', 'abc2'),
                self.row('sw-3.example.com'), self.row('192.0.2.4'), self.row('sw-5 v1.2', 'ask reception')]
        options = {'case-0': 'upper', 'domain-0': 'on', 'dns-0': 'on', 'case-1': 'upper'}
        import_, page = self.check(*rows, headers=self.headers, **options)
        self.assertEqual([row.state for row in import_.rows.all()], ['new', 'change', 'change', 'new', 'problem'])
        # An asterisk stands for a name that differs only by the clean-up. The old name is not crossed out.
        self.assertContains(page, 'In NetBox: sw-3.example.com')
        self.assertNotContains(page, 'line-through">sw-')
        # A value from Edit Rows is used as it is.
        import_.fixes = [*import_.fixes, fixes.make('edit', to={'serial': 'Abc-2'}, text='', rows=[3])]
        import_.save()
        # A remark is moved to Comments as it is in the file.
        self.fix(import_, 'remark:comments', page.context['groups'][0]['key'])
        # A name that is typed is used as it is, and the DNS name is still the one in the file.
        self.client.post(self.page('import_row', import_, number=2), {'action': 'save', 'field-name': 'Core-1'})
        self.import_rows(import_)
        self.assertEqual(set(Device.objects.values_list('name', 'serial')), {
            ('Core-1', 'ABC1'), ('SW-2', 'Abc-2'), ('SW-3', ''), ('192.0.2.4', ''), ('SW-5 V1.2', '')})
        self.assertEqual(IPAddress.objects.get().dns_name, 'sw-1.lab.example.com')
        self.assertIn('ask reception', Device.objects.get(name='SW-5 V1.2').comments)

        # The choice is remembered for the next file, and nothing changes without it.
        saved = SavedMatch.objects.get()
        self.assertEqual(saved.options['cleanup'], {
            'name': {'case': 'upper', 'domain': True, 'dns': True}, 'serial': {'case': 'upper'}})
        self.assertContains(self.client.get(saved.get_absolute_url()), 'uppercase, no domain')
        again, _page = self.check(self.row('sw-9.example.com', 'abc9'), headers=self.headers)
        self.assertEqual(again.rows.get().preview['name']['text'], 'sw-9.example.com')

    def test_same_name_after_the_clean_up(self):
        import_, page = self.check(
            self.row('sw-1.a.example.com'), self.row('sw-1.b.example.com'),
            self.row('sw-1.c.example.com', site='Pine Yard'),
            headers=self.headers, **{'domain-0': 'on'})
        self.assertEqual([row.state for row in import_.rows.all()], ['problem', 'problem', 'new'])
        self.assertIn('"sw-1.a.example.com", "sw-1.b.example.com"', page.context['groups'][0]['text'])

    def test_match_by_serial_number(self):
        device = self.device('sw-1', serial='abc1')
        import_, _page = self.check(self.row('sw-1', 'Abc1'), headers=self.headers, match_by='serial',
                                    **{'case-1': 'upper'})
        self.import_rows(import_)
        device.refresh_from_db()
        self.assertEqual((device.serial, Device.objects.count()), ('ABC1', 1))

    def test_device_of_an_interface(self):
        device = self.device('SW-1')
        rows = [['sw-1.example.com', 'Eth1', 'other', 'on']]
        import_, _page = self.check(
            *rows, headers=['Device', 'Name', 'Type', 'Label'], label='dcim.interface',
            **{'case-0': 'upper', 'domain-0': 'on', 'domain-1': 'on'})
        self.assertEqual(import_.options['cleanup'], {'device': {'case': 'upper', 'domain': True}})
        self.import_rows(import_)
        self.assertEqual(Interface.objects.get().device, device)


class FileTest(ImportTestCase):
    def test_finnish_csv(self):
        text = ('Nimi;Toimipiste;Valmistaja;Malli;Rooli;Tila;Salasana\n'
                'kytkin-1;Birch Hall;Acme;Switch 24;Access;Käytössä;hunter2\n')
        import_, page = self.check(name='laitteet.csv', content=text.encode('cp1252'))
        self.assertEqual(
            import_.options['columns'], ['name', 'site', 'manufacturer', 'device_type', 'role', 'status', ''])
        self.assertEqual(page.context['groups'][0]['suggestions'][0]['label'], 'Active')
        self.assertNotIn('hunter2', str(import_.sheets) + str(import_.rows.get().values))

    def test_wrong_column_names(self):
        """Values under the wrong name, and misspelled names."""
        import_, _page = self.check(
            ['sw-1', 'Birch Hall', '02:00:5e:10:00:01', 'AB177'], ['sw-2', 'Pine Yard', '02:00:5e:10:00:02', 'AB277'],
            headers=['Nmae', 'Site', 'Serial', 'MAC'])
        self.assertEqual(import_.options['columns'], ['name', 'site', 'mgmt_mac', 'serial'])
        # The next file has them in the right place, so the remembered matches of these two are not used.
        import_, _page = self.check(
            ['sw-1', 'Birch Hall', 'AB177', '02:00:5e:10:00:01'], headers=['Nmae', 'Site', 'Serial', 'MAC'])
        self.assertEqual(import_.options['columns'], ['name', 'site', 'serial', 'mgmt_mac'])

    def test_columns_without_a_field(self):
        """They go to Comments, except a column that only counts the rows."""
        head = ['No', *HEADERS[:6], 'Switch', 'Switch port', 'Password']
        rows = [[number, f'sw-{number}', 'Birch Hall', 'Acme', 'Switch 24', 'Access', 'active', 'core-1', port, 'x']
                for number, port in ((1, 'port 7'), (2, None))]
        import_, page = self.check(*rows, headers=head)
        # The arrow of a row and Edit Row show every column of the file, but no passwords.
        shown = {item['name']: (item['text'], item['use']) for item in page.context['rows'][0]['file_columns']}
        self.assertEqual(list(shown), head)
        self.assertEqual(
            [shown[name] for name in ('No', 'Name', 'Password')],
            [('1', 'not imported'), ('sw-1', ''), ('', 'not imported or saved')])
        self.assertContains(self.client.get(self.page('import_row', import_, number=2)), 'Switch port')
        self.assertEqual(import_.options['columns'][0], '')
        self.assertEqual(import_.options['columns'][-3:], ['comments', 'comments', ''])
        self.import_rows(import_)
        self.assertEqual(dict(Device.objects.values_list('name', 'comments')), {
            'sw-1': 'Switch: core-1\n\nSwitch port: port 7', 'sw-2': 'Switch: core-1'})

    def test_object_type_is_selected_first(self):
        page = self.client.post(self.page('import_new'), {'cells': 'Name\tIP\nsw-1\t192.0.2.1'})
        self.assertContains(page, 'Select an object type.')
        self.assertContains(page, 'Interfaces (Virtualization)')  # not the ones of devices
        self.assertContains(page, 'sw-1')  # nothing has to be pasted again
        self.assertFalse(Import.objects.exists())
        # A list of hosts is about devices, unless something in it is only true for virtual machines.
        allowed = {'dcim.device', 'virtualization.virtualmachine'}
        self.assertEqual(guess_type(['Hostname', 'IP', 'MAC'], allowed), 'dcim.device')
        self.assertEqual(guess_type(['Hostname', 'IP', 'RAM'], allowed), 'virtualization.virtualmachine')

    def test_sheets_with_different_columns(self):
        book = Workbook()
        book.active.title = 'Sites'
        for row in (['Site', 'Slug', 'Status'], ['Oak Court', 'oak-court', 'active']):
            book.active.append(row)
        sheet = book.create_sheet('Prefixes')
        for row in (['Prefix', 'Status'], ['198.51.100.0/24', 'active']):
            sheet.append(row)
        buffer = io.BytesIO()
        book.save(buffer)
        import_, _page = self.check(content=buffer.getvalue(), label='dcim.site')
        self.import_rows(import_)
        self.assertTrue(Site.objects.filter(name='Oak Court').exists())
        other, = self.client.get(self.page('import', import_)).context['sheets']
        self.assertEqual((other['name'], other['rows'], other['import']), ('Prefixes', 1, None))
        page = self.client.post(self.page('import_sheet', import_), {'sheet': other['index']}, follow=True)
        self.assertEqual((page.context['type'], page.context['headers']), ('ipam.prefix', ['Prefix', 'Status']))
        self.assertEqual(self.client.post(self.page('import_sheet', import_), {'sheet': '9'}).status_code, 404)

    def test_excel_values(self):
        """What readers.py takes from an Excel file besides plain text."""
        book = Workbook()
        sheet = book.active
        for row in (['Name', 'Site', 'Installed', 'Asset Tag', 'Draws Power', 'Uptime'],
                    [' sw-1 ', 'Birch Hall', datetime.date(2024, 3, 1), 7, True, datetime.timedelta(hours=30)],
                    ['sw-2', None, datetime.datetime(2024, 3, 1, 9, 30), 12.5, False, 1e15]):
            sheet.append(row)
        sheet['D2'].number_format = '0000'
        sheet.merge_cells('B2:B3')
        sheet['A3'].comment = Comment('Replace soon', 'admin')
        sheet.row_dimensions[3].hidden = True
        for number in range(4, 200):
            sheet.cell(number, 1).number_format = '0.00'  # blank, but with a format
        book.create_sheet('Hidden').sheet_state = 'hidden'
        buffer = io.BytesIO()
        book.save(buffer)
        found, = readers.read('list.xlsx', buffer.getvalue())
        self.assertEqual(found['rows'][1:], [
            ['sw-1', 'Birch Hall', '2024-03-01', '0007', 'true', '1 day, 6:00:00'],
            ['sw-2', 'Birch Hall', '2024-03-01 09:30:00', '12.5', 'false', '1.000000E+15']])
        self.assertEqual(found['notes'], {'comments': {'3': 'Replace soon'}, 'merged': 1, 'hidden': 1})

    def test_too_much_data(self):
        """A file that would fill the memory of the server gets a message instead."""
        content = excel(HEADERS, *[[f'sw-{number}', 'Birch Hall'] for number in range(200)])
        aliases = b'a: &a [x, x, x, x, x, x, x, x]\n' + b''.join(
            b'%c: &%c [%s]\n' % (name, name, b', '.join([b'*%c' % (name - 1)] * 8)) for name in b'bcdefghijklm')
        for name, data, limit, value in (
            ('cells.xlsx', content, 'MAX_CELLS', 300),
            ('text.xlsx', content, 'MAX_TEXT', 300),
            ('lists.yaml', aliases, 'MAX_TEXT', 100000),
            ('values.yaml', b'- name: sw-1\n' * 50, 'MAX_YAML_VALUES', 50),
        ):
            with self.subTest(name), mock.patch.object(readers, limit, value):
                page = self.client.post(self.page('import_new'), {
                    'file': SimpleUploadedFile(name, data), 'type': 'dcim.device'})
                self.assertContains(page, 'too much data')
        with mock.patch.object(readers, 'get_number', return_value=100):
            with self.assertRaisesMessage(readers.ReadError, 'up to 100 rows'):
                readers.read('rows.xlsx', content)

    def test_downloads_have_no_formulas(self):
        import_, _page = self.check(['=1+1', 'Nowhere', 'Acme', 'Switch 24', 'Access', 'active', None, None])
        for url in (self.page('import_problems', import_), self.page('template') + '?type=dcim.device'):
            sheet = load_workbook(io.BytesIO(self.client.get(url).content)).worksheets[0]
            self.assertNotIn('f', {cell.data_type for row in sheet for cell in row})

    def test_bad_input_is_no_server_error(self):
        for name, content in (('a.xlsx', b'PK\x03\x04no'), ('a.json', b'{'), ('a.exe', b'\0\1'), ('a.csv', b'a;b\n'),
                              ('b.csv', b'a,b\n' + b',' * 200000)):
            file = SimpleUploadedFile(name, content)
            self.assertEqual(self.client.post(
                self.page('import_new'), {'file': file, 'type': 'dcim.device'}, follow=True).status_code, 200)
        import_, _page = self.check(['sw-1', 'Nowhere', 'Acme', 'Switch 24', 'Access', 'active', None, None])
        for text in ('²', '-1', '9' * 30, 'x'):
            page = self.client.get(self.page('import_check', import_), {'page': text, 'state': text, 'problem': text})
            self.assertEqual(page.status_code, 200)
            self.assertEqual(self.fix(import_, 'suggestion:' + text, text).status_code, 404)
        self.assertEqual(self.fix(import_, 'undo', id='\0').status_code, 400)


class ReplaceTest(ImportTestCase):
    """NetBox's Import buttons lead here, so everything its own import page can do has to work here too."""

    def test_import_page_opens_the_plugin(self):
        page = self.client.get(reverse('dcim:device_bulk_import'), follow=True)
        self.assertEqual(page.redirect_chain[0][0], self.page('import_new') + '?type=dcim.device')
        self.assertContains(page, reverse('dcim:device_bulk_import') + '?netbox=1')
        for url in (reverse('dcim:device_bulk_import') + '?netbox=1', reverse('users:user_bulk_import')):
            self.assertEqual(self.client.get(url).status_code, 200)
        with override_settings(PLUGINS_CONFIG={'netbox_import': {'replace_netbox_import': False}}):
            self.assertEqual(self.client.get(reverse('dcim:device_bulk_import')).status_code, 200)
        # Somebody who may not use the plugin keeps NetBox's page.
        user = User.objects.create_user('no-plugin')
        permission = ObjectPermission.objects.create(name='devices', actions=['add', 'view'])
        permission.object_types.set([ContentType.objects.get_for_model(Device)])
        permission.users.set([user])
        self.client.force_login(user)
        self.assertEqual(self.client.get(reverse('dcim:device_bulk_import')).status_code, 200)

    def test_import_page_without_a_fixed_type(self):
        """Plugins can have one import page for several types. It must not break the pages of this plugin."""
        class SharedImportView(BulkImportView):
            queryset = None

        views = {'shared': [{'name': 'bulk_import', 'view': SharedImportView}]}
        with mock.patch.dict(registry['views']['dcim'], views):
            page = self.client.get(self.page('import_new'))
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, 'dcim.shared')
        # A visit to the page itself is left to the other plugin.
        request = RequestFactory().get('/')
        request.user = self.admin
        self.assertIsNone(ImportPageMiddleware(None).process_view(request, SharedImportView.as_view(), (), {}))

    def test_exported_ids(self):
        device = self.device('old-name')
        rows = [['ID', 'Name', 'Status'], [device.pk, 'old-name', 'planned']]
        import_, _page = self.check(*rows[1:], headers=rows[0], label='dcim.device', match_by='serial')
        self.assertEqual(import_.options['columns'][0], 'id')
        self.import_rows(import_)
        device.refresh_from_db()
        self.assertEqual(device.status, 'planned')
        # A list that numbers its own rows is something else.
        import_, _page = self.check([device.pk, 'other', 'active'], headers=rows[0], label='dcim.device')
        self.assertEqual(import_.options['columns'][0], '')

    def test_device_type_file_with_interfaces(self):
        text = ('manufacturer: Acme\nmodel: Switch 96\nslug: switch-96\nu_height: 2\ninterfaces:\n'
                '  - {name: port1, type: 1000base-t}\n  - {name: port2, type: 1000base-t}\n')
        url = self.page('import_new')
        for state in ('new', 'same'):
            shown = self.client.post(url, {
                'file': SimpleUploadedFile('a.yaml', text.encode()), 'type': 'dcim.devicetype'}, follow=True).context
            import_ = Import.objects.latest('pk')
            self.assertEqual(shown['type'], 'dcim.devicetype')
            columns = self.client.post(self.page('import_file', import_), {
                'shown_sheet': 0, 'sheet': 0, 'type': shown['type'], 'header_row': 1}, follow=True).context['rows']
            self.client.post(self.page('import_columns', import_), {
                f'column-{row["index"]}': row['field'] for row in columns})
            self.assertEqual([row.state for row in import_.rows.all()], [state])
            self.import_rows(import_)
            self.assertEqual(DeviceType.objects.get(model='Switch 96').interfacetemplates.count(), 2)


class PermissionTest(ImportTestCase):
    def test_messy_list(self):
        """Remarks in wrong columns, other spellings, headings and unknown rooms: few answers for many rows."""
        head = ['Nr', 'Building', 'Room', 'Hostname', 'Type', 'Manufacturer', 'Model', 'S/N', 'MAC', 'IP',
                'State', 'Notes']
        macs = ['2:1a:2b:0:1:1', '021a.2b00.0102', 'MAC: 02-1A-2B-00-01-03', '02:1A:2B:00:01:04 (wifi)',
                'O2:1A:2B:00:01:05', 'not readable', None]
        rows = [[number, 'Birch Hall', f'{number}01', f'sw-{number}', 'Access', 'Acme', 'Switch 24', f'S{number}', mac,
                 f'192.0.2.{number}', state, None]
                for number, (mac, state) in enumerate(zip(macs, ['OK', 'ok', 'in use', *['active'] * 4]), start=1)]
        rows[4][6] = 'Switch 42'  # looks like Switch 24, but is another model
        rows[5][7], rows[5][9], rows[6][9] = 'see photo', 'ask reception', '192.0.2.7 (old)'
        import_, page = self.check(['BIRCH HALL'], *rows, headers=head, label='dcim.device')
        self.assertEqual(import_.rows.count(), 7)  # without the heading
        self.assertEqual({item['new'] for item in page.context['suggested']}, {'Active', '02:1A:2B:00:01:05'})
        self.assertEqual([item['count'] for item in page.context['missing']], [7])
        self.fix(import_, 'suggestions', use=[item['key'] for item in page.context['suggested']])
        self.fix(import_, 'addall:location')
        for group in self.client.get(self.page('import_check', import_)).context['groups']:
            self.fix(import_, 'suggestion:0' if group['field'] == 'device_type' else 'remark:comments', group['key'])
        self.import_rows(import_)
        self.assertEqual(import_.status, 'imported')
        self.assertEqual(
            sorted(str(mac.mac_address)[-2:] for mac in MACAddress.objects.all()), ['01', '02', '03', '04', '05'])
        device = Device.objects.get(name='sw-6')
        self.assertEqual((device.serial, device.primary_ip4, device.location.name), ('', None, '601'))
        for text in ('S/N: see photo', 'MAC: not readable', 'IP: ask reception'):
            self.assertIn(text, device.comments)
        self.assertEqual(str(Device.objects.get(name='sw-7').primary_ip4), '192.0.2.7/25')

    def test_street_address_instead_of_a_name(self):
        """An address leads to the site that has it in NetBox, also from the column of a location."""
        Site.objects.filter(pk=self.site.pk).update(physical_address='Mallikatu 12\r\n00100 Esimerkkilä')
        Site.objects.filter(pk=self.other_site.pk).update(physical_address='Oak Street 5, Sampletown')
        Site.objects.create(name='Elm Shed', slug='elm-shed', physical_address='Oak St. 5, Sampletown')

        def rows(*places):
            return [[f'sw-{number}', *place, 'Acme', 'Switch 24', 'Access', 'active']
                    for number, place in enumerate(places, start=1)]

        tail = ['Manufacturer', 'Model', 'Role', 'Status']
        import_, page = self.check(*rows(
            ['mallikatu 12, 00100 esimerkkila'], ['Mallikatu 12'], ['Mallikatu 12 B'], ['Mallikatu 14'],
            ['Oak Street 5']), headers=['Name', 'Sijainti', *tail])
        # Another entrance is a question of its own, another house number is not suggested.
        self.assertEqual([item['new'] for item in page.context['suggested']], ['Birch Hall', 'Birch Hall'])
        found = {group['value']: [item['label'] for item in group['suggestions']] for group in page.context['groups']}
        self.assertEqual(found, {
            'Mallikatu 12 B': ['Birch Hall'], 'Mallikatu 14': [], 'Oak Street 5': ['Elm Shed', 'Pine Yard']})
        self.assertContains(page, 'Use Pine Yard')
        self.fix(import_, 'suggestions', use=[item['key'] for item in page.context['suggested']])
        self.import_rows(import_)
        self.assertEqual(Device.objects.filter(site=self.site).count(), 2)

        device = Device.objects.get(name='sw-2')
        device.location = Location.objects.create(name='101', slug='101', site=self.site)
        device.save()
        import_, page = self.check(*rows(
            [None, 'Mallikatu 12'], ['Birch Hall', 'Mallikatu 12'], ['Pine Yard', 'Mallikatu 12']),
            headers=['Name', 'Site', 'Location', *tail])
        self.assertEqual({item['new'] for item in page.context['suggested']}, {'Site Birch Hall'})
        self.assertContains(page, 'This is the physical address of another site: Birch Hall.')
        self.fix(import_, 'suggestions', use=[item['key'] for item in page.context['suggested']])
        # The location is not cleared.
        self.assertEqual([row.state for row in import_.rows.all()], ['same', 'same', 'problem'])

    def test_rack_in_another_location(self):
        """NetBox wants a device where its rack is. The user decides which of the two is right."""
        Rack.objects.create(name='A1', site=self.site)
        head = ['Name', 'Site', 'Room', 'Rack', 'U', 'Face', 'Manufacturer', 'Model', 'Role', 'Status']
        row = ['sw-1', 'Birch Hall', '101', 'A1', '4', 'Front', 'Acme', 'Switch 24', 'Access', 'active']
        import_, page = self.check(row, ['sw-2', *row[1:3], 'B7', *row[4:]], headers=head)
        groups = {group['kind']: group for group in page.context['groups']}
        self.fix(import_, 'racklocation', groups['rack_location']['key'])
        # A new rack comes with its location.
        for name in ('location', 'rack'):
            groups = self.client.get(self.page('import_check', import_)).context['groups']
            group = next(group for group in groups if group['field'] == name)
            form = self.client.get(self.page('import_panel', import_), {'key': group['key'], 'action': 'add'}).context
            self.fix(import_, 'add', group['key'], **{item['name']: item['value'] for item in form['inputs']})
        self.import_rows(import_)
        self.assertIsNone(Device.objects.get(name='sw-1').location)
        self.assertEqual(Device.objects.get(name='sw-2').rack.location.name, '101')

    def log_in_limited(self, *permissions):
        user = User.objects.create_user('limited')
        for model, actions, constraints in permissions:
            permission = ObjectPermission.objects.create(name=model.__name__, actions=actions, constraints=constraints)
            permission.object_types.add(ContentType.objects.get_for_model(model))
            permission.users.add(user)
        self.client.force_login(user)

    def test_number_of_parts(self):
        """NetBox shows the tabs of a device only if it has counted its parts. Conditions are checked in between."""
        InterfaceTemplate.objects.create(device_type=self.device_type, name='eth0', type='other')
        ConsolePortTemplate.objects.create(device_type=self.device_type, name='con0')
        self.log_in_limited(
            (Import, ['add', 'view'], None), (Device, ['add', 'change', 'view'], {'site__name': 'Birch Hall'}),
            *((model, ['add', 'view'], None) for model in (
                Site, Manufacturer, DeviceType, DeviceRole, Prefix, Interface, IPAddress)))
        import_, _page = self.check(
            ['sw-1', 'Birch Hall', 'Acme', 'Switch 24', 'Access', 'active', '192.0.2.10', None])
        self.import_rows(import_)
        self.assertEqual(
            list(Device.objects.values_list('name', 'interface_count', 'console_port_count')), [('sw-1', 2, 1)])

    def test_new_owners(self):
        """Owners are added like other missing objects. A long name is not a remark."""
        head = ['Name', 'Site', 'Manufacturer', 'Model', 'Role', 'Status', 'Owner']
        rows = [[f'sw-{number}', 'Birch Hall', 'Acme', 'Switch 24', 'Access', 'active', owner]
                for number, owner in enumerate(['Robin Sample', 'Robin Sample', 'Kim van Example'], start=1)]
        import_, page = self.check(*rows, headers=head)
        groups = {group['value']: group for group in page.context['groups']}
        self.assertEqual({name: (group['kind'], group['can_add']) for name, group in groups.items()}, {
            'Robin Sample': ('missing', True), 'Kim van Example': ('missing', True)})
        for name, group in groups.items():
            form = self.client.get(self.page('import_panel', import_), {'key': group['key'], 'action': 'add'}).context
            self.assertEqual({item['name']: item['value'] for item in form['inputs']}['data-name'], name)
            self.fix(import_, 'add', group['key'], **{'data-name': name})
        self.assertFalse(Owner.objects.exists())
        self.import_rows(import_)
        self.assertEqual(list(Device.objects.order_by('name').values_list('owner__name', flat=True)),
                         ['Robin Sample', 'Robin Sample', 'Kim van Example'])
        # NetBox has no change log for owners. Undo finds them all the same, and stops when they are in use.
        self.assertContains(self.client.get(import_.get_absolute_url()), reverse('users:owner_list'))
        owner = Owner.objects.get(name='Robin Sample')
        Site.objects.filter(pk=self.site.pk).update(owner=owner)
        page = self.client.post(self.page('import_undo', import_), follow=True)
        self.assertContains(page, 'Robin Sample is now used by other objects: site Birch Hall.')
        self.assertEqual((Device.objects.count(), Owner.objects.count()), (3, 2))
        Site.objects.filter(pk=self.site.pk).update(owner=None)
        self.client.post(self.page('import_undo', import_), follow=True)
        self.assertEqual((Device.objects.count(), Owner.objects.count()), (0, 0))

        # A file of owners stays on NetBox's own page, and adding one needs the permission.
        self.assertIsNone(get_type('users.owner'))
        self.log_in_limited(
            (Import, ['add', 'view'], None), (Device, ['add', 'view'], None), (Owner, ['view'], None),
            *((model, ['view'], None) for model in (Site, Manufacturer, DeviceType, DeviceRole)))
        import_, page = self.check(rows[0], headers=head)
        self.assertFalse(page.context['groups'][0]['can_add'])
        self.assertContains(page, 'You do not have permission to add it.')
        self.assertEqual(self.client.post(self.page('import_fix', import_), {
            'action': 'add', 'key': page.context['groups'][0]['key'], 'data-name': 'Robin Sample'}).status_code, 404)

    def add_all(self, import_, **values):
        """Add what is missing, one problem after another. `values`: what is entered for a field of the row."""
        for _count in range(20):
            groups = self.client.get(self.page('import_check', import_)).context['groups']
            group = next((group for group in groups if group['kind'] in ('missing', 'remark')), None)
            if group is None:
                return
            if group['kind'] == 'remark':
                self.fix(import_, 'remark:keep', group['key'])
                continue
            form = self.client.get(self.page('import_panel', import_), {'key': group['key'], 'action': 'add'}).context
            page = self.fix(import_, 'add', group['key'], **{
                **{item['name']: item['value'] for item in (*form['inputs'], *form['more'])},
                **values.get(group['field'], {})})
            self.assertFalse(page.context.get('errors'), group['field'])
        self.fail('Some objects are still missing.')

    def test_every_object_of_a_device(self):
        """Whatever a device can refer to is added with the import, also with a long name."""
        maker = self.device_type.manufacturer
        DeviceType.objects.create(manufacturer=maker, model='Chassis', slug='chassis', subdevice_role='parent')
        DeviceType.objects.create(manufacturer=maker, model='Blade', slug='blade', subdevice_role='child', u_height=0)
        head = ['Name', 'Site', 'Manufacturer', 'Model', 'Role', 'Status', 'Tenant', 'Platform', 'Location', 'Rack',
                'Virtual chassis', 'VC position', 'Cluster', 'Config template', 'Owner', 'Tags', 'Parent', 'Device bay']
        base = ['Birch Hall', 'Acme', 'Blade', 'Access', 'active']
        import_, _page = self.check(
            ['sw-1', 'Oak Court North', 'New Maker Limited', 'Model With Words', 'Role With Words', 'active',
             'Tenant With Words', 'Platform With Words', 'Room Behind Stairs', 'Rack Near Window', 'Stack With Words',
             '1', 'Cluster With Words', 'Template With Words', 'Team With Words', 'Tag With Words,Second Tag'],
            ['blade-1', *base, *[None] * 10, 'Chassis With Words', 'Bay With Words'], headers=head)
        self.add_all(
            import_, cluster={'data-type': '+new', 'data-type-new': 'Type With Words'},
            config_template={'data-template_code': 'hostname {{ device.name }}'},
            parent={'data-role': 'Access', 'data-manufacturer': 'Acme', 'data-device_type': 'Chassis'})
        self.assertFalse(Tag.objects.exists())
        self.import_rows(import_)
        self.assertEqual(import_.status, 'imported')
        device = Device.objects.get(name='sw-1')
        self.assertEqual([str(getattr(device, name)) for name in (
            'site', 'device_type', 'role', 'tenant', 'platform', 'location', 'rack', 'virtual_chassis', 'cluster',
            'config_template', 'owner')], [
                'Oak Court North', 'Model With Words', 'Role With Words', 'Tenant With Words', 'Platform With Words',
                'Room Behind Stairs', 'Rack Near Window', 'Stack With Words', 'Cluster With Words',
                'Template With Words', 'Team With Words'])
        self.assertEqual(device.cluster.type.name, 'Type With Words')
        self.assertEqual(sorted(device.tags.values_list('name', flat=True)), ['Second Tag', 'Tag With Words'])
        bay = Device.objects.get(name='blade-1').parent_bay
        self.assertEqual((bay.name, bay.device.name), ('Bay With Words', 'Chassis With Words'))
        self.client.post(self.page('import_undo', import_), follow=True)
        self.assertFalse(Device.objects.exists() or ConfigTemplate.objects.exists() or ClusterType.objects.exists())

    def test_details_of_new_owners(self):
        """A new owner gets its group, description and users. The group can be new too, with the permission for it."""
        head = ['Name', 'Site', 'Manufacturer', 'Model', 'Role', 'Status', 'Owner']
        rows = [[f'sw-{number}', 'Birch Hall', 'Acme', 'Switch 24', 'Access', 'active', f'Owner {number}']
                for number in range(1, 22)]
        import_, page = self.check(rows[0], headers=head)
        key = page.context['groups'][0]['key']
        details = {'data-name': 'Owner 1', 'data-group': '+new', 'data-group-new': 'Teams', 'data-users': ['admin'],
                   'data-description': 'Looks after the switches'}
        page = self.fix(import_, 'add', key, **{**details, 'data-description': 'x' * 300})
        self.assertContains(page, 'Description: ')
        self.assertContains(page, 'value="Teams"')  # nothing that was entered is lost
        self.fix(import_, 'add', key, **details)
        self.assertFalse(OwnerGroup.objects.exists())
        self.import_rows(import_)
        owner = Owner.objects.get()
        self.assertEqual((owner.group.name, owner.description, owner.users.get()), (
            'Teams', 'Looks after the switches', self.admin))
        self.client.post(self.page('import_undo', import_), follow=True)
        self.assertFalse(Owner.objects.exists() or OwnerGroup.objects.exists())

        # Many owners at once get the same group.
        import_, page = self.check(*rows, headers=head)
        self.assertEqual([item['count'] for item in page.context['missing']], [21])
        self.assertContains(self.client.get(self.page('import_panel', import_), {'missing': 'owner'}), 'data-group')
        self.fix(import_, 'addall:owner', **{'data-group': '+new', 'data-group-new': 'Teams'})
        self.import_rows(import_)
        self.assertEqual(OwnerGroup.objects.get(name='Teams').members.count(), 21)

        self.log_in_limited(
            (Import, ['add', 'view'], None), (Device, ['add', 'view'], None), (Owner, ['add', 'view'], None),
            *((model, ['view'], None) for model in (Site, Manufacturer, DeviceType, DeviceRole, OwnerGroup)))
        import_, page = self.check(['sw-99', *rows[0][1:6], 'Owner 99'], headers=head)
        key = page.context['groups'][0]['key']
        form = self.client.get(self.page('import_panel', import_), {'key': key, 'action': 'add'}).context
        group = next(item for item in form['inputs'] if item['name'] == 'data-group')
        self.assertEqual([value for value, _label in group['options']], ['', 'Teams'])
        page = self.fix(import_, 'add', key, **{**details, 'data-name': 'Owner 99', 'data-group-new': 'Others'})
        self.assertContains(page, 'You do not have permission to add this owner group.')

    def test_enter_a_new_name_for_rows(self):
        """A name that is entered for rows is reported as missing, so that it can be added with its details."""
        row = ['Birch Hall', 'Acme', 'Switch 24', 'Access', 'active', None, None]
        import_, page = self.check(
            ['sw-1', *row], ['sw-2', *row], constant=['owner'],
            **{'constant-owner': '+new', 'constant-owner-new': 'Network Team One'})
        self.assertEqual([group['title'] for group in page.context['groups']], [
            'Owner "Network Team One" does not exist'])
        self.client.post(self.page('import_row', import_, number=2), {
            'action': 'save', 'field-location': '+new', 'field-location-new': 'Room By Stairs'})
        self.client.post(self.page('import_rows', import_), {
            'action': 'save', 'row': '2,3', 'field-tenant': '+new', 'field-tenant-new': 'Tenant X'})
        page = self.client.get(self.page('import_check', import_))
        self.assertEqual({group['title'] for group in page.context['groups']}, {
            'Owner "Network Team One" does not exist', 'Tenant "Tenant X" does not exist',
            'Location "Room By Stairs" does not exist in Birch Hall'})
        self.add_all(import_)
        self.import_rows(import_)
        self.assertEqual(
            list(Device.objects.order_by('name').values_list('owner__name', 'tenant__name', 'location__name')),
            [('Network Team One', 'Tenant X', 'Room By Stairs'), ('Network Team One', 'Tenant X', None)])

    def test_new_manufacturer_needs_permission(self):
        self.log_in_limited(
            (Import, ['add', 'view'], None), (Device, ['add', 'view'], None), (DeviceType, ['add', 'view'], None),
            (Site, ['view'], None), (Manufacturer, ['view'], None), (DeviceRole, ['view'], None))
        import_, page = self.check(['hub-1', 'Birch Hall', 'Newco', 'Hub 9', 'Access', 'active', None, None])
        page = self.fix(import_, 'add', page.context['groups'][0]['key'], **{
            'data-manufacturer': 'Newco', 'data-model': 'Hub 9', 'data-u_height': '0'})
        self.assertContains(page, 'You do not have permission to add this manufacturer.')

    def test_limited_user(self):
        admin_import, _page = self.check(['sw-9', 'Birch Hall', 'Acme', 'Switch 24', 'Access', 'active', None, None])
        self.log_in_limited(
            (Import, ['add', 'view'], {'user': '$user'}), (Device, ['add', 'view'], {'site__name': 'Birch Hall'}),
            (Site, ['view'], None), (Manufacturer, ['view'], None), (DeviceType, ['view'], None),
            (DeviceRole, ['view'], None),
        )

        import_, page = self.check(
            ['sw-1', 'Birch Hall', 'Acme', 'Switch 24', 'Access', 'active', None, None],
            ['sw-2', 'Pine Yard', 'Acme', 'Switch 24', 'Access', 'active', None, None],
            ['sw-3', 'Birch Hall', 'Acme', 'Switch 24', 'Access', 'active', '192.0.2.10', None],
            ['sw-4', 'Nowhere', 'Acme', 'Switch 24', 'Access', 'active', None, None],
        )
        self.assertEqual([row.state for row in import_.rows.all()], ['new', 'problem', 'problem', 'problem'])
        self.assertFalse(any(group['can_add'] for group in page.context['groups']))
        self.import_rows(import_)
        self.assertEqual([device.name for device in Device.objects.all()], ['sw-1'])
        # Imports of others are out of reach.
        self.assertEqual(self.client.get(self.page('import_check', admin_import)).status_code, 404)


class CheckAgainTest(ImportTestCase):
    """The page asks for a new check by itself. The server decides if one is needed."""

    ROWS = (['sw-1', 'Birch Hall', 'Acme', 'Switch 24', 'Access', 'active', None, None],
            ['sw-2', 'Oak Tower', 'Acme', 'Switch 24', 'Access', 'active', None, None])

    def ask(self, import_):
        with self.captureOnCommitCallbacks():  # nothing is sent to a worker
            answer = self.client.post(self.page('import_check_again', import_)).json()
        import_.refresh_from_db()
        return answer

    def test_changes_in_netbox(self):
        import_, _page = self.check(*self.ROWS)
        self.assertEqual([row.state for row in import_.rows.all()], ['new', 'problem'])
        self.assertFalse(self.ask(import_)['is_done'])  # nothing has changed
        # Added in another tab. Both rows are affected: one has its site now, and the other exists.
        self.client.post(reverse('dcim:site_add'), {'name': 'Oak Tower', 'slug': 'oak-tower', 'status': 'active'})
        self.client.post(reverse('dcim:device_add'), {
            'name': 'SW-1', 'site': self.site.pk, 'device_type': self.device_type.pk, 'role': self.role.pk,
            'status': 'planned'})
        self.assertTrue(self.ask(import_)['is_done'])
        self.assertEqual([row.state for row in import_.rows.all()], ['change', 'new'])
        self.assertFalse(self.ask(import_)['is_done'])

    def test_owner_added_in_netbox(self):
        """NetBox keeps no change log for owners."""
        head = ['Name', 'Site', 'Manufacturer', 'Model', 'Role', 'Status', 'Owner']
        import_, _page = self.check([*self.ROWS[0][:6], 'Kim van Example'], headers=head)
        self.assertFalse(self.ask(import_)['is_done'])
        Owner.objects.create(name='Kim van Example')
        self.assertTrue(self.ask(import_)['is_done'])
        self.assertEqual(import_.rows.get().state, 'new')
        self.assertFalse(self.ask(import_)['is_done'])

    @mock.patch('netbox_import.jobs.get_number', lambda name: 0)
    @mock.patch('netbox_import.views.fixes.get_number', lambda name: 0)
    def test_correction_during_a_check(self):
        with self.captureOnCommitCallbacks():
            import_, _page = self.check(*self.ROWS)
        ImportJob(import_.job).run(import_.pk, 'check', job_request(self.request()))
        Import.objects.update(status='draft', job=None)
        import_.refresh_from_db()
        self.fix(import_, 'skip', import_.check_result['groups'][0]['key'])
        self.assertTrue(self.ask(import_)['is_checking'])
        first = import_.job
        self.assertTrue(self.ask(import_)['is_checking'])
        self.assertEqual(import_.job, first)  # not started twice
        # Another change makes this check useless, before or while it runs.
        self.fix(import_, 'undo', id=import_.fixes[0]['id'])
        Runner(import_, self.request(), job=first).run()
        import_.refresh_from_db()
        self.assertFalse(import_.is_checked)
        self.ask(import_)
        ImportJob(import_.job).run(import_.pk, 'check_again', job_request(self.request()))
        import_.refresh_from_db()
        self.assertTrue(import_.is_checked)
        self.assertEqual([row.state for row in import_.rows.all()], ['new', 'problem'])

    def request(self):
        request = RequestFactory().post('/')
        request.user, request.id = self.admin, uuid.uuid4()
        return request
