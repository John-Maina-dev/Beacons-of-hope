from datetime import date, timedelta
from django.contrib.auth.models import User
from django.test import Client, TestCase
from django.urls import reverse

from accounts.models import Profile
from .models import VolunteerApplication, VolunteerOpportunity


class VolunteerOpportunityModelTest(TestCase):
    def test_opportunity_properties(self):
        opp = VolunteerOpportunity.objects.create(
            title="Technical Writer & Content Mentor",
            category=VolunteerOpportunity.CAT_MEDIA,
            description="Help document trainee code and project impact.",
            responsibilities="Review articles\nDraft tutorials",
            requirements="Good English\nWriting background",
        )
        self.assertEqual(opp.slug, "technical-writer-content-mentor")
        self.assertEqual(len(opp.responsibilities_list), 2)
        self.assertEqual(opp.responsibilities_list[0], "Review articles")
        self.assertEqual(len(opp.requirements_list), 2)


class VolunteerApplicationModelTest(TestCase):
    def test_auto_reference_generation(self):
        app = VolunteerApplication.objects.create(
            full_name="Alex Kim",
            email="alex@test.org",
            phone="+1 555 123 4567",
            country_of_origin="Canada",
            applicant_type=VolunteerApplication.TYPE_INTERNATIONAL,
            area_of_interest=VolunteerOpportunity.CAT_ICT,
            skills_summary="Web development",
            available_start_date=date.today(),
            available_end_date=date.today() + timedelta(days=60),
        )
        self.assertTrue(app.reference_no.startswith("VOL-"))
        self.assertEqual(app.status, VolunteerApplication.STATUS_PENDING)


class PublicVolunteersFlowTest(TestCase):
    def setUp(self):
        self.client = Client()
        self.opp = VolunteerOpportunity.objects.create(
            title="Agroforestry Field Fellow",
            category=VolunteerOpportunity.CAT_AGRI,
            description="Tree nursery training.",
            is_active=True,
        )

    def test_list_and_detail_views(self):
        resp = self.client.get(reverse('volunteers:list'))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Agroforestry Field Fellow")

        detail_resp = self.client.get(reverse('volunteers:detail', kwargs={'slug': self.opp.slug}))
        self.assertEqual(detail_resp.status_code, 200)
        self.assertContains(detail_resp, "Tree nursery training.")

    def test_apply_page_and_honeypot(self):
        resp = self.client.get(reverse('volunteers:apply') + f'?role={self.opp.slug}')
        self.assertEqual(resp.status_code, 200)

        # Bot submission
        bot_data = {
            'bot_trap': 'I am a bot',
            'full_name': 'Bot Name',
            'email': 'bot@test.org',
            'phone': '12345',
            'country_of_origin': 'Unknown',
            'applicant_type': 'local',
            'area_of_interest': 'ict',
            'skills_summary': 'spam',
            'available_start_date': str(date.today()),
            'available_end_date': str(date.today() + timedelta(days=10)),
        }
        resp = self.client.post(reverse('volunteers:apply'), bot_data)
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(VolunteerApplication.objects.filter(full_name='Bot Name').exists())

    def test_valid_volunteer_application_flow(self):
        valid_data = {
            'opportunity': self.opp.id,
            'full_name': 'Grace Wanjiku',
            'email': 'grace@test.org',
            'phone': '+254 711 222 333',
            'country_of_origin': 'Kenya',
            'applicant_type': 'local',
            'area_of_interest': 'agriculture',
            'skills_summary': 'Agronomist with 3 years drip irrigation experience.',
            'available_start_date': str(date.today() + timedelta(days=5)),
            'available_end_date': str(date.today() + timedelta(days=60)),
            'needs_accommodation': False,
        }
        resp = self.client.post(reverse('volunteers:apply'), valid_data)
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(resp.url, reverse('volunteers:apply_success'))

        app = VolunteerApplication.objects.filter(full_name='Grace Wanjiku').first()
        self.assertIsNotNone(app)

        # Success page
        success_resp = self.client.get(reverse('volunteers:apply_success'))
        self.assertEqual(success_resp.status_code, 200)
        self.assertContains(success_resp, app.reference_no)


