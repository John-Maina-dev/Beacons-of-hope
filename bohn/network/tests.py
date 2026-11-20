from datetime import date, timedelta

from django.contrib.admin.sites import site
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import RequestFactory, TestCase, override_settings

from .admin import export_as_csv
from .forms import normalise_kenyan_phone
from .models import (
    ContactMessage,
    Donation,
    ImpactMetric,
    ImpactStory,
    NewsletterSubscriber,
    PartnershipInquiry,
    Program,
    TeamMember,
    TraineeApplication,
    TransparencyDocument,
    UserProfile,
    VolunteerApplication,
    HeroSlide,
    SessionMedia,
    SiteSettings,
    SystemNotification,
    EmailLog,
)


class BaseTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.program = Program.objects.create(
            title='Digital Skills', slug='digital-skills', summary='Summary',
            curriculum_and_pathways='Step one\nStep two', objectives='Obj one\nObj two',
            outcomes_achieved='Outcome one',
        )
        ImpactMetric.objects.create(title='Graduates earning', baseline_value=10, current_value=84, unit_suffix='%', description='d')
        ImpactStory.objects.create(
            title='Story', slug='story', beneficiary_name='Ann', program=cls.program, before_situation='b',
            after_outcome='a', full_story='f', testimonial_quote='q', is_featured=True,
        )
        TeamMember.objects.create(name='Jane Doe', role='Director', member_type=TeamMember.LEADERSHIP, bio='b')
        TeamMember.objects.create(name='John Roe', role='Chair', member_type=TeamMember.BOARD, bio='b')

    def setUp(self):
        self.client.defaults['HTTP_HOST'] = 'localhost'


class PublicPageTests(BaseTestCase):
    def test_pages_render(self):
        urls = [
            '/', '/who-we-are/', '/programs/', f'/programs/{self.program.slug}/', '/sessions/', '/enrol/',
            '/get-involved/', '/donate/', '/impact/', f'/impact/?program={self.program.slug}',
            '/transparency/', '/contact/',
        ]
        for url in urls:
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 200)

    def test_unknown_program_is_404(self):
        self.assertEqual(self.client.get('/programs/missing/').status_code, 404)

    def test_inactive_program_hidden(self):
        Program.objects.filter(pk=self.program.pk).update(is_active=False)
        self.assertEqual(self.client.get(f'/programs/{self.program.slug}/').status_code, 404)

    def test_home_shows_metric_and_story(self):
        response = self.client.get('/')
        self.assertContains(response, 'Graduates earning')
        self.assertContains(response, 'Before')

    def test_progress_percent(self):
        metric = ImpactMetric(current_value=45, unit_suffix='%')
        self.assertEqual(metric.progress_percent, 45)
        self.assertGreater(ImpactMetric(current_value=320, unit_suffix='+').progress_percent, 0)

    def test_about_groups_team(self):
        response = self.client.get('/who-we-are/')
        self.assertContains(response, 'Jane Doe')
        self.assertContains(response, 'John Roe')


