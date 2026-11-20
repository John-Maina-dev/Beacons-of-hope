from io import StringIO

from cryptography.fernet import Fernet
from django.contrib.auth.models import User
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from core.management.commands.check_env import evaluate_environment
from core.models import Category, Story


class Phase1DesignSystemTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.category = Category.objects.create(
            name="Resilience",
            slug="resilience",
            description="Stories of resilience."
        )
        self.story = Story.objects.create(
            title="The Garden That Grew Back",
            slug="the-garden-that-grew-back",
            author="Amina Yusuf",
            category=self.category,
            summary="A short inspiring summary.",
            content="Full story content about renewal and community support.",
            is_featured=True,
        )
        self.user = User.objects.create_user(
            username="testadmin",
            email="testadmin@example.com",
            password="SecurePassword123!",
            is_staff=True,
        )

    def test_home_page_renders_with_brand_and_theme(self):
        response = self.client.get(reverse('home'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Beacons")
        self.assertContains(response, "of Hope")
        self.assertContains(response, "The Garden That Grew Back")
        self.assertContains(response, "toggleTheme()")

    def test_about_page_renders(self):
        response = self.client.get(reverse('about'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Our Mission")
        self.assertContains(response, "Our Vision")

    def test_programs_page_renders(self):
        response = self.client.get(reverse('programs'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Youth Digital Skills")
        self.assertContains(response, "Smart Agriculture")

    def test_gallery_page_renders(self):
        response = self.client.get(reverse('gallery'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Media Gallery")
        self.assertContains(response, "GLightbox")

    def test_news_page_and_category_filter(self):
        response = self.client.get(reverse('news'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "The Garden That Grew Back")

        # Filter by category
        filtered_response = self.client.get(reverse('news') + f"?category={self.category.slug}")
        self.assertEqual(filtered_response.status_code, 200)
        self.assertContains(filtered_response, "The Garden That Grew Back")

    def test_contact_page_get_and_post(self):
        response = self.client.get(reverse('contact'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Send Us a Direct Message")

        post_response = self.client.post(reverse('contact'), {
            'name': 'Kevin Ochieng',
            'email': 'kevin@example.com',
            'phone': '+254712345678',
            'subject': 'Program Enrolment',
            'message': 'I would like to apply for the ICT cohort.',
        }, follow=True)
        self.assertEqual(post_response.status_code, 200)
        self.assertContains(post_response, "Thank you, Kevin Ochieng!")

    def test_story_detail_view(self):
        response = self.client.get(reverse('story_detail', kwargs={'slug': self.story.slug}))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.story.title)
        self.assertContains(response, self.story.author)

    def test_auth_pages_render(self):
        # Login
        login_res = self.client.get(reverse('accounts:login'))
        self.assertEqual(login_res.status_code, 200)
        self.assertContains(login_res, "Sign In to Portal")

        # Register
        register_res = self.client.get(reverse('accounts:register'))
        self.assertEqual(register_res.status_code, 200)
        self.assertContains(register_res, "Join Beacons of Hope")

        # Password Reset
        reset_res = self.client.get(reverse('accounts:password_reset'))
        self.assertEqual(reset_res.status_code, 200)
        self.assertContains(reset_res, "Reset Your Password")

    def test_dashboard_requires_login_and_renders_for_staff(self):
        # Unauthenticated redirects to login
        res = self.client.get(reverse('dashboard:overview'))
        self.assertEqual(res.status_code, 302)

        # Authenticated staff
        self.client.login(username="testadmin", password="SecurePassword123!")
        auth_res = self.client.get(reverse('dashboard:overview'))
        self.assertEqual(auth_res.status_code, 200)
        self.assertContains(auth_res, "Admin Command Center")
        self.assertContains(auth_res, "Overview &amp; Operational KPIs")


class EnvironmentAndDevOpsTests(TestCase):
    def test_generate_keys_command_outputs_valid_keys(self):
        out = StringIO()
        call_command('generate_keys', '--include-callback-token', stdout=out)
        output = out.getvalue()
        self.assertIn('SECRET_KEY=', output)
        self.assertIn('FIELD_ENCRYPTION_KEY=', output)
        self.assertIn('MPESA_CALLBACK_TOKEN=', output)
        for line in output.splitlines():
            if line.startswith('SECRET_KEY='):
                self.assertGreaterEqual(len(line.split('=', 1)[1]), 50)
            if line.startswith('FIELD_ENCRYPTION_KEY='):
                Fernet(line.split('=', 1)[1].encode('utf-8'))

    @override_settings(
        DJANGO_ENV='production',
        DEBUG=True,
        SECRET_KEY='replace-with-generated-50plus-char-secret-key',
        ALLOWED_HOSTS=[],
        CSRF_TRUSTED_ORIGINS=[],
        SITE_URL='http://127.0.0.1:8000',
    )
    def test_check_env_detects_insecure_production_configuration(self):
        results = {r.name: r for r in evaluate_environment()}
        self.assertEqual(results['DEBUG'].status, 'FAIL')
        self.assertEqual(results['SECRET_KEY'].status, 'FAIL')
        self.assertEqual(results['ALLOWED_HOSTS'].status, 'FAIL')
        self.assertEqual(results['CSRF_TRUSTED_ORIGINS'].status, 'FAIL')
        self.assertEqual(results['SITE_URL'].status, 'FAIL')
        with self.assertRaises(CommandError):
            call_command('check_env', stdout=StringIO(), stderr=StringIO())

    def test_check_env_flags_missing_mpesa_and_mpesa_check_fails_cleanly(self):
        fresh_fernet_key = Fernet.generate_key().decode('utf-8')
        with override_settings(
            DJANGO_ENV='production',
            DEBUG=False,
            SECRET_KEY='x' * 64,
            FIELD_ENCRYPTION_KEY=fresh_fernet_key,
            ALLOWED_HOSTS=['beaconsofhope.org'],
            CSRF_TRUSTED_ORIGINS=['https://beaconsofhope.org'],
            SITE_URL='https://beaconsofhope.org',
            MPESA_SHORTCODE='',
            MPESA_CONSUMER_KEY='',
            MPESA_CONSUMER_SECRET='',
            MPESA_PASSKEY='',
        ):
            results = {r.name: r for r in evaluate_environment()}
            self.assertEqual(results['DEBUG'].status, 'PASS')
            self.assertEqual(results['SECRET_KEY'].status, 'PASS')
            self.assertEqual(results['FIELD_ENCRYPTION_KEY'].status, 'PASS')
            self.assertIn(results['MPESA_DARAJA'].status, ('WARN', 'FAIL'))

            with self.assertRaises(CommandError):
                call_command('mpesa_check', '--offline', stdout=StringIO(), stderr=StringIO())

    def test_context_processor_exposes_google_analytics_fallback(self):
        with override_settings(GOOGLE_ANALYTICS_ID='G-TESTENV999'):
            res = self.client.get(reverse('home'))
            self.assertEqual(res.status_code, 200)
            self.assertContains(res, 'G-TESTENV999')
