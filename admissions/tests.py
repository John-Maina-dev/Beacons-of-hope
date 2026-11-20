from datetime import date, timedelta
from django.contrib.auth.models import User
from django.test import Client, TestCase
from django.urls import reverse

from accounts.models import Profile
from programs.models import Program
from .models import Cohort, TraineeApplication


class CohortModelTest(TestCase):
    def setUp(self):
        self.program = Program.objects.create(
            title="Digital Skills Academy",
            track=Program.TRACK_ICT,
            summary="Test summary",
        )

    def test_cohort_properties(self):
        cohort = Cohort.objects.create(
            program=self.program,
            name="Spring 2026 Batch",
            start_date=date.today() + timedelta(days=10),
            end_date=date.today() + timedelta(days=90),
            capacity=2,
            status=Cohort.STATUS_OPEN,
        )
        self.assertTrue(cohort.slug.startswith("digital-skills-academy-spring-2026-batch"))
        self.assertEqual(cohort.accepted_count, 0)
        self.assertEqual(cohort.remaining_seats, 2)
        self.assertFalse(cohort.is_full)

        # Add 2 accepted applications
        TraineeApplication.objects.create(
            full_name="Student 1",
            phone_whatsapp="0711111111",
            age=20,
            gender="female",
            sub_county_ward="Kitutu Central",
            guardian_name_contact="Guardian 1",
            program=self.program,
            cohort=cohort,
            education_background="KCSE",
            motivation_statement="I love tech",
            status=TraineeApplication.STATUS_ACCEPTED,
        )
        TraineeApplication.objects.create(
            full_name="Student 2",
            phone_whatsapp="0722222222",
            age=22,
            gender="male",
            sub_county_ward="Nyaribari",
            guardian_name_contact="Guardian 2",
            program=self.program,
            cohort=cohort,
            education_background="Diploma",
            motivation_statement="I love tech",
            status=TraineeApplication.STATUS_ACCEPTED,
        )

        self.assertEqual(cohort.accepted_count, 2)
        self.assertEqual(cohort.remaining_seats, 0)
        self.assertTrue(cohort.is_full)


class TraineeApplicationModelTest(TestCase):
    def test_auto_reference_generation(self):
        prog = Program.objects.create(title="Agri Hub", summary="Agri summary")
        app = TraineeApplication.objects.create(
            full_name="John Bosire",
            phone_whatsapp="0700000000",
            age=25,
            gender="male",
            sub_county_ward="Bonchari",
            guardian_name_contact="Mary Bosire",
            program=prog,
            education_background="Certificate",
            motivation_statement="Farming is my passion",
        )
        self.assertTrue(app.reference_no.startswith(("STU-", "BOHN-")))
        self.assertEqual(app.status, TraineeApplication.STATUS_PENDING)