class DashboardVolunteersTest(TestCase):
    def setUp(self):
        self.client = Client()
        # Admin
        self.admin = User.objects.create_user(
            username='admin_lead',
            email='lead@test.org',
            password='Password123!',
            is_staff=True,
        )
        profile, _ = Profile.objects.get_or_create(user=self.admin)
        profile.role = Profile.ROLE_ADMIN
        profile.status = Profile.STATUS_APPROVED
        profile.save()

        # Regular
        self.regular = User.objects.create_user(
            username='user_tom',
            email='tom@test.org',
            password='Password123!',
        )
        reg_prof, _ = Profile.objects.get_or_create(user=self.regular)
        reg_prof.role = Profile.ROLE_USER
        reg_prof.status = Profile.STATUS_APPROVED
        reg_prof.save()

        self.opp = VolunteerOpportunity.objects.create(
            title="Grant Specialist",
            category=VolunteerOpportunity.CAT_FUND,
            description="Grant proposals.",
            is_active=True,
        )
        self.app = VolunteerApplication.objects.create(
            full_name="David Miller",
            email="david@test.org",
            phone="+44 20 7946 0912",
            country_of_origin="United Kingdom",
            applicant_type=VolunteerApplication.TYPE_INTERNATIONAL,
            area_of_interest=VolunteerOpportunity.CAT_FUND,
            skills_summary="Fundraising expert",
            available_start_date=date.today(),
            available_end_date=date.today() + timedelta(days=30),
        )

    def test_dashboard_volunteers_access(self):
        # Anonymous -> 302
        resp = self.client.get(reverse('dashboard:volunteers'))
        self.assertEqual(resp.status_code, 302)

        # Regular -> 403
        self.client.force_login(self.regular)
        resp = self.client.get(reverse('dashboard:volunteers'))
        self.assertEqual(resp.status_code, 403)

        # Admin -> 200
        self.client.force_login(self.admin)
        resp = self.client.get(reverse('dashboard:volunteers'))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "David Miller")

    def test_status_update(self):
        self.client.force_login(self.admin)
        url = reverse('dashboard:volunteer_status_update', kwargs={'application_id': self.app.id})
        resp = self.client.post(url, {'status': 'approved', 'admin_notes': 'Verified credentials'})
        self.assertEqual(resp.status_code, 302)
        self.app.refresh_from_db()
        self.assertEqual(self.app.status, 'approved')
        self.assertEqual(self.app.reviewed_by, self.admin)

    def test_opportunity_toggle(self):
        self.client.force_login(self.admin)
        url = reverse('dashboard:volunteer_opp_toggle', kwargs={'opp_id': self.opp.id})
        self.client.post(url)
        self.opp.refresh_from_db()
        self.assertFalse(self.opp.is_active)

    def test_export_volunteers_csv(self):
        self.client.force_login(self.admin)
        url = reverse('dashboard:volunteers_export_csv')
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp['Content-Type'], 'text/csv')
        self.assertContains(resp, "David Miller")

    def test_dashboard_create_opportunity_defaults_active_and_validation(self):
        self.client.force_login(self.admin)
        url = reverse('dashboard:volunteers')

        # Invalid POST renders inline field errors and keeps modal open
        bad_resp = self.client.post(url, {
            'action': 'create_opportunity',
            'title': '',
            'category': 'Climate Resilience',
        })
        self.assertEqual(bad_resp.status_code, 200)
        self.assertTrue(bad_resp.context['open_opp_modal'])
        self.assertContains(bad_resp, 'This field is required')

        # Valid POST without unchecked is_active (checked in modal by default -> sent 'on')
        good_resp = self.client.post(url, {
            'action': 'create_opportunity',
            '_publishing_controls_present': '1',
            'is_active': 'on',
            'title': 'Solar Microgrid Technician Mentor',
            'category': 'Climate Resilience',
            'opportunity_type': 'both',
            'duration': '4 Weeks',
            'location': 'Kisii County',
            'spots_available': '2',
            'description': 'Mentor local youth on solar maintenance.',
            'requirements': 'Certified electrical background',
            'responsibilities': 'Lead field practical sessions',
        }, follow=True)
        self.assertEqual(good_resp.status_code, 200)
        created = VolunteerOpportunity.objects.get(title='Solar Microgrid Technician Mentor')
        self.assertTrue(created.is_active)
        self.assertEqual(created.category, 'Climate Resilience')
        detail_url = reverse('volunteers:detail', kwargs={'slug': created.slug})
        self.assertContains(good_resp, detail_url)

        # Newly created active opportunity immediately appears on public /volunteers/
        pub_resp = self.client.get(reverse('volunteers:list'))
        self.assertEqual(pub_resp.status_code, 200)
        self.assertContains(pub_resp, 'Solar Microgrid Technician Mentor')
        self.assertContains(pub_resp, 'Climate Resilience')
