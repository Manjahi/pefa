from django.urls import reverse
from django.contrib.auth.models import User, Group
from rest_framework.test import APITestCase
from rest_framework import status
from core.models import Member, Tithe, Notice, Notification, Message, SystemSetting
import tempfile
from PIL import Image

class TestAdminPermissions(APITestCase):
    @classmethod
    def setUpTestData(cls):
        # Groups
        cls.admin_group, _ = Group.objects.get_or_create(name='Admin')
        cls.member_group, _ = Group.objects.get_or_create(name='Member')

        # Users
        cls.superadmin = User.objects.create_superuser(
            username='superadmin',
            password='superpass',
            email='super@example.com'
        )
        cls.admin = User.objects.create_user(
            username='admin',
            password='adminpass',
            email='admin@example.com',
            is_staff=True
        )
        cls.admin.groups.add(cls.admin_group)

        cls.user = User.objects.create_user(
            username='regular',
            password='userpass',
            email='user@example.com'
        )
        cls.user.groups.add(cls.member_group)

        # Members
        cls.admin_member = Member.objects.create(
            user=cls.admin, first_name="Admin", last_name="User",
            email="admin@example.com", phone="0712345678",
            salutation='Mr', marital_status='Single', city='Nairobi', address='X', postal_code='00100'
        )
        cls.regular_member = Member.objects.create(
            user=cls.user, first_name="Regular", last_name="User",
            email="user@example.com", phone="0711111111",
            salutation='Mr', marital_status='Single', city='Nairobi', address='Y', postal_code='00100'
        )

        # Seed data
        cls.tithe1 = Tithe.objects.create(
            member=cls.admin_member, amount=100, method="M-Pesa", status="Confirmed"
        )
        cls.tithe2 = Tithe.objects.create(
            member=cls.regular_member, amount=200, method="Cash", status="Pending"
        )
        cls.notice = Notice.objects.create(
            title="Test Notice", body="Notice content", posted_by=cls.admin
        )
        cls.notification = Notification.objects.create(
            member=cls.regular_member, message="Test notification", type="email"
        )
        cls.message = Message.objects.create(
            sender=cls.user, recipient=cls.admin, subject="Test Message", body="Message content"
        )
        cls.system_setting = SystemSetting.objects.create(
            key="test_setting", value={"config": True}
        )

        # Temp image
        image = Image.new('RGB', (100, 100))
        cls.temp_file = tempfile.NamedTemporaryFile(suffix='.jpg')
        image.save(cls.temp_file)
        cls.temp_file.seek(0)

    def tearDown(self):
        self.temp_file.close()

    # -------------------------
    # Authentication
    # -------------------------
    def test_admin_login(self):
        url = reverse('admin-login')
        data = {'username': 'admin', 'password': 'adminpass'}
        response = self.client.post(url, data, format='json')
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertIn('access', response.data)

    def test_regular_user_admin_login_denied(self):
        url = reverse('admin-login')
        data = {'username': 'regular', 'password': 'userpass'}
        response = self.client.post(url, data, format='json')
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    # -------------------------
    # Member listing (admin only)
    # -------------------------
    def test_member_list_admin_access(self):
        self.client.force_authenticate(self.admin)
        url = reverse('admin-members-list')
        response = self.client.get(url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertIn('results', response.data)

    def test_member_list_regular_user_denied(self):
        self.client.force_authenticate(self.user)
        url = reverse('admin-members-list')
        response = self.client.get(url)
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    # -------------------------
    # Tithe export (admin)
    # -------------------------
    def test_tithe_export_admin_access(self):
        self.client.force_authenticate(self.admin)
        url = reverse('admin-tithe-export')
        response = self.client.get(url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response['Content-Type'],
                         'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')

    # -------------------------
    # Member create tithe
    # -------------------------
    def test_tithe_create_as_member(self):
        self.client.force_authenticate(self.user)
        url = reverse('member-tithes')
        data = {'amount': 50, 'method': 'M-Pesa', 'reference': 'TEST123'}
        response = self.client.post(url, data, format='json')
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)

    # -------------------------
    # Notice create/list
    # -------------------------
    def test_notice_create_admin_only(self):
        self.client.force_authenticate(self.admin)
        url = reverse('admin-notices')
        data = {'title': 'New Notice', 'body': 'Notice content', 'is_important': True}
        response = self.client.post(url, data, format='multipart')
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)

    def test_notice_list_member_access(self):
        self.client.force_authenticate(self.user)
        url = reverse('member-notices')
        response = self.client.get(url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertGreaterEqual(len(response.data), 1)

    # -------------------------
    # Notification broadcast (admin)
    # -------------------------
    def test_notification_broadcast_admin_only(self):
        self.client.force_authenticate(self.admin)
        url = reverse('admin-notification-broadcast')
        data = {'message': 'Test broadcast', 'type': ['email'], 'recipients': ['all']}
        response = self.client.post(url, data, format='json')
        self.assertEqual(response.status_code, status.HTTP_200_OK)

    # -------------------------
    # Messages
    # -------------------------
    def test_message_send_as_member(self):
        self.client.force_authenticate(self.user)
        url = reverse('member-messages')
        data = {'subject': 'Help needed', 'body': 'I need assistance'}
        response = self.client.post(url, data, format='json')
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)

    def test_message_reply_admin_only(self):
        self.client.force_authenticate(self.admin)
        url = reverse('message-reply', kwargs={'pk': self.message.pk})
        data = {'body': 'Admin response'}
        response = self.client.post(url, data, format='json')
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)

    # -------------------------
    # Settings
    # -------------------------
    def test_system_settings_admin_access(self):
        self.client.force_authenticate(self.admin)
        url = reverse('admin-settings')
        response = self.client.get(url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_member_settings_update(self):
        self.client.force_authenticate(self.user)
        url = reverse('member-settings')
        data = {'theme': 'dark', 'language': 'sw'}
        response = self.client.patch(url, data, format='json')
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['theme'], 'dark')

    # -------------------------
    # Dashboards
    # -------------------------
    def test_admin_dashboard_access(self):
        self.client.force_authenticate(self.admin)
        url = reverse('admin-dashboard')
        response = self.client.get(url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertIn('tithes', response.data)

    def test_member_dashboard_access(self):
        self.client.force_authenticate(self.user)
        url = reverse('member-dashboard')
        response = self.client.get(url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertIn('member_number', response.data)
 