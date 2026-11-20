import csv
from io import StringIO
from django.contrib.auth.models import User
from django.test import Client, TestCase
from django.urls import reverse

from accounts.models import Profile
from mailer.backend import DatabaseConfiguredEmailBackend
from mailer.models import EmailConfiguration, EmailLog, EmailTemplate, NewsletterSubscriber
from mailer.services import _deliver_email_worker, render_branded_email, send_templated_email


class MailerSystemTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.admin_user = User.objects.create_superuser(
            username='maileradmin',
            email='admin@beaconsofhope.org',
            password='AdminPassword123!',
        )
        Profile.objects.update_or_create(
            user=self.admin_user,
            defaults={
                'role': Profile.ROLE_SUPER_ADMIN,
                'status': Profile.STATUS_APPROVED,
            },
        )
        self.client.force_login(self.admin_user)

    def test_email_configuration_encryption_and_decryption(self):
        """Verify AES-Fernet encryption for SMTP gateway passwords."""
        config = EmailConfiguration.get_solo()
        plain_secret = 'SuperSecretGoogleAppPass123'
        config.set_password(plain_secret)
        config.save()

        # Raw DB field is encrypted
        self.assertNotEqual(config.password_encrypted, plain_secret)
        self.assertTrue(len(config.password_encrypted) > 20)

        # Decrypted property retrieves original password exactly
        self.assertEqual(config.decrypted_password, plain_secret)

    def test_smtp_diagnostic_validation(self):
        """Verify diagnostics warn if host or port are omitted."""
        config = EmailConfiguration.get_solo()
        config.host = ''
        config.port = None
        config.save()

        success, msg = config.test_smtp_connection('test@example.com')
        self.assertFalse(success)
        self.assertIn("must be configured", msg)

    def test_seed_default_templates_and_interpolation(self):
        """Verify all default templates are created and placeholders are accurately rendered."""
        EmailTemplate.seed_default_templates()
        self.assertEqual(EmailTemplate.objects.count(), 11)

        tmpl = EmailTemplate.objects.get(template_key='password_reset')
        subject, html, text = tmpl.render_content({
            'name': 'Grace Nyaboke',
            'reset_link': 'https://beaconsofhope.org/accounts/reset/token123/',
            'site_name': 'Beacons of Hope',
        })
        self.assertIn('Grace Nyaboke', html)
        self.assertIn('https://beaconsofhope.org/accounts/reset/token123/', html)
        self.assertIn('Beacons of Hope', subject)

    def test_branded_email_wrapper(self):
        """Verify branded container embeds content, footer info, and unsubscribe URL."""
        branded = render_branded_email(
            subject="Community Announcement",
            content_html="<p>Empowerment workshop this Saturday.</p>",
            is_announcement=True,
            unsubscribe_url="https://beaconsofhope.org/newsletter/unsubscribe/",
        )
        self.assertIn("Beacons of Hope", branded)
        self.assertIn("Empowerment workshop this Saturday.", branded)
        self.assertIn("Unsubscribe from broadcast announcements", branded)

    def test_database_email_backend_initialization(self):
        """Verify the custom backend picks up settings from EmailConfiguration."""
        config = EmailConfiguration.get_solo()
        config.host = 'smtp.testmail.org'
        config.port = 587
        config.username = 'testuser@beaconsofhope.org'
        config.set_password('pass123')
        config.use_tls = True
        config.save()

        backend = DatabaseConfiguredEmailBackend()
        self.assertEqual(backend.host, 'smtp.testmail.org')
        self.assertEqual(backend.port, 587)
        self.assertEqual(backend.username, 'testuser@beaconsofhope.org')
        self.assertEqual(backend.password, 'pass123')
        self.assertTrue(backend.use_tls)

    def test_deliver_email_worker_creates_log(self):
        """Verify worker creates pending/failed/sent log entries properly."""
        # Deliver with dummy backend
        success = _deliver_email_worker(
            recipient='learner@beaconsofhope.org',
            subject='Welcome to Cohort',
            html_body='<p>Your session begins Monday.</p>',
            text_body='Your session begins Monday.',
            sender_user=self.admin_user,
            max_retries=1,
        )
        # Log should exist in database
        log = EmailLog.objects.filter(recipient='learner@beaconsofhope.org').first()
        self.assertIsNotNone(log)
        self.assertEqual(log.subject, 'Welcome to Cohort')
        self.assertEqual(log.sent_by, self.admin_user)

    def test_dashboard_mailer_get_and_post_config(self):
        """Verify mailer command center loads and saves configuration."""
        res = self.client.get(reverse('dashboard:mailer'))
        self.assertEqual(res.status_code, 200)

        # POST update config
        post_data = {
            'action': 'save_smtp_config',
            'host': 'smtp.sendgrid.net',
            'port': '587',
            'username': 'apikey',
            'password': 'SG.TestApiKey123456',
            'security_mode': 'tls',
            'from_name': 'Beacons Notification Service',
            'from_email': 'no-reply@beaconsofhope.org',
            'reply_to': 'support@beaconsofhope.org',
            'timeout': '15',
            'is_active': 'on',
        }
        res = self.client.post(reverse('dashboard:mailer'), post_data, follow=True)
        self.assertEqual(res.status_code, 200)

        config = EmailConfiguration.get_solo()
        self.assertEqual(config.host, 'smtp.sendgrid.net')
        self.assertEqual(config.port, 587)
        self.assertEqual(config.decrypted_password, 'SG.TestApiKey123456')
        self.assertEqual(config.from_name, 'Beacons Notification Service')
        self.assertTrue(config.is_active)

    def test_dashboard_template_edit_and_preview(self):
        """Verify template editing and live HTML preview endpoints."""
        tmpl = EmailTemplate.objects.create(
            name='Test Notification',
            template_key='test_notification',
            subject='Hello {{ name }}',
            body_html='<p>Welcome {{ name }} to {{ site_name }}</p>',
            body_text='Welcome {{ name }}',
        )

        # Edit template
        edit_res = self.client.post(
            reverse('dashboard:edit_email_template', kwargs={'template_id': tmpl.id}),
            {
                'subject': 'Updated Subject {{ name }}',
                'body_html': '<p>Updated body</p>',
                'body_text': 'Updated body',
            },
            follow=True,
        )
        self.assertEqual(edit_res.status_code, 200)
        tmpl.refresh_from_db()
        self.assertEqual(tmpl.subject, 'Updated Subject {{ name }}')

        # Preview template
        prev_res = self.client.get(reverse('dashboard:preview_email_template', kwargs={'template_id': tmpl.id}))
        self.assertEqual(prev_res.status_code, 200)
        self.assertIn(b'Updated Subject', prev_res.content)

    def test_subscribers_management_and_export(self):
        """Verify subscriber directory, pause toggle, and CSV export."""
        sub = NewsletterSubscriber.objects.create(
            email='subscriber@gmail.com',
            name='Peter Ondieki',
            is_active=True,
        )

        # Toggle active
        toggle_res = self.client.get(reverse('dashboard:toggle_subscriber', kwargs={'sub_id': sub.id}), follow=True)
        self.assertEqual(toggle_res.status_code, 200)
        sub.refresh_from_db()
        self.assertFalse(sub.is_active)

        # Export CSV
        csv_res = self.client.get(reverse('dashboard:export_subscribers_csv'))
        self.assertEqual(csv_res.status_code, 200)
        self.assertEqual(csv_res['Content-Type'], 'text/csv')
        self.assertIn(b'subscriber@gmail.com', csv_res.content)
