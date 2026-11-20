from django.contrib.auth.models import User
from django.test import Client, TestCase
from django.urls import reverse

from accounts.models import Profile
from .models import Program


class ProgramModelTest(TestCase):
    def test_program_creation_and_slugification(self):
        program = Program.objects.create(
            title="Solar Micro-Irrigation Mastery",
            track=Program.TRACK_AGRI,
            summary="Hands-on mastery of solar water pumping.",
            curriculum_pathways="Module 1: Solar Panels\nModule 2: Water Pumping",
            objectives="Objective 1\nObjective 2",
            outcomes_achieved="Outcome 1\nOutcome 2",
        )
        self.assertEqual(program.slug, "solar-micro-irrigation-mastery")
        self.assertEqual(len(program.curriculum_list), 2)
        self.assertEqual(program.curriculum_list[0], "Module 1: Solar Panels")
        self.assertEqual(len(program.objectives_list), 2)
        self.assertEqual(len(program.outcomes_list), 2)
        self.assertEqual(program.get_absolute_url(), f"/programs/{program.slug}/")

    def test_duplicate_title_slug_uniqueness(self):
        p1 = Program.objects.create(title="Web Development", summary="S1")
        p2 = Program.objects.create(title="Web Development", summary="S2")
        self.assertNotEqual(p1.slug, p2.slug)
        self.assertTrue(p2.slug.startswith("web-development-"))


class ProgramPublicViewsTest(TestCase):
    def setUp(self):
        self.client = Client()
        self.program_ict = Program.objects.create(
            title="Full Stack Software Bootcamp",
            track=Program.TRACK_ICT,
            summary="Python and Django engineering in Kisii.",
            curriculum_pathways="Step 1\nStep 2",
            is_active=True,
            order=1,
        )
        self.program_agri = Program.objects.create(
            title="Hydroponics Farming Hub",
            track=Program.TRACK_AGRI,
            summary="Modern soil-less farming techniques.",
            curriculum_pathways="Step 1\nStep 2",
            is_active=True,
            order=2,
        )
        self.inactive_prog = Program.objects.create(
            title="Draft Secret Pathway",
            track=Program.TRACK_ENTREPRENEUR,
            summary="Unpublished curriculum.",
            is_active=False,
        )

    def test_programs_list_view_and_backward_compatibility(self):
        # Test reverse('programs') and reverse('programs:list')
        resp1 = self.client.get(reverse('programs'))
        self.assertEqual(resp1.status_code, 200)
        self.assertContains(resp1, "Full Stack Software Bootcamp")
        self.assertContains(resp1, "Hydroponics Farming Hub")
        self.assertNotContains(resp1, "Draft Secret Pathway")

        resp2 = self.client.get(reverse('programs:list'))
        self.assertEqual(resp2.status_code, 200)

    def test_track_filtering(self):
        resp = self.client.get(reverse('programs:list') + '?track=ict')
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Full Stack Software Bootcamp")
        self.assertNotContains(resp, "Hydroponics Farming Hub")

    def test_program_detail_view(self):
        url = reverse('programs:detail', kwargs={'slug': self.program_ict.slug})
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Full Stack Software Bootcamp")
        self.assertContains(resp, "Python and Django engineering in Kisii.")

    def test_inactive_program_hidden_from_public(self):
        url = reverse('programs:detail', kwargs={'slug': self.inactive_prog.slug})
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 404)


class ProgramDashboardViewsTest(TestCase):
    def setUp(self):
        self.client = Client()
        # Admin user
        self.admin_user = User.objects.create_user(
            username='admin_tester',
            email='admin@test.org',
            password='Password123!',
            is_staff=True,
        )
        profile, _ = Profile.objects.get_or_create(user=self.admin_user)
        profile.role = Profile.ROLE_ADMIN
        profile.status = Profile.STATUS_APPROVED
        profile.save()

        # Regular user
        self.regular_user = User.objects.create_user(
            username='regular_jane',
            email='jane@test.org',
            password='Password123!',
        )
        reg_profile, _ = Profile.objects.get_or_create(user=self.regular_user)
        reg_profile.role = Profile.ROLE_USER
        reg_profile.status = Profile.STATUS_APPROVED
        reg_profile.save()

        self.program = Program.objects.create(
            title="Initial Test Program",
            track=Program.TRACK_ICT,
            summary="Original summary text.",
            curriculum_pathways="Step 1\nStep 2",
            is_active=True,
            order=1,
        )

    def test_dashboard_programs_access_control(self):
        # Anonymous -> redirect to login
        url = reverse('dashboard:programs')
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 302)

        # Regular user -> 403 Forbidden
        self.client.force_login(self.regular_user)
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 403)

        # Admin user -> 200 OK
        self.client.force_login(self.admin_user)
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Initial Test Program")

    def test_dashboard_program_create(self):
        self.client.force_login(self.admin_user)
        url = reverse('dashboard:programs')
        post_data = {
            'action': 'create',
            'title': 'New Agro-Forestry Track',
            'track': Program.TRACK_AGRI,
            'tagline': 'Tree nursery and smart pruning',
            'summary': 'Empowering local community tree planters.',
            'curriculum_pathways': 'W1: Nursery\nW2: Transplanting',
            'objectives': 'Obj 1',
            'outcomes_achieved': 'Outcome 1',
            'location': 'Kisii County',
            'duration': '4 Weeks',
            'placement_rate': '90%',
            'tuition_status': '100% Subsidized',
            'order': 5,
        }
        resp = self.client.post(url, post_data)
        self.assertEqual(resp.status_code, 302)
        self.assertTrue(Program.objects.filter(title='New Agro-Forestry Track').exists())

    def test_dashboard_program_edit(self):
        self.client.force_login(self.admin_user)
        url = reverse('dashboard:program_edit', kwargs={'program_id': self.program.id})
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 200)

        post_data = {
            'title': 'Updated Title for Program',
            'track': Program.TRACK_ICT,
            'tagline': 'Updated Tagline',
            'summary': 'Updated summary narrative.',
            'curriculum_pathways': 'New Step 1\nNew Step 2',
            'objectives': 'New Obj',
            'outcomes_achieved': 'New Outcome',
            'location': 'Kisii Hub',
            'duration': '10 Weeks',
            'placement_rate': '85%',
            'tuition_status': 'Free',
            'order': 2,
            'is_active': True,
        }
        resp = self.client.post(url, post_data)
        self.assertEqual(resp.status_code, 302)
        self.program.refresh_from_db()
        self.assertEqual(self.program.title, 'Updated Title for Program')

    def test_dashboard_program_toggle_and_delete(self):
        self.client.force_login(self.admin_user)
        # Toggle
        toggle_url = reverse('dashboard:program_toggle', kwargs={'program_id': self.program.id})
        self.client.post(toggle_url)
        self.program.refresh_from_db()
        self.assertFalse(self.program.is_active)

        # Delete
        delete_url = reverse('dashboard:program_delete', kwargs={'program_id': self.program.id})
        self.client.post(delete_url)
        self.assertFalse(Program.objects.filter(pk=self.program.id).exists())
