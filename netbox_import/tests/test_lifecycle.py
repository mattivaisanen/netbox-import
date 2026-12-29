"""Hardware lifecycle dates. These tests run only where the plugin netbox-lifecycle is installed."""
from datetime import date, datetime
from unittest import skipUnless

from django.apps import apps
from django.contrib.contenttypes.models import ContentType

from dcim.models import Device, DeviceType, Manufacturer, ModuleType
from users.models import ObjectPermission, User

from ..columns import guess_type
from ..import_types import LIFECYCLE, get_type
from .test_import import ImportTestCase

HEADERS = ['Name', 'Site', 'Manufacturer', 'Model', 'Role', 'Status', 'End of Sale', 'Last Date of Support']


@skipUnless(apps.is_installed('netbox_lifecycle'), 'netbox-lifecycle is not installed')
class LifecycleTest(ImportTestCase):
    def setUp(self):
        super().setUp()
        self.lifecycles = apps.get_model(LIFECYCLE).objects

    def dates(self, hardware):
        """(end of sale, end of support) of a device type or module type."""
        return self.lifecycles.filter(
            assigned_object_type=ContentType.objects.get_for_model(hardware), assigned_object_id=hardware.pk,
        ).values_list('end_of_sale', 'end_of_support').first()

    def row(self, name, sale=None, support=None, model='Switch 24'):
        return [name, 'Birch Hall', 'Acme' if model else None, model, 'Access', 'active', sale, support]

    def states(self, import_):
        import_.refresh_from_db()
        return [row.state for row in import_.rows.all()]

    def test_list_of_models(self):
        other = Manufacturer.objects.create(name='Globex', slug='globex')
        same_name = DeviceType.objects.create(manufacturer=other, model='Switch 24', slug='globex-switch-24')
        card = ModuleType.objects.create(manufacturer=other, model='Card 1')
        self.lifecycles.create(assigned_object=self.device_type, end_of_sale='2020-01-31', notice='Old')
        headers = ['Manufacturer', 'Model', 'Module Type', 'EOL', 'End of Sale']
        import_, page = self.check(
            ['Acme', 'Switch 24', None, '31.1.2031', datetime(2026, 1, 31)],
            ['Globex', 'Switch 24', None, '2032-01-31', None],
            ['Globex', None, 'Card 1', '2033-01-31', None],
            ['Acme', 'Swich 24', None, 'unknown', None],
            ['Acme', None, None, '2034-01-31', None],
            headers=headers, label=LIFECYCLE)
        self.assertEqual(self.states(import_), ['change', 'new', 'new', 'problem', 'problem'])
        self.assertEqual(import_.rows.get(number=2).preview['device_type'], {'text': 'Switch 24'})
        self.assertEqual({(group['kind'], group['field']) for group in import_.check_result['groups']}, {
            ('missing', 'device_type'), ('value', 'end_of_support'), ('other', '')})
        self.import_rows(import_)
        self.assertEqual(self.dates(self.device_type), (date(2026, 1, 31), date(2031, 1, 31)))
        self.assertEqual(self.dates(same_name), (None, date(2032, 1, 31)))
        self.assertEqual(self.dates(card), (None, date(2033, 1, 31)))
        self.client.post(self.page('import_undo', import_))
        self.assertEqual(self.dates(self.device_type), (date(2020, 1, 31), None))
        self.assertEqual(self.lifecycles.get().notice, 'Old')

    def test_devices_share_the_dates_of_their_type(self):
        self.device('old')  # its row does not name the device type
        self.lifecycles.create(assigned_object=self.device_type, end_of_sale='2020-01-31')
        import_, page = self.check(
            self.row('sw-1', '2026-01-31', '2031-01-31'), self.row('sw-2', '31.1.2026', '2030-06-30'),
            self.row('sw-3'), self.row('old', '2026-01-31', '2031-01-31', model=None), headers=HEADERS)
        self.assertEqual(self.states(import_), ['problem', 'problem', 'new', 'problem'])
        group, = page.context['groups']
        self.assertEqual(group['lifecycle_values'], ['2031-01-31', '2030-06-30'])
        self.fix(import_, 'lifecycle:0', group['key'])
        self.assertEqual(self.states(import_), ['new', 'new', 'new', 'change'])
        shown = import_.rows.get(number=3).preview['lifecycle_end_of_sale']
        self.assertEqual(shown, {'text': '2026-01-31', 'old': '2020-01-31'})
        self.assertEqual(self.dates(self.device_type), (date(2020, 1, 31), None))  # a check saves nothing

        self.import_rows(import_)
        self.assertEqual(self.dates(self.device_type), (date(2026, 1, 31), date(2031, 1, 31)))
        self.client.post(self.page('import_undo', import_))
        self.assertEqual(self.dates(self.device_type), (date(2020, 1, 31), None))
        self.assertEqual(Device.objects.count(), 1)

    def test_only_with_permission(self):
        """Without the permission the columns are not offered, and a changed request does not help."""
        user = User.objects.create_user('limited')
        permission = ObjectPermission.objects.create(name='devices', actions=['view', 'add', 'change'])
        permission.object_types.set(ContentType.objects.filter(app_label__in=('dcim', 'netbox_import', 'extras')))
        permission.users.add(user)
        self.client.force_login(user)
        import_, _page = self.check(
            self.row('sw-1', '2026-01-31'), headers=HEADERS, **{'column-6': 'lifecycle_end_of_sale'})
        self.assertNotIn('lifecycle_end_of_sale', import_.options['columns'])
        # The permission can also be taken away after the columns were matched.
        import_.options['columns'][6] = 'lifecycle_end_of_sale'
        import_.save()
        self.client.post(self.page('import_fix', import_), {'action': 'check'})
        self.assertEqual(import_.rows.get().problems[0]['field'], '')
        self.assertEqual(self.states(import_), ['problem'])
        self.assertIn('lifecycle_end_of_sale', get_type('dcim.device', self.admin).fields)

    def test_type_of_a_sheet(self):
        allowed = {'dcim.device', LIFECYCLE}
        self.assertEqual(guess_type(['Vendor', 'Model', 'End of Sale'], allowed), LIFECYCLE)
        self.assertEqual(guess_type(HEADERS, allowed), 'dcim.device')
