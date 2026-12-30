"""What the result page says while changes wait for approval, and after the decision."""
from unittest import skipUnless

from django.apps import apps
from django.urls import reverse

from core.models import ObjectType
from dcim.models import Device, Interface, Site
from users.models import Group, ObjectPermission, User

from .test_import import ImportTestCase

ROW = ['sw-1', 'Birch Hall', 'Acme', 'Switch 24', 'Access', 'active', '192.0.2.10', None]


@skipUnless(apps.is_installed('netbox_change_approval'), 'netbox-change-approval is not installed')
class ApprovalTest(ImportTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.user, cls.approver = User.objects.create_user('alex'), User.objects.create_user('sam')
        cls.approver.groups.add(Group.objects.get_or_create(name='Change Approvers')[0])
        permission = ObjectPermission.objects.create(name='all', actions=['view', 'add', 'change', 'delete'])
        permission.object_types.set(ObjectType.objects.all())
        permission.users.set([cls.user, cls.approver])

    def setUp(self):
        self.client.force_login(self.user)

    def submit(self, *rows, **options):
        import_, _page = self.check(*rows, **options)
        return import_, self.import_rows(import_)

    def requests(self, status='pending'):
        return apps.get_model('netbox_change_approval', 'ChangeRequest').objects.filter(status=status).order_by('-pk')

    def result(self, import_):
        response = self.client.get(self.page('import', import_))
        import_.refresh_from_db()
        return response

    @staticmethod
    def counts(response):
        return {item['name']: (item['added'], item['changed'], item['waiting']) for item in response.context['summary']}

    def test_new_device_is_approved(self):
        import_, page = self.submit(ROW)
        self.assertContains(page, '1 row is waiting for approval.')
        self.assertNotContains(page, '1 row imported.')
        self.assertNotContains(page, 'id="nbi-undo"')
        # The interface and the address have no request of their own.
        self.assertEqual(self.counts(page), {'Devices': (0, 0, 1), 'Interfaces': (0, 0, 1), 'IP addresses': (0, 0, 1)})
        self.assertContains(self.client.get(self.page('import_list')), '0 of 1')

        for request in self.requests():
            request.apply(self.approver)
        page = self.result(import_)
        self.assertContains(page, '1 row imported.')
        self.assertContains(page, 'id="nbi-undo"')
        self.assertEqual(self.counts(page)['Devices'], (1, 0, 0))
        self.assertEqual(import_.status, 'imported')

    def test_rejection_is_final(self):
        import_, _page = self.submit(ROW)
        self.requests().get().reject(self.approver, 'Wrong role')
        page = self.result(import_)
        self.assertEqual(import_.status, 'rejected')
        self.assertContains(page, '1 row was rejected and not imported.')
        self.assertContains(page, 'Wrong role')
        self.assertNotContains(page, 'has problems')
        self.assertEqual(self.counts(page), {})
        self.assertNotContains(page, 'id="nbi-undo"')
        for rows in ('rejected', 'returned', 'withdrawn'):
            self.client.post(self.page('import_reopen', import_), {'rows': rows})
        self.client.post(self.page('import_check_again', import_))
        self.import_rows(import_)
        self.assertEqual(import_.rows.get().state, 'rejected')
        self.assertFalse(self.requests().exists() or Device.objects.exists())

    def test_each_row_has_its_own_decision(self):
        self.device('sw-1')
        import_, page = self.submit(
            ['sw-1', None, None, None, None, 'active', None, 'New note'], ['sw-2', *ROW[1:6], None, None],
            ['sw-3', *ROW[1:6], None, None])
        self.assertEqual(self.counts(page), {'Devices': (0, 0, 3)})
        changed, second, third = self.requests().order_by('pk')
        changed.reject(self.approver, 'Not needed')
        second.apply(self.approver)
        third.retract(self.user)
        page = self.result(import_)
        self.assertEqual(list(import_.rows.values_list('state', flat=True)), ['rejected', 'imported', 'withdrawn'])
        self.assertEqual(import_.status, 'partial')
        self.assertEqual(self.counts(page), {'Devices': (1, 0, 0)})
        self.client.force_login(self.admin)
        self.client.post(self.page('import_undo', import_), follow=True)
        import_.refresh_from_db()
        self.assertEqual((import_.status, import_.error), ('undone', ''))
        self.assertEqual(Device.objects.get().name, 'sw-1')

    def test_sent_back_for_changes(self):
        """The revised row keeps its address and the site that is added with it, and can be undone after approval."""
        import_, page = self.check(['sw-1', 'Elm Court', *ROW[2:]])
        group, = page.context['groups']
        self.fix(import_, 'add', group['key'], **{'data-name': 'Elm Court', 'data-status': 'active'})
        self.import_rows(import_)
        for request in self.requests():
            request.send_back(self.approver, 'Use another name')
        page = self.result(import_)
        self.assertContains(page, '1 row was sent back for changes.')
        self.assertContains(page, 'Use another name')
        self.assertNotContains(page, 'waiting for approval.</strong>')
        self.assertFalse(Interface.objects.exists())
        self.assertEqual((import_.status, self.counts(page)), ('returned', {}))

        # Only the user who submitted the requests can replace them.
        self.client.force_login(self.approver)
        self.client.post(self.page('import_reopen', import_), {'rows': 'returned'})
        self.assertEqual(self.requests('returned').count(), 2)
        self.client.force_login(self.user)
        page = self.client.post(self.page('import_reopen', import_), {'rows': 'returned'}, follow=True)
        self.assertContains(page, 'Sent back by sam')
        self.assertContains(page, 'Use another name')
        self.assertEqual(self.requests('retracted').count(), 2)
        self.client.post(self.page('import_check_again', import_))
        self.import_rows(import_)
        self.assertEqual((import_.status, import_.review), ('waiting', []))
        for request in self.requests():
            request.apply(self.approver)
        page = self.result(import_)
        self.assertContains(page, '1 row imported.')
        self.assertEqual(self.counts(page), {
            'Devices': (1, 0, 0), 'Interfaces': (1, 0, 0), 'IP addresses': (1, 0, 0), 'Sites': (1, 0, 0)})
        self.client.force_login(self.admin)  # undo needs approval too, unless the user may skip it
        self.client.post(self.page('import_undo', import_), follow=True)
        import_.refresh_from_db()
        self.assertEqual((import_.status, import_.error), ('undone', ''))
        self.assertFalse(Device.objects.exists() or Site.objects.filter(name='Elm Court').exists())

    def test_change_sent_back(self):
        """A changed device is not mistaken for a problem when it is imported again."""
        self.device('sw-1')
        import_, _page = self.submit(['sw-1', None, None, None, None, None, None, 'New note'])
        self.requests().get().send_back(self.approver, 'Shorter')
        self.client.post(self.page('import_reopen', import_), {'rows': 'returned'}, follow=True)
        self.client.post(self.page('import_check_again', import_))
        self.assertEqual(import_.rows.get().state, 'change')
        self.import_rows(import_)
        self.assertEqual(import_.rows.get().state, 'waiting')

    def test_revised_in_the_change_request(self):
        import_, _page = self.submit(['sw-1', *ROW[1:6], None, None])
        request = self.requests().get()
        request.send_back(self.approver, 'Use another name')
        self.client.post(f'{reverse("dcim:device_add")}?nbca_revise={request.pk}', {
            'name': 'sw-9', 'site': self.site.pk, 'device_type': self.device_type.pk, 'role': self.role.pk,
            'status': 'active'})
        self.assertEqual(self.counts(self.result(import_)), {'Devices': (0, 0, 1)})
        self.requests().get().apply(self.approver)
        page = self.result(import_)
        self.assertEqual((import_.status, self.counts(page)), ('imported', {'Devices': (1, 0, 0)}))
        self.client.force_login(self.admin)
        self.client.post(self.page('import_undo', import_), follow=True)
        import_.refresh_from_db()
        self.assertIn('revised', import_.error)
        self.assertTrue(Device.objects.filter(name='sw-9').exists())
