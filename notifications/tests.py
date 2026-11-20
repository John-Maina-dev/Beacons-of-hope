import json
from django.contrib.auth.models import User
from django.test import Client, TestCase
from django.urls import reverse

from accounts.models import Profile
from mailer.models import NewsletterSubscriber
from notifications.models import ContactMessage, Notification, UserNotificationPreference


class NotificationSystemTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.admin = User.objects.create_superuser(
            username='notifadmin',
            email='admin@beaconsofhope.org',
            password='AdminPassword123!',
        )
        Profile.objects.update_or_create(
            user=self.admin,
            defaults={
                'role': Profile.ROLE_SUPER_ADMIN,
                'status': Profile.STATUS_APPROVED,
            },
        )

        self.regular_user = User.objects.create_user(
            username='memberjane',
            email='jane@beaconsofhope.org',
            password='JanePassword123!',
        )
        Profile.objects.update_or_create(
            user=self.regular_user,
            defaults={
                'role': Profile.ROLE_USER,
                'status': Profile.STATUS_APPROVED,
            },
        )

    def test_notification_creation_and_role_filtering(self):
        """Verify targeted notifications and role-filtered broadcasts."""
        # 1. Private notification for jane
        n1 = Notification.create_for_user(
            user=self.regular_user,
            title='Application Approved',
            message='Welcome to the cohort.',
            link_url='/accounts/portal/',
            notification_type=Notification.TYPE_SUCCESS,
        )

        # 2. Broadcast for all
        n2 = Notification.broadcast(
            title='General Meeting',
            message='All members assembly on Friday.',
            target_role='',
        )

        # 3. Broadcast for admins only
        n3 = Notification.broadcast(
            title='Staff Maintenance',
            message='Server backup scheduled.',
            target_role='admin',
        )

        self.client.force_login(self.regular_user)
        res = self.client.get(reverse('notifications:list'))
        self.assertEqual(res.status_code, 200)
        self.assertIn(b'Application Approved', res.content)
        self.assertIn(b'General Meeting', res.content)
        # Jane should not see admin-only broadcast
        self.assertNotIn(b'Staff Maintenance', res.content)

    def test_unread_count_and_ajax_endpoints(self):
        """Verify polling count and mark-read AJAX endpoints."""
        Notification.objects.filter(recipient=self.regular_user).delete()
        Notification.create_for_user(
            user=self.regular_user,
            title='Unread 1',
            message='Message 1',
        )
        Notification.create_for_user(
            user=self.regular_user,
            title='Unread 2',
            message='Message 2',
        )

        self.client.force_login(self.regular_user)

        # Check count ajax
        count_res = self.client.get(reverse('notifications:unread_count_ajax'))
        self.assertEqual(count_res.status_code, 200)
        data = count_res.json()
        self.assertEqual(data.get('unread_count'), 2)

        # Check latest ajax
        latest_res = self.client.get(reverse('notifications:latest_ajax'))
        self.assertEqual(latest_res.status_code, 200)
        latest_data = latest_res.json()
        self.assertEqual(len(latest_data.get('items', [])), 2)

        # Mark all read ajax
        mark_res = self.client.post(reverse('notifications:mark_all_read_ajax'))
        self.assertEqual(mark_res.status_code, 200)

        # Check count again
        count_res2 = self.client.get(reverse('notifications:unread_count_ajax'))
        self.assertEqual(count_res2.json().get('unread_count'), 0)

    def test_contact_form_honeypot_spam_protection(self):
        """Verify automated bots filling honeypots are dropped without database writes."""
        initial_count = ContactMessage.objects.count()

        # Bot POST with honeypot field filled
        bot_res = self.client.post(reverse('contact'), {
            'name': 'Spam Bot',
            'email': 'bot@spammer.com',
            'subject': 'Cheap SEO Services',
            'message': 'Buy cheap backlinks now!',
            'website_url_hp': 'http://spammer.com/phish',
        }, follow=True)

        self.assertEqual(bot_res.status_code, 200)
        # Ensure zero messages were created in the database
        self.assertEqual(ContactMessage.objects.count(), initial_count)

    def test_dashboard_contact_inbox_and_email_reply(self):
        """Verify admin can view inbound contact messages and reply via email."""
        self.client.force_login(self.admin)

        msg = ContactMessage.objects.create(
            name='Naomi Kemunto',
            email='naomi@example.com',
            subject='Agricultural Cohort Enrollment',
            message='How do I apply for the farming training?',
        )

        # Inspect in dashboard
        view_res = self.client.get(reverse('dashboard:notifications') + f'?msg={msg.id}')
        self.assertEqual(view_res.status_code, 200)
        msg.refresh_from_db()
        self.assertTrue(msg.is_read)

        # Post reply
        reply_res = self.client.post(reverse('dashboard:notifications'), {
            'action': 'reply_inquiry',
            'contact_id': msg.id,
            'reply_subject': 'Re: Agricultural Cohort Enrollment',
            'reply_text': 'Applications open next Monday at our Kisii center.',
        }, follow=True)

        self.assertEqual(reply_res.status_code, 200)
        msg.refresh_from_db()
        self.assertIsNotNone(msg.replied_at)
        self.assertIn('Applications open next Monday', msg.replied_message)

    def test_newsletter_subscribe_endpoint(self):
        """Verify newsletter subscription saves subscribers and handles honeypots."""
        # Clean subscription
        res = self.client.post(reverse('newsletter_subscribe'), {
            'email': 'community_member@gmail.com',
            'name': 'Samuel Omari',
        }, follow=True)
        self.assertEqual(res.status_code, 200)
        sub = NewsletterSubscriber.objects.filter(email='community_member@gmail.com').first()
        self.assertIsNotNone(sub)
        self.assertTrue(sub.is_active)

        # Bot attempt with honeypot
        bot_res = self.client.post(reverse('newsletter_subscribe'), {
            'email': 'bot_signup@spam.org',
            'company_hp': 'BotCompanyCorp',
        }, follow=True)
        self.assertEqual(bot_res.status_code, 200)
        self.assertFalse(NewsletterSubscriber.objects.filter(email='bot_signup@spam.org').exists())

    def test_user_notification_preferences_saving(self):
        """Verify user can customize their alert channels."""
        self.client.force_login(self.regular_user)
        res = self.client.post(reverse('notifications:list'), {
            'action': 'save_preferences',
            'email_on_approval': 'on',
            'email_on_announcements': 'on',
            # email_on_role_change omitted -> False
            # email_on_new_albums omitted -> False
            'in_app_notifications': 'on',
        }, follow=True)
        self.assertEqual(res.status_code, 200)

        pref = UserNotificationPreference.objects.get(user=self.regular_user)
        self.assertTrue(pref.email_on_approval)
        self.assertTrue(pref.email_on_announcements)
        self.assertFalse(pref.email_on_role_change)
        self.assertFalse(pref.email_on_new_albums)