class PublicAdmissionsFlowTest(TestCase):
    def setUp(self):
        self.client = Client()
        self.prog = Program.objects.create(
            title="Software Apprenticeship",
            slug="software-apprenticeship",
            track=Program.TRACK_ICT,
            summary="Coding",
            is_active=True,
        )
        self.cohort = Cohort.objects.create(
            program=self.prog,
            name="Cohort A",
            start_date=date.today(),
            end_date=date.today() + timedelta(days=60),
            capacity=30,
            status=Cohort.STATUS_OPEN,
        )

    def test_apply_page_renders_and_preselects_program(self):
        resp = self.client.get(reverse('admissions:apply') + f'?program={self.prog.slug}')
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Software Apprenticeship")

    def test_bot_spam_honeypot_rejection(self):
        data = {
            'company_site': 'http://spambot.com',
            'full_name': 'Spam Bot',
            'phone_whatsapp': '0700000000',
            'age': 22,
            'gender': 'other',
            'sub_county_ward': 'Internet',
            'guardian_name_contact': 'None',
            'program': self.prog.id,
            'education_background': 'None',
            'motivation_statement': 'Buy crypto',
        }
        resp = self.client.post(reverse('admissions:apply'), data)
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(TraineeApplication.objects.filter(full_name='Spam Bot').exists())

    def test_valid_application_submission_flow(self):
        data = {
            'full_name': 'Mary Kwamboka',
            'email': 'mary@test.org',
            'phone_whatsapp': '+254 712 345 678',
            'age': 21,
            'gender': 'female',
            'sub_county_ward': 'Kitutu Chache South',
            'guardian_name_contact': 'Parent +254 700 000 000',
            'program': self.prog.id,
            'cohort': self.cohort.id,
            'education_background': 'KCSE 2024',
            'motivation_statement': 'I want to build software for rural schools.',
            'has_computer_access': True,
        }
        resp = self.client.post(reverse('admissions:apply'), data)
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(resp.url, reverse('admissions:apply_success'))

        app = TraineeApplication.objects.filter(full_name='Mary Kwamboka').first()
        self.assertIsNotNone(app)
        self.assertEqual(app.program, self.prog)

        # Check success page
        success_resp = self.client.get(reverse('admissions:apply_success'))
        self.assertEqual(success_resp.status_code, 200)
        self.assertContains(success_resp, app.reference_no)

        # Check self-service check_status
        status_resp = self.client.get(reverse('admissions:check_status') + f'?q={app.reference_no}')
        self.assertEqual(status_resp.status_code, 200)
        self.assertContains(status_resp, "Mary Kwamboka")
        self.assertContains(status_resp, "Under Review")


class DashboardAdmissionsTest(TestCase):
    def setUp(self):
        self.client = Client()
        # Admin
        self.admin = User.objects.create_user(
            username='admin_officer',
            email='officer@test.org',
            password='Password123!',
            is_staff=True,
        )
        profile, _ = Profile.objects.get_or_create(user=self.admin)
        profile.role = Profile.ROLE_ADMIN
        profile.status = Profile.STATUS_APPROVED
        profile.save()

        # Regular user
        self.regular = User.objects.create_user(
            username='user_paul',
            email='paul@test.org',
            password='Password123!',
        )
        reg_prof, _ = Profile.objects.get_or_create(user=self.regular)
        reg_prof.role = Profile.ROLE_USER
        reg_prof.status = Profile.STATUS_APPROVED
        reg_prof.save()

        self.prog = Program.objects.create(title="Climate Smart Agri", summary="Agri")
        self.application = TraineeApplication.objects.create(
            full_name="Eunice Moraa",
            email="eunice@test.org",
            phone_whatsapp="0799999999",
            age=24,
            gender="female",
            sub_county_ward="South Mugirango",
            guardian_name_contact="Mother 0788888888",
            program=self.prog,
            education_background="Diploma",
            motivation_statement="Hydroponics farming",
        )

    def test_dashboard_access_control(self):
        # Anonymous -> 302
        resp = self.client.get(reverse('dashboard:admissions'))
        self.assertEqual(resp.status_code, 302)

        # Regular -> 403
        self.client.force_login(self.regular)
        resp = self.client.get(reverse('dashboard:admissions'))
        self.assertEqual(resp.status_code, 403)

        # Admin -> 200
        self.client.force_login(self.admin)
        resp = self.client.get(reverse('dashboard:admissions'))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Eunice Moraa")

    def test_dashboard_status_update(self):
        self.client.force_login(self.admin)
        url = reverse('dashboard:admissions_status_update', kwargs={'application_id': self.application.id})
        resp = self.client.post(url, {
            'status': 'accepted',
            'admin_feedback': 'Welcome to the cohort!',
        })
        self.assertEqual(resp.status_code, 302)
        self.application.refresh_from_db()
        self.assertEqual(self.application.status, 'accepted')
        self.assertEqual(self.application.admin_feedback, 'Welcome to the cohort!')
        self.assertEqual(self.application.reviewed_by, self.admin)

    def test_export_admissions_csv(self):
        self.client.force_login(self.admin)
        url = reverse('dashboard:admissions_export_csv')
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp['Content-Type'], 'text/csv')
        self.assertContains(resp, "Eunice Moraa")
        self.assertContains(resp, self.application.reference_no)