class FormTests(BaseTestCase):
    def test_phone_normalisation(self):
        self.assertEqual(normalise_kenyan_phone('0712 345 678'), '254712345678')
        self.assertEqual(normalise_kenyan_phone('+254 112 345 678'), '254112345678')
        with self.assertRaises(ValueError):
            normalise_kenyan_phone('12345')

    def enrol_data(self, **overrides):
        data = {
            'full_name': 'Test Trainee', 'phone_whatsapp': '0712345678', 'age': 19, 'gender': 'female',
            'sub_county_ward': 'Bobasi', 'guardian_name_contact': 'Parent 0700111222',
            'program': self.program.pk, 'education_background': 'KCSE', 'motivation_statement': 'Learn',
        }
        data.update(overrides)
        return data

    def test_enrol_success(self):
        response = self.client.post('/enrol/', self.enrol_data())
        self.assertRedirects(response, '/enrol/')
        self.assertEqual(TraineeApplication.objects.get().phone_whatsapp, '254712345678')

    def test_enrol_rejects_bad_age_and_honeypot(self):
        self.assertEqual(self.client.post('/enrol/', self.enrol_data(age=60)).status_code, 200)
        self.assertEqual(self.client.post('/enrol/', self.enrol_data(website='spam')).status_code, 200)
        self.assertEqual(TraineeApplication.objects.count(), 0)

    def test_volunteer_with_cv(self):
        today = date.today()
        response = self.client.post('/get-involved/', {
            'form_type': 'volunteer', 'full_name': 'Anna Muller', 'email': 'a@example.com', 'phone': '+4912345',
            'country_of_origin': 'Germany', 'applicant_type': 'international', 'area_of_interest': 'ict',
            'skills_summary': 'Developer', 'available_start_date': today + timedelta(days=30),
            'available_end_date': today + timedelta(days=90), 'needs_accommodation': 'on',
            'cv_file': SimpleUploadedFile('cv.pdf', b'%PDF-1.4', content_type='application/pdf'),
        })
        self.assertEqual(response.status_code, 302)
        application = VolunteerApplication.objects.get()
        self.assertTrue(application.needs_accommodation)
        application.cv_file.delete(save=False)

    def test_volunteer_end_before_start_rejected(self):
        today = date.today()
        response = self.client.post('/get-involved/', {
            'form_type': 'volunteer', 'full_name': 'B', 'email': 'b@example.com', 'phone': '1',
            'country_of_origin': 'X', 'applicant_type': 'local', 'area_of_interest': 'ict', 'skills_summary': 'x',
            'available_start_date': today + timedelta(days=30), 'available_end_date': today + timedelta(days=1),
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(VolunteerApplication.objects.count(), 0)

    def test_partnership_and_contact(self):
        self.client.post('/get-involved/', {
            'form_type': 'partner', 'organization_name': 'Acme', 'contact_person': 'Jo Doe', 'email': 'j@example.com',
            'org_type': 'corporate', 'support_type': 'equipment', 'equipment_or_proposal_details': '10 laptops',
        })
        self.client.post('/contact/', {'name': 'N', 'email': 'n@example.com', 'subject': 'Hi', 'message': 'Hello'})
        self.assertEqual(PartnershipInquiry.objects.count(), 1)
        self.assertEqual(ContactMessage.objects.count(), 1)

    def test_newsletter(self):
        self.client.post('/subscribe/', {'email': 'Sub@Example.com'})
        self.client.post('/subscribe/', {'email': 'sub@example.com'})
        self.assertEqual(NewsletterSubscriber.objects.count(), 1)
        self.assertEqual(NewsletterSubscriber.objects.get().email, 'sub@example.com')
        self.assertEqual(self.client.get('/subscribe/').status_code, 405)

    def test_newsletter_blocks_open_redirect(self):
        response = self.client.post('/subscribe/', {'email': 'x@example.com'}, HTTP_REFERER='http://evil.example/')
        self.assertEqual(response['Location'], '/')


class DonationTests(BaseTestCase):
    def donation_data(self, **overrides):
        data = {
            'donor_name': 'Jane Donor', 'donor_email': 'jane@example.com', 'donor_country': 'UK', 'amount': '50',
            'currency': 'USD', 'frequency': 'monthly', 'payment_method': 'card', 'dedicated_project': self.program.pk,
        }
        data.update(overrides)
        return data

    def test_card_donation_creates_receipt(self):
        response = self.client.post('/donate/', self.donation_data())
        donation = Donation.objects.get()
        self.assertRedirects(response, donation.get_receipt_url())
        self.assertTrue(donation.transaction_reference.startswith('BOHN-'))
        self.assertEqual(donation.status, Donation.COMPLETED)
        receipt = self.client.get(donation.get_receipt_url())
        self.assertContains(receipt, donation.transaction_reference)
        download = self.client.get(donation.get_receipt_url() + '?download=1')
        self.assertIn('attachment', download['Content-Disposition'])

    @override_settings(BOHN_PAYMENT_SIMULATION=False)
    def test_receipt_hides_demo_notice_when_live(self):
        self.client.post('/donate/', self.donation_data())
        receipt = self.client.get(Donation.objects.get().get_receipt_url())
        self.assertNotContains(receipt, 'Demonstration receipt')

    def test_mpesa_requires_valid_phone_and_kes(self):
        bad = self.client.post('/donate/', self.donation_data(payment_method='mpesa', mpesa_phone_number='123'))
        self.assertEqual(bad.status_code, 200)
        good = self.client.post('/donate/', self.donation_data(
            payment_method='mpesa', mpesa_phone_number='0722000111', currency='KES', amount='1000'))
        self.assertEqual(good.status_code, 302)
        self.assertEqual(Donation.objects.get().mpesa_phone_number, '254722000111')

    def test_bank_donation_pending_and_invalid_amounts_rejected(self):
        self.client.post('/donate/', self.donation_data(payment_method='bank'))
        self.assertEqual(Donation.objects.get().status, Donation.PENDING)
        self.assertEqual(self.client.post('/donate/', self.donation_data(amount='-5')).status_code, 200)
        self.assertEqual(self.client.post('/donate/', self.donation_data(currency='KES', amount='50')).status_code, 200)
        self.assertEqual(Donation.objects.count(), 1)

    def test_unknown_receipt_is_404(self):
        self.assertEqual(self.client.get('/donate/receipt/BOHN-UNKNOWN/').status_code, 404)

    def test_references_are_unique(self):
        for _ in range(5):
            self.client.post('/donate/', self.donation_data())
        references = set(Donation.objects.values_list('transaction_reference', flat=True))
        self.assertEqual(len(references), 5)


class AdminTests(BaseTestCase):
    def setUp(self):
        super().setUp()
        self.admin_user = get_user_model().objects.create_superuser('admin', 'a@example.com', 'pw')
        self.client.force_login(self.admin_user)
        Donation.objects.create(
            donor_name='D', donor_email='d@example.com', donor_country='KE', amount=10, currency='USD',
            transaction_reference='BOHN-TEST-1',
        )
        NewsletterSubscriber.objects.create(email='n@example.com')

    def test_export_action_registered_on_required_admins(self):
        for model in (Donation, TraineeApplication, VolunteerApplication, PartnershipInquiry, NewsletterSubscriber):
            with self.subTest(model=model.__name__):
                self.assertIn(export_as_csv, site._registry[model].actions)

    def test_csv_export_content(self):
        request = RequestFactory().get('/')
        response = export_as_csv(site._registry[Donation], request, Donation.objects.all())
        self.assertEqual(response['Content-Type'], 'text/csv; charset=utf-8')
        lines = response.content.decode('utf-8-sig').splitlines()
        self.assertEqual(len(lines), 2)
        self.assertIn('BOHN-TEST-1', lines[1])
        self.assertIn('Pending', lines[1])

    def test_export_via_admin_changelist(self):
        response = self.client.post('/admin/network/newslettersubscriber/', {
            'action': 'export_as_csv',
            '_selected_action': [str(s.pk) for s in NewsletterSubscriber.objects.all()],
        })
        self.assertEqual(response.status_code, 200)
        self.assertIn('n@example.com', response.content.decode('utf-8-sig'))

    def test_all_admin_pages_load(self):
        for model in site._registry:
            if model._meta.app_label != 'network':
                continue
            base = f'/admin/network/{model._meta.model_name}/'
            with self.subTest(model=model.__name__):
                self.assertEqual(self.client.get(base).status_code, 200)
                self.assertEqual(self.client.get(base + 'add/').status_code, 200)


class TransparencyTests(BaseTestCase):
    def test_documents_grouped_by_type(self):
        TransparencyDocument.objects.create(
            title='Annual Report 2024', doc_type=TransparencyDocument.ANNUAL_REPORT, fiscal_year='2024',
            summary='s', published_date=date(2025, 3, 1), file=SimpleUploadedFile('r.pdf', b'%PDF-1.4'),
        )
        response = self.client.get('/transparency/')
        self.assertContains(response, 'Annual Report 2024')
        self.assertContains(response, 'No documents have been published in this category yet.')
        TransparencyDocument.objects.get().file.delete(save=False)


class AuthAndPortalTests(BaseTestCase):
    def test_user_registration_pending_state(self):
        response = self.client.post('/accounts/register/', {
            'first_name': 'Alice',
            'last_name': 'Kerubo',
            'username': 'alice_k',
            'email': 'alice@example.com',
            'phone_whatsapp': '0712334455',
            'role': 'trainee',
            'sub_county_ward': 'Nyaribari Chache',
            'bio': 'Aspiring web developer',
            'password': 'Password123!',
            'confirm_password': 'Password123!',
        })
        self.assertRedirects(response, '/accounts/pending/')
        user = get_user_model().objects.get(username='alice_k')
        self.assertEqual(user.profile.approval_status, UserProfile.STATUS_PENDING)
        self.assertEqual(user.profile.role, UserProfile.ROLE_TRAINEE)
        self.assertEqual(user.profile.phone_whatsapp, '254712334455')

    def test_pending_user_cannot_bypass_to_portal(self):
        user = get_user_model().objects.create_user('bob_p', 'bob@example.com', 'Pass123!')
        user.profile.approval_status = UserProfile.STATUS_PENDING
        user.profile.save()

        # Login attempt
        response = self.client.post('/accounts/login/', {
            'username_or_email': 'bob_p',
            'password': 'Pass123!',
        })
        self.assertRedirects(response, '/accounts/pending/')

    def test_approved_user_accesses_portal(self):
        user = get_user_model().objects.create_user('carol_appr', 'carol@example.com', 'Pass123!')
        user.profile.approval_status = UserProfile.STATUS_APPROVED
        user.profile.save()

        self.client.force_login(user)
        response = self.client.get('/portal/')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Welcome, carol_appr')

    def test_notification_mark_read(self):
        user = get_user_model().objects.create_user('dave_n', 'dave@example.com', 'Pass123!')
        user.profile.approval_status = UserProfile.STATUS_APPROVED
        user.profile.save()
        notif = SystemNotification.objects.create(recipient=user, title='Test Notif', message='Content')

        self.client.force_login(user)
        self.client.post(f'/portal/notifications/{notif.pk}/read/')
        notif.refresh_from_db()
        self.assertTrue(notif.is_read)


class CustomAdminCommandCenterTests(BaseTestCase):
    def setUp(self):
        super().setUp()
        self.admin_user = get_user_model().objects.create_superuser('admin_lead', 'lead@example.com', 'AdminPass123!')
        self.regular_user = get_user_model().objects.create_user('reg_user', 'reg@example.com', 'RegPass123!')
        self.regular_user.profile.approval_status = UserProfile.STATUS_APPROVED
        self.regular_user.profile.save()

    def test_regular_user_blocked_from_admin_center(self):
        self.client.force_login(self.regular_user)
        response = self.client.get('/dashboard/admin/')
        self.assertRedirects(response, '/portal/')

    def test_admin_accesses_all_command_center_views(self):
        self.client.force_login(self.admin_user)
        endpoints = [
            '/dashboard/admin/',
            '/dashboard/admin/users/',
            '/dashboard/admin/homepage/',
            '/dashboard/admin/media/',
            '/dashboard/admin/communications/',
            '/dashboard/admin/content/',
        ]
        for url in endpoints:
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 200)

    def test_admin_approves_pending_user(self):
        pending_u = get_user_model().objects.create_user('pending_guy', 'guy@example.com', 'Pass123!')
        pending_u.profile.approval_status = UserProfile.STATUS_PENDING
        pending_u.profile.save()

        self.client.force_login(self.admin_user)
        response = self.client.post(f'/dashboard/admin/users/{pending_u.pk}/approve/')
        self.assertRedirects(response, '/dashboard/admin/users/')

        pending_u.refresh_from_db()
        self.assertEqual(pending_u.profile.approval_status, UserProfile.STATUS_APPROVED)
        self.assertTrue(pending_u.is_active)
        # Check approval email logged
        self.assertTrue(EmailLog.objects.filter(recipient_email=pending_u.email, status=EmailLog.STATUS_SENT).exists())

    def test_admin_generates_password_reset_link(self):
        target = get_user_model().objects.create_user('target_user', 'target@example.com', 'Pass123!')
        self.client.force_login(self.admin_user)
        response = self.client.post(f'/dashboard/admin/users/{target.pk}/reset-link/')
        self.assertRedirects(response, '/dashboard/admin/users/')
        self.assertTrue(EmailLog.objects.filter(recipient_email=target.email, subject__icontains='Password Reset').exists())

    def test_admin_email_broadcast(self):
        u1 = get_user_model().objects.create_user('trainee1', 't1@example.com', 'Pass123!')
        u1.profile.role = UserProfile.ROLE_TRAINEE
        u1.profile.approval_status = UserProfile.STATUS_APPROVED
        u1.profile.save()

        self.client.force_login(self.admin_user)
        response = self.client.post('/dashboard/admin/communications/', {
            'action': 'send_broadcast',
            'audience': 'trainees',
            'subject': 'Cohort Schedule Update',
            'message': 'Classes begin on Monday at 9 AM.',
            'push_system_notification': 'on',
        })
        self.assertRedirects(response, '/dashboard/admin/communications/?tab=logs')
        self.assertTrue(EmailLog.objects.filter(recipient_email='t1@example.com').exists())
        self.assertTrue(SystemNotification.objects.filter(recipient=u1).exists())

    def test_session_media_gallery(self):
        item = SessionMedia.objects.create(
            title='Field Session Demo',
            media_type=SessionMedia.TYPE_PHOTO,
            program=self.program,
            image_url='https://example.com/test.jpg',
            session_date=date.today(),
            location='Kisii',
            is_featured_on_home=True,
        )
        response = self.client.get('/sessions/')
        self.assertContains(response, 'Field Session Demo')
        self.assertContains(response, 'Kisii')

        # Admin delete
        self.client.force_login(self.admin_user)
        self.client.post(f'/dashboard/admin/media/{item.pk}/delete/')
        self.assertEqual(SessionMedia.objects.count(), 0)

