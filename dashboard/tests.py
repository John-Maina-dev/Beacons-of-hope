import io
import json

from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse

from accounts.models import Profile, RolePermission
from core.models import AuditLog, HeroSlide, HomeSection, SiteSetting


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class DashboardViewsTests(TestCase):

    def setUp(self):
        # 1. Superuser
        self.super_admin = User.objects.create_superuser(
            username='mash_super',
            email='mash@beaconsofhope.org',
            password='Password123!',
        )
        self.super_admin.profile.role = Profile.ROLE_SUPER_ADMIN
        self.super_admin.profile.status = Profile.STATUS_APPROVED
        self.super_admin.profile.save()

        # 2. Staff Admin
        self.staff_admin = User.objects.create_user(
            username='staff_sarah',
            email='sarah@beaconsofhope.org',
            password='Password123!',
            is_staff=True,
        )
        self.staff_admin.profile.role = Profile.ROLE_ADMIN
        self.staff_admin.profile.status = Profile.STATUS_APPROVED
        self.staff_admin.profile.save()

        # 3. Regular Approved Member
        self.regular_user = User.objects.create_user(
            username='member_john',
            email='john@beaconsofhope.org',
            password='Password123!',
        )
        self.regular_user.profile.role = Profile.ROLE_USER
        self.regular_user.profile.status = Profile.STATUS_APPROVED
        self.regular_user.profile.save()

        # 4. Pending Member
        self.pending_user = User.objects.create_user(
            username='pending_applicant',
            email='applicant@beaconsofhope.org',
            password='Password123!',
        )
        self.pending_user.profile.status = Profile.STATUS_PENDING
        self.pending_user.profile.save()

        # Sections
        self.sec1 = HomeSection.objects.create(section_key='about', name='About Us', order=1, is_visible=True)
        self.sec2 = HomeSection.objects.create(section_key='programs', name='Programs', order=2, is_visible=True)

        # Hero Slide
        self.slide1 = HeroSlide.objects.create(title="Slide One", subtitle="Sub One", order=1)
        self.slide2 = HeroSlide.objects.create(title="Slide Two", subtitle="Sub Two", order=2)

    def test_non_staff_cannot_access_dashboard(self):
        """Regular users and anonymous visitors cannot access any dashboard views."""
        endpoints = [
            'dashboard:overview',
            'dashboard:users',
            'dashboard:home_settings',
            'dashboard:site_settings',
            'dashboard:content',
            'dashboard:gallery',
            'dashboard:mailer',
            'dashboard:notifications',
            'dashboard:audit',
            'dashboard:backups',
        ]
        # Anonymous
        for ep in endpoints:
            res = self.client.get(reverse(ep))
            self.assertEqual(res.status_code, 302)

        # Regular authenticated member
        self.client.force_login(self.regular_user)
        for ep in endpoints:
            res = self.client.get(reverse(ep))
            self.assertIn(res.status_code, [302, 403])

    def test_overview_kpis_and_diagnostics(self):
        """Staff admin can access dashboard overview and see KPIs."""
        self.client.force_login(self.staff_admin)
        res = self.client.get(reverse('dashboard:overview'))
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, "Overview &amp; Operational KPIs")
        self.assertContains(res, "Registered Users")
        self.assertContains(res, "System Diagnostics")

    def test_user_approval_workflow(self):
        """Admin can approve a pending user account."""
        self.client.force_login(self.staff_admin)
        post_data = {
            'action': 'approve',
            'user_id': self.pending_user.id,
        }
        res = self.client.post(reverse('dashboard:users'), post_data)
        self.assertEqual(res.status_code, 302)

        self.pending_user.profile.refresh_from_db()
        self.assertEqual(self.pending_user.profile.status, Profile.STATUS_APPROVED)
        self.assertEqual(self.pending_user.profile.approved_by, self.staff_admin)

    def test_export_users_csv(self):
        """Admin can export user accounts to CSV format."""
        self.client.force_login(self.staff_admin)
        res = self.client.get(reverse('dashboard:users_export_csv'))
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res['Content-Type'], 'text/csv')
        self.assertIn('attachment; filename="beacons_of_hope_users.csv"', res['Content-Disposition'])
        self.assertContains(res, 'mash_super')
        self.assertContains(res, 'member_john')

    def test_superuser_impersonation(self):
        """Superuser can impersonate user and exit impersonation."""
        self.client.force_login(self.super_admin)

        # Start impersonation
        imp_url = reverse('dashboard:users_impersonate', kwargs={'user_id': self.regular_user.id})
        res = self.client.get(imp_url, follow=True)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(self.client.session.get('impersonator_id'), self.super_admin.id)

        # Stop impersonation
        stop_url = reverse('stop_impersonating')
        res_stop = self.client.get(stop_url, follow=True)
        self.assertEqual(res_stop.status_code, 200)
        self.assertNotIn('impersonator_id', self.client.session)

    def test_home_settings_slides_and_sections_reorder_ajax(self):
        """SortableJS AJAX endpoints save new slide and section ordering."""
        self.client.force_login(self.staff_admin)

        # Reorder slides: reverse order [slide2, slide1]
        reorder_slides_url = reverse('dashboard:reorder_slides_ajax')
        res_slides = self.client.post(
            reorder_slides_url,
            data=json.dumps({'order': [self.slide2.id, self.slide1.id]}),
            content_type='application/json',
        )
        self.assertEqual(res_slides.status_code, 200)
        self.assertEqual(res_slides.json()['status'], 'success')

        self.slide2.refresh_from_db()
        self.slide1.refresh_from_db()
        self.assertEqual(self.slide2.order, 1)
        self.assertEqual(self.slide1.order, 2)

        # Toggle section visibility
        toggle_url = reverse('dashboard:toggle_home_section', kwargs={'section_id': self.sec1.id})
        res_toggle = self.client.get(toggle_url)
        self.assertEqual(res_toggle.status_code, 302)
        self.sec1.refresh_from_db()
        self.assertFalse(self.sec1.is_visible)

    def test_site_settings_singleton_update(self):
        """Super Admin can update SiteSettings; non-superuser without permission gets 403."""
        # Staff admin without explicit RolePermission.can_edit gets 403
        self.client.force_login(self.staff_admin)
        res_denied = self.client.post(reverse('dashboard:site_settings'), {'site_name': 'Blocked'})
        self.assertEqual(res_denied.status_code, 403)

        # Super Admin succeeds
        self.client.force_login(self.super_admin)
        post_data = {
            'site_name': 'Beacons of Hope Kisii Hub',
            'tagline': 'Lighting the Way for Every Family',
            'contact_email': 'hq@beaconsofhope.org',
            'contact_phone': '+254 711 999 888',
            'contact_address': 'Kisii Town',
            'max_image_upload_mb': 30,
            'max_video_upload_mb': 600,
            'allow_public_gallery_download': 'on',
        }
        res = self.client.post(reverse('dashboard:site_settings'), post_data)
        self.assertEqual(res.status_code, 302)

        setting = SiteSetting.get_solo()
        self.assertEqual(setting.site_name, 'Beacons of Hope Kisii Hub')
        self.assertEqual(setting.max_image_upload_mb, 30)
        self.assertTrue(setting.allow_public_gallery_download)

    def test_logo_fallback_and_upload_replace_remove(self):
        """Part 1: Logo component renders fallback when empty, and renders uploaded logo with cache-busting."""
        from io import BytesIO
        from PIL import Image
        from django.core.files.uploadedfile import SimpleUploadedFile

        setting = SiteSetting.get_solo()
        setting.logo_light = None
        setting.logo_dark = None
        setting.save()

        # 1. Fallback renders site name badge on public home, login, and dashboard
        res_home = self.client.get(reverse('home'))
        self.assertEqual(res_home.status_code, 200)
        self.assertContains(res_home, setting.site_name)

        self.client.force_login(self.super_admin)
        res_dash = self.client.get(reverse('dashboard:overview'))
        self.assertEqual(res_dash.status_code, 200)
        self.assertContains(res_dash, setting.site_name)

        # 2. Upload valid PNG logo via site_settings
        buf = BytesIO()
        Image.new('RGBA', (240, 80), (217, 119, 6, 255)).save(buf, format='PNG')
        png_file = SimpleUploadedFile('bohn_logo.png', buf.getvalue(), content_type='image/png')

        old_version = setting.logo_version
        res_upload = self.client.post(
            reverse('dashboard:site_settings'),
            {
                'site_name': 'Beacons of Hope',
                'primary_color': '#d97706',
                'secondary_color': '#059669',
                'logo_light': png_file,
            },
        )
        self.assertEqual(res_upload.status_code, 302)
        setting.refresh_from_db()
        self.assertTrue(bool(setting.logo_light))
        self.assertGreater(setting.logo_version, old_version)
        self.assertIn(f'?v={setting.logo_version}', setting.get_light_logo_url())

        # Verify uploaded logo URL appears in dashboard sidebar and public navbar
        res_dash2 = self.client.get(reverse('dashboard:overview'))
        self.assertContains(res_dash2, setting.get_light_logo_url())
        res_home2 = self.client.get(reverse('home'))
        self.assertContains(res_home2, setting.get_light_logo_url())

        # 3. Reject invalid file upload (.exe disguised as image)
        bad_file = SimpleUploadedFile('malware.exe', b'not-an-image', content_type='application/octet-stream')
        res_bad = self.client.post(
            reverse('dashboard:site_settings'),
            {'site_name': 'Beacons of Hope', 'logo_light': bad_file},
            follow=True,
        )
        self.assertEqual(res_bad.status_code, 200)
        self.assertContains(res_bad, 'Unsupported file type')

        # 4. Remove logo via remove_logo_light flag
        res_rem = self.client.post(
            reverse('dashboard:site_settings'),
            {'site_name': 'Beacons of Hope', 'remove_logo_light': '1'},
        )
        self.assertEqual(res_rem.status_code, 302)
        setting.refresh_from_db()
        self.assertFalse(bool(setting.logo_light))

    def test_superadmin_crud_trash_restore_and_permissions(self):
        """Part 2: Super Admin full CRUD, soft-delete to Trash, Restore, Permanent Delete, and RolePermission enforcement."""
        from decimal import Decimal
        from accounts.models import RolePermission
        from admissions.models import Cohort, TraineeApplication
        from donations.models import Donation
        from notifications.models import Notification
        from programs.models import Program
        from volunteers.models import VolunteerApplication, VolunteerOpportunity

        prog = Program.objects.create(title='Youth ICT', slug='youth-ict', summary='Tech track')
        cohort = Cohort.objects.create(name='2026 Intake', program=prog, start_date='2026-05-01', end_date='2026-08-01', capacity=25)
        opp = VolunteerOpportunity.objects.create(title='Mentor', slug='mentor', description='Help youth', location='Kisii')
        vol_app = VolunteerApplication.objects.create(
            opportunity=opp,
            full_name='Grace Moraa',
            email='grace@example.com',
            phone='+254712345678',
            skills_summary='Python',
            available_start_date='2026-06-01',
            available_end_date='2026-09-01',
        )
        trainee_app = TraineeApplication.objects.create(
            program=prog,
            cohort=cohort,
            full_name='Kevin Otieno',
            email='kevin@example.com',
            phone_whatsapp='+254722334455',
            age=21,
            gender='male',
            sub_county_ward='Kitutu Chache',
            education_background='secondary',
            motivation_statement='Learn coding',
        )
        donation = Donation.objects.create(
            donor_name='Alice Wanjiku',
            donor_email='alice@example.com',
            amount=Decimal('2500.00'),
            currency='KES',
            payment_method='mpesa',
            status='completed',
        )

        # 1. Non-superuser (staff_admin) cannot delete volunteer, trainee, or donation by default (403)
        self.client.force_login(self.staff_admin)
        self.assertEqual(
            self.client.post(reverse('dashboard:volunteer_app_delete', args=[vol_app.id])).status_code,
            403,
        )
        self.assertEqual(
            self.client.post(reverse('dashboard:trainee_app_delete', args=[trainee_app.id])).status_code,
            403,
        )
        self.assertEqual(
            self.client.post(reverse('dashboard:donation_delete', args=[donation.id])).status_code,
            403,
        )

        # 2. Super Admin can grant edit permission via RolePermission matrix
        self.client.force_login(self.super_admin)
        self.client.post(
            reverse('dashboard:role_permissions_update'),
            {
                'admin_can_create': 'on',
                'admin_can_edit': 'on',
                'admin_can_manage_people': 'on',
            },
        )
        rp = RolePermission.get_for_role(Profile.ROLE_ADMIN)
        self.assertTrue(rp.can_edit)
        self.assertTrue(rp.can_manage_people)

        # Now staff_admin can edit volunteer application
        self.client.force_login(self.staff_admin)
        res_edit_vol = self.client.post(
            reverse('dashboard:volunteer_app_edit', args=[vol_app.id]),
            {
                'full_name': 'Grace Moraa Updated',
                'email': 'grace@example.com',
                'phone': '+254712345678',
                'status': 'approved',
                'review_notes': 'Great mentor',
            },
        )
        self.assertEqual(res_edit_vol.status_code, 302)
        vol_app.refresh_from_db()
        self.assertEqual(vol_app.full_name, 'Grace Moraa Updated')

        # 3. Super Admin soft-deletes volunteer, trainee (via bulk), and donation to Trash
        self.client.force_login(self.super_admin)
        self.client.post(reverse('dashboard:volunteer_app_delete', args=[vol_app.id]))
        self.client.post(
            reverse('dashboard:trainee_bulk_delete'),
            {'selected_ids': [trainee_app.id]},
        )
        self.client.post(reverse('dashboard:donation_delete', args=[donation.id]))

        vol_app.refresh_from_db()
        trainee_app.refresh_from_db()
        donation.refresh_from_db()
        self.assertTrue(vol_app.is_deleted)
        self.assertTrue(trainee_app.is_deleted)
        self.assertTrue(donation.is_deleted)

        # Trash view lists all 3 archived records
        res_trash = self.client.get(reverse('dashboard:trash'))
        self.assertEqual(res_trash.status_code, 200)
        self.assertContains(res_trash, 'Grace Moraa Updated')
        self.assertContains(res_trash, 'Kevin Otieno')
        self.assertContains(res_trash, 'Alice Wanjiku')

        # Restore volunteer from Trash
        self.client.post(
            reverse('dashboard:trash'),
            {'action': 'restore', 'record_type': 'volunteer', 'record_id': vol_app.id},
        )
        vol_app.refresh_from_db()
        self.assertFalse(vol_app.is_deleted)

        # Permanent delete requires typing DELETE
        self.client.post(
            reverse('dashboard:trash'),
            {'action': 'permanent_delete', 'record_type': 'trainee', 'record_id': trainee_app.id, 'confirm_word': 'wrong'},
        )
        self.assertTrue(TraineeApplication.objects.filter(pk=trainee_app.id).exists())

        self.client.post(
            reverse('dashboard:trash'),
            {'action': 'permanent_delete', 'record_type': 'trainee', 'record_id': trainee_app.id, 'confirm_word': 'DELETE'},
        )
        self.assertFalse(TraineeApplication.objects.filter(pk=trainee_app.id).exists())

        # 4. Notifications management (single, selected, read, all)
        n1 = Notification.objects.create(title='Alert 1', message='Msg 1', is_read=True)
        n2 = Notification.objects.create(title='Alert 2', message='Msg 2', is_read=False)
        self.client.post(reverse('dashboard:notifications_manage'), {'action': 'delete_read'})
        self.assertFalse(Notification.objects.filter(pk=n1.id).exists())
        self.assertTrue(Notification.objects.filter(pk=n2.id).exists())
        self.client.post(reverse('dashboard:notifications_manage'), {'action': 'delete_all'})
        self.assertEqual(Notification.objects.count(), 0)

    def test_audit_log_purge_writes_undeletable_protected_record(self):
        """Part 2: Deleting audit logs creates an undeletable AUDIT_LOG_PURGED entry."""
        self.client.force_login(self.super_admin)
        log1 = AuditLog.log('TEST_EVENT_1', actor=self.super_admin, details='First event')
        log2 = AuditLog.log('TEST_EVENT_2', actor=self.super_admin, details='Second event')

        res = self.client.post(
            reverse('dashboard:audit_manage'),
            {'action': 'delete_selected', 'selected_ids': [log1.id, log2.id]},
        )
        self.assertEqual(res.status_code, 302)
        self.assertFalse(AuditLog.objects.filter(pk__in=[log1.id, log2.id]).exists())

        purge_log = AuditLog.objects.filter(action='AUDIT_LOG_PURGED', is_protected=True).first()
        self.assertIsNotNone(purge_log)

        # Attempting to delete the protected AUDIT_LOG_PURGED entry raises ValueError
        with self.assertRaises(ValueError):
            purge_log.delete()

        # Attempting to delete it via the dashboard endpoint leaves it intact
        self.client.post(
            reverse('dashboard:audit_manage'),
            {'action': 'delete_single', 'log_id': purge_log.id},
        )
        self.assertTrue(AuditLog.objects.filter(pk=purge_log.id).exists())

    def test_last_superadmin_and_self_delete_protection(self):
        """Part 2: Cannot delete or demote the last Super Admin or one's own account."""
        self.client.force_login(self.super_admin)
        res_self = self.client.post(
            reverse('dashboard:users'),
            {'action': 'delete', 'user_id': self.super_admin.id},
        )
        self.assertEqual(res_self.status_code, 302)
        self.assertTrue(User.objects.filter(pk=self.super_admin.id).exists())

        res_demote = self.client.post(
            reverse('dashboard:users'),
            {'action': 'change_role', 'user_id': self.super_admin.id, 'new_role': Profile.ROLE_USER},
        )
        self.assertEqual(res_demote.status_code, 302)
        self.super_admin.refresh_from_db()
        self.assertTrue(self.super_admin.is_superuser)

    def test_rich_text_sanitizer_and_guided_story_publishing(self):
        """Part 3: Plain-English sanitizer strips scripts, unescapes raw <p>/<strong> tags, and renders clean HTML."""
        from core.models import Story
        from core.sanitizer import sanitize_rich_text

        # 1. Double-escaped raw tags (&lt;p&gt; / &lt;strong&gt;) are unescaped into real formatting
        raw_escaped = '&lt;p&gt;Empowering &lt;strong&gt;Kisii youth&lt;/strong&gt; today.&lt;/p&gt;<script>alert(1)</script>'
        cleaned = sanitize_rich_text(raw_escaped)
        self.assertIn('<p>Empowering <strong>Kisii youth</strong> today.</p>', cleaned)
        self.assertNotIn('<script>', cleaned)
        self.assertNotIn('&lt;p&gt;', cleaned)

        # 2. Guided Story creation via dashboard:story_save
        self.client.force_login(self.super_admin)
        res_create = self.client.post(
            reverse('dashboard:story_save'),
            {
                'title': 'From Unemployed to Software Developer',
                'summary': 'How digital skills transformed Brian in Kisii.',
                'before_situation': 'Brian struggled to find steady work after high school.',
                'after_outcome': 'Brian now builds web apps for local businesses.',
                'content': '&lt;p&gt;Brian joined our &lt;strong&gt;Digital Skills&lt;/strong&gt; cohort.&lt;/p&gt;',
                'location': 'Kisii Town',
                'consent_given': 'on',
                'consent_name': 'Brian O.',
                'status': 'published',
            },
        )
        self.assertEqual(res_create.status_code, 302)
        story = Story.objects.get(title='From Unemployed to Software Developer')
        self.assertEqual(story.status, 'published')
        self.assertTrue(story.consent_given)

        # 3. Public story detail page renders formatted HTML without literal <p> or &lt;p&gt; text
        self.client.logout()
        res_public = self.client.get(reverse('story_detail', kwargs={'slug': story.slug}))
        self.assertEqual(res_public.status_code, 200)
        self.assertContains(res_public, '<strong>Digital Skills</strong>', html=False)
        self.assertNotContains(res_public, '&lt;p&gt;')
        self.assertNotContains(res_public, '&lt;strong&gt;')
        self.assertContains(res_public, 'Brian struggled to find steady work')
        self.assertContains(res_public, 'Brian now builds web apps')

    def test_all_dashboard_pages_render_200_for_superadmin(self):
        """Part 4 QA: Click through every dashboard page as Super Admin and confirm 200 OK & logo presence."""
        self.client.force_login(self.super_admin)
        pages = [
            'dashboard:overview',
            'dashboard:users',
            'dashboard:programs',
            'dashboard:admissions',
            'dashboard:volunteers',
            'dashboard:donations',
            'dashboard:integrations',
            'dashboard:partnerships',
            'dashboard:site_settings',
            'dashboard:home_settings',
            'dashboard:content',
            'dashboard:gallery',
            'dashboard:mailer',
            'dashboard:notifications',
            'dashboard:audit',
            'dashboard:trash',
            'dashboard:backups',
        ]
        for page_name in pages:
            res = self.client.get(reverse(page_name))
            self.assertEqual(res.status_code, 200, f'Failed to render {page_name}')
            self.assertContains(res, 'bohn-logo-link')



    def test_database_backup_export_superuser_only(self):
        """Only superusers can trigger full database JSON snapshot downloads."""
        # Staff admin cannot export
        self.client.force_login(self.staff_admin)
        res_staff = self.client.post(reverse('dashboard:backups'), {'action': 'export_db'})
        self.assertEqual(res_staff.status_code, 403)

        # Superuser can export
        self.client.force_login(self.super_admin)
        res_super = self.client.post(reverse('dashboard:backups'), {'action': 'export_db'})
        self.assertEqual(res_super.status_code, 200)
        self.assertEqual(res_super['Content-Type'], 'application/json')
        self.assertIn('attachment; filename="beacons_db_backup_', res_super['Content-Disposition'])

    def test_program_creation_appears_on_public_pages_and_unpublish_hides_it(self):
        """
        Fix 1 & Fix 2:
        - Add Program form renders all 5 sections, scrollable modal container, and sticky Save action bar.
        - Creating a program in the dashboard publishes it immediately to `/programs/` and `/`.
        - Unpublishing (`is_active=False`) removes it from both public pages.
        """
        self.client.force_login(self.super_admin)

        # 1. Verify Add Program modal form sections & sticky save button are rendered
        res_form = self.client.get(reverse('dashboard:programs'))
        self.assertEqual(res_form.status_code, 200)
        self.assertContains(res_form, '1. Basic Info')
        self.assertContains(res_form, '2. Description &amp; Curriculum')
        self.assertContains(res_form, '3. Image &amp; Visual Theme')
        self.assertContains(res_form, '4. Schedule, Location &amp; Outcomes')
        self.assertContains(res_form, '5. Publishing &amp; Website Visibility')
        self.assertContains(res_form, 'Save &amp; Publish Program')

        # 2. Create a new program via dashboard flow
        res_create = self.client.post(
            reverse('dashboard:programs'),
            {
                'action': 'create',
                '_publishing_controls_present': '1',
                'title': 'Solar Drip Irrigation Academy',
                'track': 'agriculture',
                'tagline': 'Smart solar-powered farming for rural Kisii youth',
                'summary': '<p>Hands-on training in solar water pumps and drip irrigation systems.</p>',
                'curriculum_pathways': 'Week 1: Solar PV sizing\nWeek 2: Drip line installation',
                'objectives': 'Reduce crop loss during dry seasons',
                'outcomes_achieved': '90% higher vegetable yields',
                'location': 'Kisii Smart Farm Campus',
                'duration': '8 Weeks Intensive',
                'placement_rate': '85% Agribusiness Launch',
                'tuition_status': '100% Subsidized',
                'icon_name': 'sprout',
                'badge_color': 'emerald',
                'is_active': 'on',
                'show_on_home': 'on',
                'order': '1',
            },
            follow=True,
        )
        self.assertEqual(res_create.status_code, 200)
        self.assertContains(res_create, 'saved and now live on the website')
        self.assertContains(res_create, 'View on website')

        from programs.models import Program
        prog = Program.objects.get(title='Solar Drip Irrigation Academy')
        self.assertTrue(prog.is_active)
        self.assertTrue(prog.show_on_home)

        # 3. Verify public visibility on /programs/, /, and detail page as anonymous visitor
        self.client.logout()
        res_list = self.client.get(reverse('programs:list'))
        self.assertEqual(res_list.status_code, 200)
        self.assertContains(res_list, 'Solar Drip Irrigation Academy')

        res_home = self.client.get(reverse('home'))
        self.assertEqual(res_home.status_code, 200)
        self.assertContains(res_home, 'Solar Drip Irrigation Academy')

        res_detail = self.client.get(prog.get_absolute_url())
        self.assertEqual(res_detail.status_code, 200)
        self.assertContains(res_detail, 'Solar Drip Irrigation Academy')

        # 4. Unpublish the program and verify it disappears from public pages
        self.client.force_login(self.super_admin)
        self.client.post(reverse('dashboard:program_toggle', args=[prog.id]))
        prog.refresh_from_db()
        self.assertFalse(prog.is_active)

        self.client.logout()
        res_list_after = self.client.get(reverse('programs:list'))
        self.assertNotContains(res_list_after, 'Solar Drip Irrigation Academy')
        res_home_after = self.client.get(reverse('home'))
        self.assertNotContains(res_home_after, 'Solar Drip Irrigation Academy')

    def test_partnerships_and_proposals_superadmin_crud_trash_and_permissions(self):
        """
        Fix 3:
        - Staff user without permission receives 403 when attempting to edit or delete a proposal or partner org.
        - Super Admin can view detail page, edit all proposal fields & status workflow, soft-delete to Trash,
          restore from Trash, bulk-delete, and permanently delete with confirmation word DELETE.
        """
        from partnerships.models import PartnerOrganization, PartnershipProposal

        proposal = PartnershipProposal.objects.create(
            organization_name='Kisii Tech Foundation',
            contact_person='Dr. Moraa Nyaboke',
            email='moraa@kisiitech.org',
            phone='+254712345678',
            website='https://kisiitech.org',
            org_type=PartnershipProposal.ORG_NGO,
            support_type=PartnershipProposal.SUPPORT_EQUIPMENT,
            proposal_details='Donating 30 refurbished laptops for the Youth Digital Skills lab.',
        )
        partner_org = PartnerOrganization.objects.create(
            name='Nyanza Green Energy Corp',
            tier=PartnerOrganization.TIER_TECH,
            website_url='https://nyanzagreen.co.ke',
            description='Solar micro-grid partner for smart agriculture.',
        )

        # 1. Staff admin without can_manage_partnerships gets 403 on edit and delete
        self.client.force_login(self.staff_admin)
        res_staff_edit = self.client.post(
            reverse('dashboard:partnership_edit', args=[proposal.id]),
            {'organization_name': 'Hacked Name', 'status': 'accepted'},
        )
        self.assertEqual(res_staff_edit.status_code, 403)

        res_staff_del = self.client.post(reverse('dashboard:partnership_delete', args=[proposal.id]))
        self.assertEqual(res_staff_del.status_code, 403)

        res_staff_org_edit = self.client.post(
            reverse('dashboard:partner_edit', args=[partner_org.id]),
            {'name': 'Unauthorized Rename'},
        )
        self.assertEqual(res_staff_org_edit.status_code, 403)

        # 2. Super Admin can view detail page, edit proposal status & details, and edit partner org
        self.client.force_login(self.super_admin)
        res_detail = self.client.get(reverse('dashboard:partnership_detail', args=[proposal.id]))
        self.assertEqual(res_detail.status_code, 200)
        self.assertContains(res_detail, 'Kisii Tech Foundation')
        self.assertContains(res_detail, 'Donating 30 refurbished laptops')

        res_edit = self.client.post(
            reverse('dashboard:partnership_edit', args=[proposal.id]),
            {
                'organization_name': 'Kisii Tech & Innovation Foundation',
                'contact_person': 'Dr. Moraa Nyaboke',
                'email': 'moraa@kisiitech.org',
                'phone': '+254799887766',
                'website': 'https://kisiitech.org',
                'org_type': PartnershipProposal.ORG_NGO,
                'support_type': PartnershipProposal.SUPPORT_EQUIPMENT,
                'proposal_details': 'Donating 40 laptops and 2 solar inverters.',
                'status': PartnershipProposal.STATUS_ACCEPTED,
                'admin_notes': 'Approved by Board; delivery scheduled for Monday.',
            },
        )
        self.assertEqual(res_edit.status_code, 302)
        proposal.refresh_from_db()
        self.assertEqual(proposal.organization_name, 'Kisii Tech & Innovation Foundation')
        self.assertEqual(proposal.status, PartnershipProposal.STATUS_ACCEPTED)
        self.assertEqual(proposal.admin_notes, 'Approved by Board; delivery scheduled for Monday.')

        # 3. Super Admin soft-deletes proposal to Trash, restores it, then permanently deletes it
        res_del = self.client.post(reverse('dashboard:partnership_delete', args=[proposal.id]))
        self.assertEqual(res_del.status_code, 302)
        proposal.refresh_from_db()
        self.assertTrue(proposal.is_deleted)

        # Restore from Trash
        res_restore = self.client.post(
            reverse('dashboard:trash'),
            {'action': 'restore', 'item_type': 'proposal', 'item_id': proposal.id},
        )
        self.assertEqual(res_restore.status_code, 302)
        proposal.refresh_from_db()
        self.assertFalse(proposal.is_deleted)

        # Bulk delete to Trash and permanently delete with confirmation word DELETE
        res_bulk = self.client.post(
            reverse('dashboard:partnership_bulk_action'),
            {'bulk_action': 'bulk_delete', 'selected_proposals': [proposal.id]},
        )
        self.assertEqual(res_bulk.status_code, 302)
        proposal.refresh_from_db()
        self.assertTrue(proposal.is_deleted)

        res_perm = self.client.post(
            reverse('dashboard:trash'),
            {
                'action': 'permanent_delete',
                'item_type': 'proposal',
                'item_id': proposal.id,
                'confirm_word': 'DELETE',
            },
        )
        self.assertEqual(res_perm.status_code, 302)
        self.assertFalse(PartnershipProposal.objects.filter(pk=proposal.id).exists())




class TypedFieldsAndCategoriesManagerTests(TestCase):
    def setUp(self):
        self.super_admin = User.objects.create_superuser(
            username='cat_super',
            email='catsuper@beaconsofhope.org',
            password='SuperPassword123!',
        )
        self.super_admin.profile.status = Profile.STATUS_APPROVED
        self.super_admin.profile.role = Profile.ROLE_SUPER_ADMIN
        self.super_admin.profile.save()

        self.staff_admin = User.objects.create_user(
            username='cat_admin',
            email='catadmin@beaconsofhope.org',
            password='AdminPassword123!',
            is_staff=True,
        )
        self.staff_admin.profile.status = Profile.STATUS_APPROVED
        self.staff_admin.profile.role = Profile.ROLE_ADMIN
        self.staff_admin.profile.save()

        self.regular_user = User.objects.create_user(
            username='cat_member',
            email='catmember@example.com',
            password='UserPassword123!',
        )
        self.regular_user.profile.status = Profile.STATUS_APPROVED
        self.regular_user.profile.role = Profile.ROLE_USER
        self.regular_user.profile.save()

    def test_normalization_deduplication_and_sanitization(self):
        from core.models import TypedOption
        from core.taxonomy import normalize_typed_value
        from django.core.exceptions import ValidationError

        # 1. Case & spacing variants become a single category
        v1 = normalize_typed_value(TypedOption.SCOPE_PROGRAM_TRACK, 'ICT')
        v2 = normalize_typed_value(TypedOption.SCOPE_PROGRAM_TRACK, 'ict')
        v3 = normalize_typed_value(TypedOption.SCOPE_PROGRAM_TRACK, '  Ict  ')
        self.assertEqual(v1, 'ICT')
        self.assertEqual(v2, 'ICT')
        self.assertEqual(v3, 'ICT')
        self.assertEqual(
            TypedOption.objects.filter(scope=TypedOption.SCOPE_PROGRAM_TRACK, name__iexact='ICT').count(),
            1,
        )

        # 2. Repeated internal spaces collapse
        v4 = normalize_typed_value(TypedOption.SCOPE_OPPORTUNITY_CATEGORY, '   Solar   Clean   Energy  ')
        self.assertEqual(v4, 'Solar Clean Energy')

        # 3. HTML / script injection blocked
        with self.assertRaises(ValidationError):
            normalize_typed_value(TypedOption.SCOPE_PARTNERSHIP_SUPPORT, '<script>alert(1)</script>')
        with self.assertRaises(ValidationError):
            normalize_typed_value(TypedOption.SCOPE_PROGRAM_TRACK, '<b>ICT</b>')

        # 4. Required & max length validation
        with self.assertRaises(ValidationError):
            normalize_typed_value(TypedOption.SCOPE_PROGRAM_TRACK, '   ')
        with self.assertRaises(ValidationError):
            normalize_typed_value(TypedOption.SCOPE_PROGRAM_TRACK, 'X' * 101)

    def test_typed_fields_end_to_end_and_public_filtering(self):
        from core.models import TypedOption
        from partnerships.models import PartnershipProposal
        from programs.models import Program
        from volunteers.models import VolunteerOpportunity

        # 1. Admin creates a Program with a brand-new typed track
        self.client.force_login(self.staff_admin)
        prog_res = self.client.post(reverse('dashboard:programs'), {
            'action': 'create',
            'title': 'Solar Tailoring Cooperative',
            'track': '  fashion  &   tailoring  ',
            'summary': 'Apparel and solar workshop training in Kisii.',
            'is_active': 'on',
            'show_on_home': 'on',
            'order': 1,
            '_publishing_controls_present': '1',
        })
        self.assertEqual(prog_res.status_code, 302)
        prog = Program.objects.get(title='Solar Tailoring Cooperative')
        self.assertEqual(prog.track, 'Fashion & Tailoring')
        self.assertTrue(
            TypedOption.objects.filter(scope=TypedOption.SCOPE_PROGRAM_TRACK, name='Fashion & Tailoring').exists()
        )

        # Create second program in different track
        Program.objects.create(title='Data Lab', track='ICT', summary='Coding', is_active=True)

        # Filter by new typed track on public page
        pub_prog_res = self.client.get(reverse('programs:list') + '?track=fashion-tailoring')
        self.assertEqual(pub_prog_res.status_code, 200)
        self.assertContains(pub_prog_res, 'Solar Tailoring Cooperative')
        self.assertNotContains(pub_prog_res, 'Data Lab')

        # 2. Admin posts a Volunteer Opportunity with a brand-new typed category
        opp_res = self.client.post(reverse('dashboard:volunteers'), {
            'action': 'create_opportunity',
            'title': 'Community Nurse Mentor',
            'category': '  maternal   health  ',
            'description': 'Support young mothers with maternal clinic workshops.',
            'location': 'Kisii Central',
            'time_commitment': '6 hrs / week',
            'is_active': 'on',
            '_publishing_controls_present': '1',
        })
        self.assertEqual(opp_res.status_code, 302)
        opp = VolunteerOpportunity.objects.get(title='Community Nurse Mentor')
        self.assertEqual(opp.category, 'Maternal Health')
        self.assertTrue(opp.is_active)

        # Public opportunities list & filter shows it
        pub_vol_res = self.client.get(reverse('volunteers:list') + '?category=maternal-health')
        self.assertEqual(pub_vol_res.status_code, 200)
        self.assertContains(pub_vol_res, 'Community Nurse Mentor')

        # 3. Visitor fills partnership form with a custom Support / Collaboration Type
        self.client.logout()
        prop_res = self.client.post(reverse('partnerships:list'), {
            'organization_name': 'Kisii Builders Guild',
            'contact_person': 'Esther Bosibori',
            'email': 'esther@builders.co.ke',
            'org_type': PartnershipProposal.ORG_CORP,
            'support_type': '   In-Kind   Toolkits   &   Apprenticeships  ',
            'proposal_details': 'Providing carpentry tools and weekend mentors.',
        })
        self.assertEqual(prop_res.status_code, 302)
        prop = PartnershipProposal.objects.get(organization_name='Kisii Builders Guild')
        self.assertEqual(prop.support_type, 'In-Kind Toolkits & Apprenticeships')

    def test_categories_management_rename_merge_and_superadmin_delete(self):
        from core.models import TypedOption
        from programs.models import Program

        opt_a = TypedOption.objects.create(scope=TypedOption.SCOPE_PROGRAM_TRACK, name='Web Coding')
        opt_b = TypedOption.objects.create(scope=TypedOption.SCOPE_PROGRAM_TRACK, name='Software Craft')
        opt_unused = TypedOption.objects.create(scope=TypedOption.SCOPE_PROGRAM_TRACK, name='Temporary Track')
        p1 = Program.objects.create(title='Bootcamp 1', track='Web Coding', summary='S1')

        url = reverse('dashboard:categories_manage')

        # Regular user -> 403
        self.client.force_login(self.regular_user)
        self.assertEqual(self.client.get(url).status_code, 403)

        # Admin WITH can_manage_categories=True (default) can view, rename, merge & soft-delete unused
        self.client.force_login(self.staff_admin)
        self.assertEqual(self.client.get(url).status_code, 200)

        # Admin renames 'Web Coding' -> 'Full Stack Web' -> cascades to Program
        rename_res = self.client.post(url, {
            'action': 'rename',
            'option_id': opt_a.id,
            'new_name': 'Full Stack Web',
        })
        self.assertEqual(rename_res.status_code, 302)
        p1.refresh_from_db()
        self.assertEqual(p1.track, 'Full Stack Web')

        # Admin merges 'Full Stack Web' -> 'Software Craft' -> cascades & retires opt_a to Trash
        merge_res = self.client.post(url, {
            'action': 'merge',
            'source_id': opt_a.id,
            'target_id': opt_b.id,
        })
        self.assertEqual(merge_res.status_code, 302)
        p1.refresh_from_db()
        self.assertEqual(p1.track, 'Software Craft')
        opt_a.refresh_from_db()
        self.assertTrue(opt_a.is_deleted)
        self.assertFalse(TypedOption.objects.filter(pk=opt_a.id, is_deleted=False).exists())

        # Admin soft-deletes unused option to Trash
        staff_del_res = self.client.post(url, {'action': 'delete', 'option_id': opt_unused.id})
        self.assertEqual(staff_del_res.status_code, 302)
        opt_unused.refresh_from_db()
        self.assertTrue(opt_unused.is_deleted)

        # Super Admin cannot delete option still in use
        self.client.force_login(self.super_admin)
        blocked_del = self.client.post(url, {'action': 'delete', 'option_id': opt_b.id})
        self.assertEqual(blocked_del.status_code, 302)
        opt_b.refresh_from_db()
        self.assertFalse(opt_b.is_deleted)

        # Super Admin restores opt_unused from Trash Center
        rest_res = self.client.post(reverse('dashboard:trash'), {
            'action': 'restore',
            'item_type': 'typed_option',
            'item_id': opt_unused.id,
        })
        self.assertEqual(rest_res.status_code, 302)
        opt_unused.refresh_from_db()
        self.assertFalse(opt_unused.is_deleted)

        # Super Admin revokes can_manage_categories -> Admin now gets HTTP 403
        admin_perms = RolePermission.get_for_role(Profile.ROLE_ADMIN)
        admin_perms.can_manage_categories = False
        admin_perms.save()
        self.client.force_login(self.staff_admin)
        self.assertEqual(self.client.get(url).status_code, 403)
        self.assertEqual(self.client.post(url, {'action': 'delete', 'option_id': opt_unused.id}).status_code, 403)


@override_settings(
    PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'],
    EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
)
class MasterPromptParts1To5Tests(TestCase):
    """
    Comprehensive test suite for Parts 1–5:
    1. Pathway page query count (assertNumQueries with 5,000 users & 200 cohorts) and sub-1s timing
    2. New cohort immediate visibility, open/closing_soon/full/closed/draft behavior, pathway filtering & cache refresh
    3. Volunteer & Mentor application submission, invitation email dispatch, 7-day single-use token, expiry & duplicate email
    4. Smart user placement (place_user) on approval, idempotency, dual mentor+volunteer, type changes, deactivation & backfill
    5. Permissions enforcement (non-admins blocked from approving or placing users)
    """

    def setUp(self):
        self.super_admin = User.objects.create_superuser(
            username='mp_super',
            email='mpsuper@beaconsofhope.org',
            password='Password123!',
        )
        self.super_admin.profile.role = Profile.ROLE_SUPER_ADMIN
        self.super_admin.profile.status = Profile.STATUS_APPROVED
        self.super_admin.profile.save()

        self.regular_user = User.objects.create_user(
            username='mp_regular',
            email='mpregular@example.com',
            password='Password123!',
        )
        self.regular_user.profile.role = Profile.ROLE_USER
        self.regular_user.profile.status = Profile.STATUS_APPROVED
        self.regular_user.profile.save()

    def test_part1_add_pathway_constant_queries_and_sub_second_with_5000_users_200_cohorts(self):
        import time
        from admissions.models import Cohort
        from programs.models import Program

        prog = Program.objects.create(
            title='Baseline Pathway',
            track='Digital Skills',
            summary='Summary',
            is_active=True,
        )

        # Seed 5,000 users and 200 cohorts
        users = [
            User(
                username=f'scale_u_{i}',
                email=f'scale_{i}@example.invalid',
                first_name='Scale',
                last_name=str(i),
            )
            for i in range(5000)
        ]
        User.objects.bulk_create(users, batch_size=1000)
        cohorts = [
            Cohort(
                program=prog,
                name=f'Scale Cohort {i}',
                slug=f'scale-cohort-{i}',
                start_date='2026-07-01',
                end_date='2026-09-30',
                capacity=30,
                status=Cohort.STATUS_OPEN,
                is_active=True,
            )
            for i in range(200)
        ]
        Cohort.objects.bulk_create(cohorts, batch_size=200)

        self.client.force_login(self.super_admin)
        # Warm initial session activity timestamp
        self.client.get(reverse('dashboard:programs'))

        # 1. GET /dashboard/programs/?add=1 must run in constant 7 queries and < 1.0s even with 5,000 users & 200 cohorts
        t0 = time.perf_counter()
        with self.assertNumQueries(7):
            get_res = self.client.get(reverse('dashboard:programs') + '?add=1')
        get_ms = (time.perf_counter() - t0) * 1000.0
        self.assertEqual(get_res.status_code, 200)
        self.assertLess(get_ms, 1000.0)

        # 2. POST /dashboard/programs/ (save) must complete in < 1.0s and constant queries
        t1 = time.perf_counter()
        post_res = self.client.post(
            reverse('dashboard:programs'),
            {
                'action': 'create',
                '_publishing_controls_present': '1',
                'title': 'Fast Solar Pathway',
                'track': 'Solar Engineering',
                'tagline': 'Clean energy track',
                'summary': '<p>Learn solar installation.</p>',
                'is_active': 'on',
                'show_on_home': 'on',
                'order': '1',
            },
        )
        post_ms = (time.perf_counter() - t1) * 1000.0
        self.assertEqual(post_res.status_code, 302)
        self.assertLess(post_ms, 1000.0)
        self.assertTrue(Program.objects.filter(title='Fast Solar Pathway', is_active=True).exists())

    def test_part2_new_cohort_immediate_visibility_and_open_closed_full_draft_states(self):
        from datetime import timedelta
        from django.utils import timezone
        from admissions.models import Cohort, TraineeApplication
        from programs.models import Program

        prog_ict = Program.objects.create(title='ICT Pathway', track='ICT', summary='Coding', is_active=True)
        prog_agri = Program.objects.create(title='Agri Pathway', track='Agriculture', summary='Farming', is_active=True)

        self.client.force_login(self.super_admin)

        # 1. Admin creates a new cohort in the dashboard (without restarting server)
        create_res = self.client.post(
            reverse('dashboard:admissions'),
            {
                'action': 'create_cohort',
                '_cohort_visibility_controls_present': '1',
                'program': prog_ict.id,
                'name': 'Cohort 10 — Autumn 2026',
                'start_date': '2026-09-01',
                'end_date': '2026-11-30',
                'capacity': 25,
                'status': Cohort.STATUS_OPEN,
                'is_active': 'on',
            },
        )
        self.assertEqual(create_res.status_code, 302)
        new_cohort = Cohort.objects.get(name='Cohort 10 — Autumn 2026')
        self.assertTrue(new_cohort.is_active)
        self.assertTrue(new_cohort.is_open_for_applications)

        # 2. Immediately visible on /admissions/apply/ for both visitor and logged-in user
        apply_res = self.client.get(reverse('admissions:apply'))
        self.assertEqual(apply_res.status_code, 200)
        self.assertContains(apply_res, 'Cohort 10 — Autumn 2026')
        self.assertContains(apply_res, 'Open')

        # 3. Create Closed, Full, Closing soon, and Draft cohorts
        today = timezone.localdate()
        closing_soon_cohort = Cohort.objects.create(
            program=prog_ict,
            name='Closing Soon Cohort',
            start_date=today + timedelta(days=10),
            end_date=today + timedelta(days=90),
            application_deadline=today + timedelta(days=5),
            capacity=20,
            status=Cohort.STATUS_OPEN,
            is_active=True,
        )
        full_cohort = Cohort.objects.create(
            program=prog_ict,
            name='Full Capacity Cohort',
            start_date=today + timedelta(days=15),
            end_date=today + timedelta(days=95),
            capacity=1,
            enrolled_count=1,
            status=Cohort.STATUS_OPEN,
            is_active=True,
        )
        closed_cohort = Cohort.objects.create(
            program=prog_agri,
            name='Closed Cohort',
            start_date=today + timedelta(days=20),
            end_date=today + timedelta(days=100),
            status=Cohort.STATUS_CLOSED,
            is_active=True,
        )
        draft_cohort = Cohort.objects.create(
            program=prog_agri,
            name='Secret Draft Cohort',
            start_date=today + timedelta(days=30),
            end_date=today + timedelta(days=110),
            status=Cohort.STATUS_DRAFT,
            is_active=True,
        )

        self.assertEqual(closing_soon_cohort.public_status_label, 'Closing soon')
        self.assertEqual(full_cohort.public_status_label, 'Full')
        self.assertEqual(closed_cohort.public_status_label, 'Closed')
        self.assertEqual(draft_cohort.public_status_label, 'Draft')

        apply_res2 = self.client.get(reverse('admissions:apply'))
        self.assertContains(apply_res2, 'Closing Soon Cohort')
        self.assertContains(apply_res2, 'Closing soon')
        self.assertContains(apply_res2, 'Full Capacity Cohort')
        self.assertContains(apply_res2, 'Closed Cohort')
        self.assertNotContains(apply_res2, 'Secret Draft Cohort')

        # 4. Submitting an application to a Full or Closed cohort is rejected with a clear message
        bad_full = self.client.post(
            reverse('admissions:apply'),
            {
                'full_name': 'Test Applicant',
                'phone_whatsapp': '0712345678',
                'age': 20,
                'gender': 'female',
                'sub_county_ward': 'Bonchari',
                'guardian_name_contact': 'Mary 0700111222',
                'program': prog_ict.id,
                'cohort': full_cohort.id,
                'education_background': 'KCSE',
                'motivation_statement': 'Learn coding',
            },
        )
        self.assertEqual(bad_full.status_code, 200)
        self.assertContains(bad_full, 'Full')
        self.assertFalse(TraineeApplication.objects.filter(full_name='Test Applicant').exists())

    def test_part3_volunteer_and_mentor_invite_flow_expiry_single_use_and_duplicate_email(self):
        from datetime import timedelta
        from django.core import mail
        from django.utils import timezone
        from volunteers.models import VolunteerApplication

        mail.outbox.clear()

        # 1. Submit Volunteer application -> creates record, issues token, sends invitation email
        vol_res = self.client.post(
            reverse('volunteers:apply'),
            {
                'application_role': 'volunteer',
                'full_name': 'Alice Moraa',
                'email': 'alice.vol@example.com',
                'phone': '+254711222333',
                'country_of_origin': 'Kenya',
                'applicant_type': 'local',
                'area_of_interest': 'Community Welfare',
                'skills_summary': 'Youth community mobilization',
                'available_start_date': '2026-12-01',
                'available_end_date': '2027-02-28',
            },
        )
        self.assertEqual(vol_res.status_code, 302)
        vol_app = VolunteerApplication.objects.get(email='alice.vol@example.com')
        self.assertEqual(vol_app.application_role, VolunteerApplication.ROLE_VOLUNTEER)
        self.assertIsNotNone(vol_app.invitation_token)
        self.assertEqual(vol_app.invitation_email_status, 'sent')
        self.assertTrue( any('alice.vol@example.com' in m.to for m in mail.outbox) )
        invite_email = [m for m in mail.outbox if 'alice.vol@example.com' in m.to][-1]
        self.assertIn(vol_app.invitation_token, invite_email.body)
        self.assertIn(vol_app.reference_no, invite_email.subject)

        # 2. Submit Mentor application -> sends Mentor invitation email
        mnt_res = self.client.post(
            reverse('volunteers:apply'),
            {
                'application_role': 'mentor',
                'full_name': 'Dr. Peter Nyabuto',
                'email': 'peter.mentor@example.com',
                'phone': '+254722333444',
                'country_of_origin': 'Kenya',
                'applicant_type': 'mentor',
                'area_of_interest': 'ICT & Software Engineering',
                'skills_summary': '12 years principal software architect',
                'available_start_date': '2026-12-01',
                'available_end_date': '2027-06-01',
            },
        )
        self.assertEqual(mnt_res.status_code, 302)
        mnt_app = VolunteerApplication.objects.get(email='peter.mentor@example.com')
        self.assertTrue(mnt_app.is_mentor_application)
        self.assertTrue(mnt_app.reference_no.startswith('MNT-'))
        self.assertIsNotNone(mnt_app.invitation_token)

        # 3. Follow Volunteer invite link -> name & email locked, creates Pending account
        invite_url = reverse('accounts:volunteer_invite_signup', kwargs={'token': vol_app.invitation_token})
        get_inv = self.client.get(invite_url)
        self.assertEqual(get_inv.status_code, 200)
        self.assertContains(get_inv, 'Alice Moraa')
        self.assertContains(get_inv, 'alice.vol@example.com')

        post_inv = self.client.post(
            invite_url,
            {
                'username': 'alicemoraa',
                'phone': '+254711222333',
                'password': 'StrongPassword#2026',
                'password_confirm': 'StrongPassword#2026',
            },
        )
        self.assertEqual(post_inv.status_code, 302)
        alice_user = User.objects.get(username='alicemoraa')
        self.assertEqual(alice_user.email, 'alice.vol@example.com')
        self.assertEqual(alice_user.profile.status, Profile.STATUS_PENDING)
        self.assertEqual(alice_user.profile.user_type, Profile.TYPE_VOLUNTEER)
        vol_app.refresh_from_db()
        self.assertEqual(vol_app.user, alice_user)
        self.assertIsNotNone(vol_app.invitation_used_at)

        # 4. Single-use enforcement: reusing the same token shows friendly used message
        reuse_res = self.client.get(invite_url)
        self.assertEqual(reuse_res.status_code, 400)
        self.assertContains(reuse_res, 'This Invitation Link Has Already Been Used', status_code=400)

        # 5. Expiry enforcement: expired token shows friendly expired message + Request New Link works
        mnt_app.invitation_expires_at = timezone.now() - timedelta(hours=1)
        mnt_app.save(update_fields=['invitation_expires_at'])
        exp_url = reverse('accounts:volunteer_invite_signup', kwargs={'token': mnt_app.invitation_token})
        exp_res = self.client.get(exp_url)
        self.assertEqual(exp_res.status_code, 400)
        self.assertContains(exp_res, 'This Invitation Link Has Expired', status_code=400)

        old_token = mnt_app.invitation_token
        req_new_res = self.client.post(
            reverse('accounts:request_new_invite'),
            {'email_or_ref': 'peter.mentor@example.com'},
        )
        self.assertEqual(req_new_res.status_code, 302)
        mnt_app.refresh_from_db()
        self.assertNotEqual(mnt_app.invitation_token, old_token)
        self.assertTrue(mnt_app.is_invitation_valid)

        # 6. Duplicate email handling: applying with an existing user's email links to existing user without duplicating
        dup_res = self.client.post(
            reverse('volunteers:apply'),
            {
                'application_role': 'mentor',
                'full_name': 'Alice Moraa',
                'email': 'alice.vol@example.com',
                'phone': '+254711222333',
                'country_of_origin': 'Kenya',
                'applicant_type': 'mentor',
                'area_of_interest': 'Peer Mentorship',
                'skills_summary': 'Also mentoring new volunteers',
                'available_start_date': '2026-12-01',
                'available_end_date': '2027-03-01',
            },
        )
        self.assertEqual(dup_res.status_code, 302)
        self.assertEqual(User.objects.filter(email__iexact='alice.vol@example.com').count(), 1)
        dup_app = VolunteerApplication.objects.filter(email='alice.vol@example.com', application_role='mentor').first()
        self.assertIsNotNone(dup_app)
        self.assertEqual(dup_app.user, alice_user)
        self.assertEqual(dup_app.invitation_email_status, 'existing_user')

    def test_part4_smart_placement_idempotency_type_changes_backfill_and_permissions(self):
        from django.core.management import call_command
        from accounts.services import place_user
        from admissions.models import Cohort, TraineeApplication
        from programs.models import Program
        from volunteers.models import VolunteerApplication

        prog = Program.objects.create(title='Smart Agribusiness', track='Agriculture', summary='Agri', is_active=True)
        cohort = Cohort.objects.create(
            program=prog,
            name='Agri Cohort 2026',
            start_date='2026-08-01',
            end_date='2026-10-30',
            capacity=20,
            status=Cohort.STATUS_OPEN,
            is_active=True,
        )

        # 1. Non-admin cannot approve or place users (403 Forbidden)
        self.client.force_login(self.regular_user)
        forb_res = self.client.post(
            reverse('dashboard:users'),
            {'action': 'approve', 'user_id': self.regular_user.id},
        )
        self.assertEqual(forb_res.status_code, 403)

        # 2. Register Student, Volunteer, and Mentor accounts
        student_u = User.objects.create_user(username='stu_brian', email='brian@example.com', first_name='Brian', last_name='Onyango')
        student_u.profile.interest = 'Trainee'
        student_u.profile.user_type = Profile.TYPE_STUDENT
        student_u.profile.save()

        vol_u = User.objects.create_user(username='vol_faith', email='faith@example.com', first_name='Faith', last_name='Kerubo')
        vol_u.profile.user_type = Profile.TYPE_VOLUNTEER
        vol_u.profile.save()

        mnt_u = User.objects.create_user(username='mnt_james', email='james@example.com', first_name='James', last_name='Omondi')
        mnt_u.profile.user_type = Profile.TYPE_MENTOR
        mnt_u.profile.save()

        # 3. Approve each as Super Admin -> lands in the right list & updates cohort seat count
        self.client.force_login(self.super_admin)
        self.client.post(
            reverse('dashboard:users'),
            {'action': 'approve', 'selected_users': [student_u.id, vol_u.id, mnt_u.id]},
        )

        # Verify Student placed in TraineeApplication & cohort enrolled_count updated
        self.assertEqual(TraineeApplication.objects.filter(user=student_u, is_deleted=False, status='accepted').count(), 1)
        cohort.refresh_from_db()
        self.assertEqual(cohort.enrolled_count, 1)

        # Verify Volunteer placed in VolunteerApplication (role='volunteer')
        self.assertEqual(
            VolunteerApplication.objects.filter(user=vol_u, application_role='volunteer', is_deleted=False, status='approved').count(),
            1,
        )

        # Verify Mentor placed in VolunteerApplication (role='mentor')
        self.assertEqual(
            VolunteerApplication.objects.filter(user=mnt_u, application_role='mentor', is_deleted=False, status='approved').count(),
            1,
        )

        # 4. Idempotency: approving or calling place_user a second time never duplicates records
        place_user(student_u, actor=self.super_admin)
        place_user(vol_u, actor=self.super_admin)
        place_user(mnt_u, actor=self.super_admin)
        self.assertEqual(TraineeApplication.objects.filter(user=student_u, is_deleted=False).count(), 1)
        self.assertEqual(VolunteerApplication.objects.filter(user=vol_u, is_deleted=False).count(), 1)
        self.assertEqual(VolunteerApplication.objects.filter(user=mnt_u, is_deleted=False).count(), 1)

        # 5. Type change: changing vol_u from Volunteer to Mentor moves them between lists and records history
        place_user(vol_u, actor=self.super_admin, new_user_type=Profile.TYPE_MENTOR, also_volunteer=False)
        vol_u.profile.refresh_from_db()
        self.assertEqual(vol_u.profile.user_type, Profile.TYPE_MENTOR)
        self.assertFalse(vol_u.profile.is_volunteer)
        self.assertTrue(vol_u.profile.is_mentor)
        self.assertTrue(len(vol_u.profile.placement_history) >= 1)
        self.assertEqual(
            VolunteerApplication.objects.filter(user=vol_u, application_role='volunteer', is_deleted=False).count(),
            0,
        )
        self.assertEqual(
            VolunteerApplication.objects.filter(user=vol_u, application_role='mentor', is_deleted=False).count(),
            1,
        )

        # 6. Dual role: person who is BOTH a Volunteer and a Mentor appears in both lists
        place_user(vol_u, actor=self.super_admin, new_user_type='both', also_volunteer=True, also_mentor=True)
        vol_u.profile.refresh_from_db()
        self.assertTrue(vol_u.profile.is_volunteer)
        self.assertTrue(vol_u.profile.is_mentor)
        self.assertEqual(vol_u.profile.placement_badge_label, 'Volunteer & Mentor')
        self.assertEqual(
            VolunteerApplication.objects.filter(user=vol_u, application_role='volunteer', is_deleted=False).count(),
            1,
        )
        self.assertEqual(
            VolunteerApplication.objects.filter(user=vol_u, application_role='mentor', is_deleted=False).count(),
            1,
        )

        # 7. Backfill dry-run does not modify unplaced approved users
        unplaced_u = User.objects.create_user(username='backfill_stu', email='bf@example.com')
        Profile.objects.filter(user=unplaced_u).update(
            status=Profile.STATUS_APPROVED,
            interest='Trainee',
            user_type='',
            is_student=False,
        )
        call_command('backfill_user_placements', dry_run=True)
        self.assertFalse(TraineeApplication.objects.filter(user=unplaced_u).exists())

        call_command('backfill_user_placements', apply=True)
        self.assertEqual(TraineeApplication.objects.filter(user=unplaced_u, is_deleted=False).count(), 1)



@override_settings(
    PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'],
    EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
)
class AutomaticApplicationIntakeRoutingPlacementTests(TestCase):
    """
    Comprehensive automated test suite for Automatic Application Intake, Routing, Lifecycle,
    Communications, Unified Applications Center, Automation Settings, Reclassification, and Backfill:
    1. All public forms route to the right type, list, status, and reference prefix (STU, VOL, MNT, INT, PRT, EQP, SPN, ENQ)
    2. Double submits / refreshes / retries are deduplicated and return friendly "already have an application in progress"
    3. Person matching by email and secondary phone links to existing User without duplicating people
    4. Student acceptance enrols in cohort and updates cohort.enrolled_count; Partner acceptance promotes PartnerOrganization
    5. Promotion is idempotent (approving twice changes nothing) and rejection/waitlist removes from active role flags while keeping history
    6. "Needs review" detection (e.g. contact enquiry with application intent) and 1-click Reclassify work across tables
    7. Single-use 7-day invitation tokens work for Student, Volunteer, Mentor, Intern, and Partner applications and expire properly
    8. Auto-approval setting (`ApplicationTypeConfig.auto_approve=True`) automatically promotes on submission
    9. Permissions enforced (non-admins blocked from Applications Center, Automation Settings, and bulk actions)
    """

    def setUp(self):
        from admissions.models import Cohort
        from core.models import ApplicationTypeConfig
        from programs.models import Program

        ApplicationTypeConfig.seed_defaults()

        self.super_admin = User.objects.create_superuser(
            username='route_super',
            email='routesuper@beaconsofhope.org',
            password='Password123!',
        )
        self.super_admin.profile.role = Profile.ROLE_SUPER_ADMIN
        self.super_admin.profile.status = Profile.STATUS_APPROVED
        self.super_admin.profile.save()

        self.regular_user = User.objects.create_user(
            username='route_member',
            email='routemember@example.com',
            password='Password123!',
            first_name='Member',
            last_name='One',
        )
        self.regular_user.profile.role = Profile.ROLE_USER
        self.regular_user.profile.status = Profile.STATUS_APPROVED
        self.regular_user.profile.phone = '+254711000111'
        self.regular_user.profile.save()

        self.program = Program.objects.create(
            title='Cloud & AI Engineering',
            track='ICT & Software',
            summary='Hands-on cloud track',
            is_active=True,
        )
        self.cohort = Cohort.objects.create(
            program=self.program,
            name='Cloud Cohort 1 — 2026',
            start_date='2026-12-01',
            end_date='2027-03-30',
            application_opens_date='2026-11-01',
            application_deadline='2026-12-15',
            capacity=25,
            status=Cohort.STATUS_OPEN,
            is_active=True,
        )

    def test_routing_all_application_types_reference_prefixes_and_deduplication(self):
        from django.core import mail
        from admissions.models import TraineeApplication
        from notifications.models import ContactMessage
        from partnerships.models import PartnershipProposal
        from volunteers.models import VolunteerApplication

        mail.outbox.clear()

        # 1. Student application -> STU-YYYY-XXXX, invite token issued, double submit deduplicated
        stu_payload = {
            'full_name': 'Naomi Kemunto',
            'email': 'naomi.stu@example.org',
            'phone_whatsapp': '+254712111222',
            'age': 20,
            'gender': 'female',
            'sub_county_ward': 'Nyaribari Chache',
            'guardian_name_contact': 'Peter 0700111222',
            'program': self.program.id,
            'cohort': self.cohort.id,
            'education_background': 'KCSE B+',
            'motivation_statement': 'Build community cloud solutions.',
        }
        r1 = self.client.post(reverse('admissions:apply'), stu_payload)
        self.assertEqual(r1.status_code, 302)
        r2 = self.client.post(reverse('admissions:apply'), stu_payload, follow=True)
        self.assertEqual(TraineeApplication.objects.filter(email='naomi.stu@example.org').count(), 1)
        self.assertContains(r2, 'already have an application in progress')
        stu_app = TraineeApplication.objects.get(email='naomi.stu@example.org')
        self.assertTrue(stu_app.reference_no.startswith('STU-'))
        self.assertIsNotNone(stu_app.invitation_token)

        # 2. Volunteer, Mentor, and Intern applications -> VOL-, MNT-, INT- prefixes
        for role_code, app_type, email_addr, prefix in [
            ('volunteer', 'local', 'vol.test@example.org', 'VOL-'),
            ('mentor', 'mentor', 'mnt.test@example.org', 'MNT-'),
            ('intern', 'intern', 'int.test@example.org', 'INT-'),
        ]:
            v_payload = {
                'application_role': role_code,
                'full_name': f'{role_code.title()} Applicant',
                'email': email_addr,
                'phone': '+254722111333',
                'country_of_origin': 'Kenya',
                'applicant_type': app_type,
                'area_of_interest': 'ICT, Coding & Technical Mentorship',
                'skills_summary': 'Experienced contributor',
                'available_start_date': '2026-12-01',
                'available_end_date': '2027-03-01',
            }
            self.client.post(reverse('volunteers:apply'), v_payload, REMOTE_ADDR=f'198.51.100.{len(prefix) + 10}')
            self.client.post(reverse('volunteers:apply'), v_payload, REMOTE_ADDR=f'198.51.100.{len(prefix) + 10}')
            self.assertEqual(VolunteerApplication.objects.filter(email=email_addr).count(), 1)
            v_obj = VolunteerApplication.objects.get(email=email_addr)
            self.assertTrue(v_obj.reference_no.startswith(prefix))
            self.assertEqual(v_obj.application_role, role_code)

        # 3. Institutional Partner, Equipment Proposal, and Sponsor Proposal -> PRT-, EQP-, SPN- prefixes
        for support_text, email_addr, expected_cat, prefix in [
            ('Strategic Curriculum & Research Collaboration', 'partner.org@example.org', 'partner', 'PRT-'),
            ('Donate Hardware (Laptops, Solar, Drip Kits)', 'equip.org@example.org', 'equipment', 'EQP-'),
            ('Sponsor a Youth / Agriculture Cohort', 'sponsor.org@example.org', 'sponsor', 'SPN-'),
        ]:
            p_payload = {
                'organization_name': f'{expected_cat.title()} Org',
                'contact_person': 'Dr. Samuel Ouko',
                'email': email_addr,
                'phone': '+254733000999',
                'website': 'https://example.org',
                'org_type': 'ngo',
                'support_type': support_text,
                'proposal_details': f'Proposed {support_text} for 2026.',
            }
            self.client.post(reverse('partnerships:list'), p_payload)
            self.client.post(reverse('partnerships:list'), p_payload)
            self.assertEqual(PartnershipProposal.objects.filter(email=email_addr).count(), 1)
            p_obj = PartnershipProposal.objects.get(email=email_addr)
            self.assertEqual(p_obj.proposal_category, expected_cat)
            self.assertTrue(p_obj.reference_no.startswith(prefix))

        # 4. Contact Enquiry with application intent -> ENQ- prefix + flagged Needs Review
        self.client.post(
            reverse('contact'),
            {
                'name': 'Mercy Misplaced',
                'email': 'mercy.enq@example.org',
                'phone': '+254744555666',
                'subject': 'I want to join as a Mentor',
                'message': 'Please let me know how I can apply for mentorship in the ICT track.',
            },
        )
        enq = ContactMessage.objects.get(email='mercy.enq@example.org')
        self.assertTrue(enq.reference_no.startswith('ENQ-'))
        self.assertTrue(enq.needs_review)
        self.assertEqual(enq.detected_type, 'mentor')

    def test_person_matching_invite_signup_lifecycle_promotion_reclassification_and_auto_approve(self):
        from django.core.management import call_command
        from accounts.services import reclassify_application, transition_application_status
        from admissions.models import TraineeApplication
        from core.models import ApplicationTypeConfig
        from notifications.models import ContactMessage
        from partnerships.models import PartnerOrganization, PartnershipProposal
        from volunteers.models import VolunteerApplication

        # 1. Person matching by existing user email links automatically without duplicating User
        self.client.post(
            reverse('volunteers:apply'),
            {
                'application_role': 'mentor',
                'full_name': 'Member One',
                'email': 'routemember@example.com',
                'phone': '+254711000111',
                'country_of_origin': 'Kenya',
                'applicant_type': 'mentor',
                'area_of_interest': 'ICT, Coding & Technical Mentorship',
                'skills_summary': 'Senior Engineer',
                'available_start_date': '2026-12-01',
                'available_end_date': '2027-06-01',
            },
            REMOTE_ADDR='198.51.100.55',
        )
        linked_mnt = VolunteerApplication.objects.get(email='routemember@example.com')
        self.assertEqual(linked_mnt.user, self.regular_user)
        self.assertEqual(linked_mnt.invitation_email_status, 'existing_user')

        # 2. Student invite link creates account; acceptance enrols in cohort, updates seats, and is idempotent
        self.client.post(
            reverse('admissions:apply'),
            {
                'full_name': 'Caleb Nyakundi',
                'email': 'caleb.student@example.org',
                'phone_whatsapp': '+254799888777',
                'age': 19,
                'gender': 'male',
                'sub_county_ward': 'Bonchari',
                'guardian_name_contact': 'Grace 0711222333',
                'program': self.program.id,
                'cohort': self.cohort.id,
                'education_background': 'High school graduate',
                'motivation_statement': 'Cloud engineering career',
            },
        )
        caleb_app = TraineeApplication.objects.get(email='caleb.student@example.org')
        inv_url = reverse('accounts:volunteer_invite_signup', kwargs={'token': caleb_app.invitation_token})
        inv_res = self.client.post(
            inv_url,
            {
                'username': 'caleb_stu',
                'phone': '+254799888777',
                'password': 'SafePassword#2026',
                'password_confirm': 'SafePassword#2026',
            },
        )
        self.assertEqual(inv_res.status_code, 302)
        caleb_user = User.objects.get(username='caleb_stu')
        self.assertEqual(caleb_user.profile.user_type, Profile.TYPE_STUDENT)

        # Accept application via central lifecycle engine -> updates cohort.enrolled_count & approves user
        transition_application_status(caleb_app, 'accepted', actor=self.super_admin, feedback='Welcome to Cloud Cohort 1!')
        self.cohort.refresh_from_db()
        caleb_user.profile.refresh_from_db()
        self.assertEqual(self.cohort.enrolled_count, 1)
        self.assertEqual(caleb_user.profile.status, Profile.STATUS_APPROVED)
        self.assertTrue(caleb_user.profile.is_student)

        # Idempotent second acceptance changes nothing
        res_idem = transition_application_status(caleb_app, 'accepted', actor=self.super_admin)
        self.assertFalse(res_idem['changed'])
        self.cohort.refresh_from_db()
        self.assertEqual(self.cohort.enrolled_count, 1)

        # 3. Partner proposal acceptance promotes PartnerOrganization automatically
        self.client.post(
            reverse('partnerships:list'),
            {
                'organization_name': 'Kisii Solar Grid Cooperative',
                'contact_person': 'Eng. Beatrice Moraa',
                'email': 'beatrice@solargrid.example.org',
                'phone': '+254700999111',
                'website': 'https://solargrid.example.org',
                'org_type': 'ngo',
                'support_type': 'Donate Hardware (Laptops, Solar, Drip Kits)',
                'proposal_details': 'Donating 30 solar workstations.',
            },
        )
        prop = PartnershipProposal.objects.get(email='beatrice@solargrid.example.org')
        transition_application_status(prop, 'accepted', actor=self.super_admin, feedback='Approved hardware partnership.')
        prop.refresh_from_db()
        self.assertIsNotNone(prop.partner_organization)
        self.assertTrue(PartnerOrganization.objects.filter(name='Kisii Solar Grid Cooperative', is_active=True).exists())

        # 4. Reclassify a "Needs review" ContactMessage into a Mentor VolunteerApplication
        enq = ContactMessage.objects.create(
            name='Dr. Evans Mentor',
            email='evans.reclass@example.org',
            phone='+254755444333',
            subject='Mentorship application',
            message='I would like to mentor youth in software engineering.',
            needs_review=True,
            detected_type='mentor',
        )
        rec_res = reclassify_application(enq, 'mentor', actor=self.super_admin, note='Converted from contact form')
        self.assertTrue(rec_res['new_reference_no'].startswith('MNT-'))
        self.assertTrue(VolunteerApplication.objects.filter(email='evans.reclass@example.org', application_role='mentor').exists())

        # 5. Auto-approval setting on ApplicationTypeConfig automatically promotes new submissions
        vol_cfg = ApplicationTypeConfig.get_for_type('volunteer')
        vol_cfg.auto_approve = True
        vol_cfg.save(update_fields=['auto_approve'])

        self.client.post(
            reverse('volunteers:apply'),
            {
                'application_role': 'volunteer',
                'full_name': 'Auto Approved Volunteer',
                'email': 'autovol@example.org',
                'phone': '+254766777888',
                'country_of_origin': 'Kenya',
                'applicant_type': 'local',
                'area_of_interest': 'Community Welfare & Youth Empowerment',
                'skills_summary': 'Community mobilization',
                'available_start_date': '2026-12-01',
                'available_end_date': '2027-03-01',
            },
            REMOTE_ADDR='198.51.100.99',
        )
        auto_v = VolunteerApplication.objects.get(email='autovol@example.org')
        self.assertEqual(auto_v.status, VolunteerApplication.STATUS_APPROVED)

        # 6. Permissions & Applications Center dashboard views
        self.client.force_login(self.regular_user)
        self.assertEqual(self.client.get(reverse('dashboard:applications_center')).status_code, 403)
        self.assertEqual(self.client.get(reverse('dashboard:automation_settings')).status_code, 403)

        self.client.force_login(self.super_admin)
        center_res = self.client.get(reverse('dashboard:applications_center'))
        self.assertEqual(center_res.status_code, 200)
        self.assertContains(center_res, caleb_app.reference_no)
        self.assertContains(center_res, prop.reference_no)

        detail_res = self.client.get(
            reverse('dashboard:application_center_detail', kwargs={'source_type': 'student', 'record_id': caleb_app.id})
        )
        self.assertEqual(detail_res.status_code, 200)
        self.assertContains(detail_res, 'Caleb Nyakundi')

        csv_res = self.client.get(reverse('dashboard:applications_center_export', kwargs={'fmt': 'csv'}))
        self.assertEqual(csv_res.status_code, 200)
        self.assertIn(caleb_app.reference_no, csv_res.content.decode('utf-8'))

        # 7. Backfill command dry-run and apply
        call_command('backfill_application_routing', dry_run=True)
        call_command('backfill_application_routing', apply=True)


@override_settings(
    PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'],
    EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
)
class MasterPromptUsersRolesCategoriesTests(TestCase):
    """
    Comprehensive automated tests covering Parts 1–4 of the Manage Users, Registration,
    Role Change & Categories Master Prompt:
    1. Every registered or profile-less account appears in Manage Users with accurate tabs, search & backfill.
    2. Registration choices, tampered-privilege rejection (403), Super Admin visibility & protection rules.
    3. Super Admin & authorized-Admin role changes (single, multi-role, bulk, CONFIRM safeguard, notifications).
    4. Categories & Types CRUD across all 9 scopes, reassign-and-delete, Trash restore, and server-side 403s.
    """

    def setUp(self):
        self.super_admin = User.objects.create_superuser(
            username='urc_super',
            email='urc_super@beaconsofhope.org',
            password='Password123!',
            first_name='Super',
            last_name='Root',
        )
        self.super_admin.profile.role = Profile.ROLE_SUPER_ADMIN
        self.super_admin.profile.status = Profile.STATUS_APPROVED
        self.super_admin.profile.email_verified = True
        self.super_admin.profile.save()

        self.staff_admin = User.objects.create_user(
            username='urc_admin',
            email='urc_admin@beaconsofhope.org',
            password='Password123!',
            first_name='Staff',
            last_name='Coordinator',
            is_staff=True,
        )
        self.staff_admin.profile.role = Profile.ROLE_ADMIN
        self.staff_admin.profile.status = Profile.STATUS_APPROVED
        self.staff_admin.profile.email_verified = True
        self.staff_admin.profile.save()
        self.staff_admin.profile.sync_role_and_groups(save_user=True)

        admin_perms = RolePermission.get_for_role(Profile.ROLE_ADMIN)
        admin_perms.can_edit = True
        admin_perms.can_delete = True
        admin_perms.can_manage_people = True
        admin_perms.can_manage_categories = True
        admin_perms.can_manage_roles = False
        admin_perms.save()

        self.regular_user = User.objects.create_user(
            username='urc_member',
            email='urc_member@example.org',
            password='Password123!',
            first_name='Regular',
            last_name='Member',
        )
        self.regular_user.profile.role = Profile.ROLE_USER
        self.regular_user.profile.status = Profile.STATUS_APPROVED
        self.regular_user.profile.user_type = Profile.TYPE_SUPPORTER
        self.regular_user.profile.email_verified = True
        self.regular_user.profile.save()

    def test_part1_manage_users_visibility_tabs_search_and_self_heal(self):
        # 1. New self-registered user must immediately appear in Manage Users (All, Pending, Unverified)
        self.client.logout()
        reg_res = self.client.post(reverse('accounts:register'), {
            'username': 'grace_new',
            'email': 'grace.new@example.org',
            'first_name': 'Grace',
            'last_name': 'Wambui',
            'phone': '+254799888777',
            'user_type': 'supporter',
            'password': 'Password123!',
            'password_confirm': 'Password123!',
        })
        self.assertEqual(reg_res.status_code, 302)
        grace = User.objects.get(username='grace_new')
        self.assertEqual(grace.profile.user_type, Profile.TYPE_SUPPORTER)
        self.assertEqual(grace.profile.status, Profile.STATUS_PENDING)
        self.assertFalse(grace.profile.email_verified)

        # 2. Simulate an orphan User whose Profile was missing in DB
        orphan = User.objects.create_user(
            username='orphan_acc',
            email='orphan@example.org',
            password='Password123!',
            first_name='Orphan',
            last_name='User',
        )
        Profile.objects.filter(user=orphan).delete()
        self.assertFalse(Profile.objects.filter(user=orphan).exists())

        # Backfill dry-run detects the 1 missing profile without modifying DB
        out = io.StringIO()
        call_command('backfill_missing_profiles', dry_run=True, stdout=out)
        self.assertIn('missing_profiles=1', out.getvalue())
        self.assertFalse(Profile.objects.filter(user=orphan).exists())

        # Visiting Manage Users self-heals & displays BOTH grace_new, orphan_acc, admin, and super_admin
        self.client.force_login(self.super_admin)
        users_url = reverse('dashboard:users')
        res = self.client.get(users_url)
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, 'grace_new')
        self.assertContains(res, 'orphan_acc')
        self.assertContains(res, 'urc_admin')
        self.assertContains(res, 'urc_super')
        self.assertTrue(Profile.objects.filter(user=orphan).exists())

        # Pending tab & Unverified tab show grace_new
        pending_res = self.client.get(f'{users_url}?status=pending')
        self.assertContains(pending_res, 'grace_new')
        self.assertNotContains(pending_res, 'urc_member')

        unverified_res = self.client.get(f'{users_url}?status=unverified')
        self.assertContains(unverified_res, 'grace_new')

        # Phone search finds grace_new
        phone_res = self.client.get(f'{users_url}?q=799888777')
        self.assertContains(phone_res, 'grace_new')

        # Recreate missing profile to test --apply
        orphan2 = User.objects.create_user(username='orphan2', email='orphan2@example.org', password='Password123!')
        Profile.objects.filter(user=orphan2).delete()
        call_command('backfill_missing_profiles', apply=True, stdout=io.StringIO())
        self.assertTrue(Profile.objects.filter(user=orphan2).exists())

    def test_part2_registration_choices_tampering_403_and_superadmin_protection(self):
        # 1. Register page exposes safe plain-English choices and never Admin/Super Admin
        self.client.logout()
        reg_get = self.client.get(reverse('accounts:register'))
        self.assertEqual(reg_get.status_code, 200)
        self.assertContains(reg_get, 'User / Supporter')
        self.assertContains(reg_get, 'Student / Trainee')
        self.assertContains(reg_get, 'Volunteer')
        self.assertNotContains(reg_get, 'value="super_admin"')
        self.assertNotContains(reg_get, 'value="admin"')

        # 2. Tampered POST attempting to set role=super_admin / is_superuser=on must return 403
        tamper_res = self.client.post(reverse('accounts:register'), {
            'username': 'hacker_reg',
            'email': 'hacker@example.org',
            'first_name': 'Bad',
            'last_name': 'Actor',
            'user_type': 'super_admin',
            'role': 'super_admin',
            'is_superuser': 'on',
            'is_staff': 'on',
            'password': 'Password123!',
            'password_confirm': 'Password123!',
        })
        self.assertEqual(tamper_res.status_code, 403)
        self.assertFalse(User.objects.filter(username='hacker_reg').exists())

        # 3. Non-super Admin CANNOT edit, suspend, reject, impersonate, or delete a Super Admin -> HTTP 403
        self.client.force_login(self.staff_admin)
        self.assertEqual(
            self.client.post(reverse('dashboard:user_edit', args=[self.super_admin.id]), {
                'first_name': 'Tampered',
                'status': 'suspended',
            }).status_code,
            403,
        )
        self.assertEqual(
            self.client.post(reverse('dashboard:users'), {
                'action': 'suspend',
                'user_id': self.super_admin.id,
            }).status_code,
            403,
        )
        self.assertEqual(
            self.client.get(reverse('dashboard:users_impersonate', args=[self.super_admin.id])).status_code,
            403,
        )
        self.assertEqual(
            self.client.post(reverse('dashboard:users_delete', args=[self.super_admin.id])).status_code,
            403,
        )
        self.super_admin.refresh_from_db()
        self.assertEqual(self.super_admin.first_name, 'Super')
        self.assertEqual(self.super_admin.profile.status, Profile.STATUS_APPROVED)

        # 4. Last Super Admin cannot be deleted, deactivated, suspended, or demoted even by themselves
        self.client.force_login(self.super_admin)
        self.client.post(reverse('dashboard:user_edit', args=[self.super_admin.id]), {
            '_role_controls_present': '1',
            'role': 'user',
            'confirm_superadmin': 'CONFIRM',
            'is_active_present': '1',
            # omitted is_active => False
            'status': 'suspended',
        })
        self.super_admin.refresh_from_db()
        self.assertTrue(self.super_admin.is_superuser)
        self.assertTrue(self.super_admin.is_active)
        self.assertEqual(self.super_admin.profile.role, Profile.ROLE_SUPER_ADMIN)
        self.assertEqual(self.super_admin.profile.status, Profile.STATUS_APPROVED)

    def test_part3_role_changes_permissions_placements_audit_and_notifications(self):
        from django.contrib.auth.models import Group
        from django.core import mail
        from notifications.models import Notification
        from volunteers.models import VolunteerApplication

        custom_group = Group.objects.create(name='CohortLead')

        # 1. Admin without can_manage_roles gets HTTP 403
        self.client.force_login(self.staff_admin)
        forbid_res = self.client.post(reverse('dashboard:users'), {
            'action': 'change_role',
            'user_id': self.regular_user.id,
            'new_role': 'admin',
        })
        self.assertEqual(forbid_res.status_code, 403)

        # 2. Super Admin grants volunteer + mentor multi-roles + custom group -> places & notifies
        self.client.force_login(self.super_admin)
        mail.outbox.clear()
        detail_res = self.client.post(reverse('dashboard:user_edit', args=[self.regular_user.id]), {
            'username': self.regular_user.username,
            'email': self.regular_user.email,
            'first_name': self.regular_user.first_name,
            'last_name': self.regular_user.last_name,
            'status': Profile.STATUS_APPROVED,
            '_role_controls_present': '1',
            'role': 'user',
            'community_roles': ['volunteer', 'mentor', 'CohortLead'],
        })
        self.assertEqual(detail_res.status_code, 302)
        self.regular_user.refresh_from_db()
        self.assertTrue(self.regular_user.profile.is_volunteer)
        self.assertTrue(self.regular_user.profile.is_mentor)
        self.assertTrue(self.regular_user.groups.filter(pk=custom_group.pk).exists())
        self.assertTrue(
            VolunteerApplication.objects.filter(user=self.regular_user, status=VolunteerApplication.STATUS_APPROVED).exists()
        )
        self.assertTrue(Notification.objects.filter(recipient=self.regular_user).exists())
        self.assertTrue(
            AuditLog.objects.filter(action='USER_ROLE_CHANGED', target_id=str(self.regular_user.id)).exists()
        )
        self.assertTrue(any('urc_member@example.org' in m.to for m in mail.outbox))

        # 3. Promoting to super_admin without CONFIRM fails safely without promoting
        fail_super = self.client.post(reverse('dashboard:users'), {
            'action': 'change_role',
            'user_id': self.regular_user.id,
            'new_role': 'super_admin',
            'confirm_superadmin': '',
        })
        self.assertEqual(fail_super.status_code, 302)
        self.regular_user.refresh_from_db()
        self.assertFalse(self.regular_user.is_superuser)

        # With CONFIRM it succeeds cleanly
        ok_super = self.client.post(reverse('dashboard:users'), {
            'action': 'change_role',
            'user_id': self.regular_user.id,
            'new_role': 'super_admin',
            'confirm_superadmin': 'CONFIRM',
        })
        self.assertEqual(ok_super.status_code, 302)
        self.regular_user.refresh_from_db()
        self.assertTrue(self.regular_user.is_superuser)
        self.assertEqual(self.regular_user.profile.role, Profile.ROLE_SUPER_ADMIN)

        # 4. Super Admin delegates can_manage_roles to Admin via matrix -> Admin can promote a member to Admin, still 403 for Super Admin!
        self.client.post(reverse('dashboard:role_permissions_update'), {
            'extended_role_matrix_present': '1',
            'admin_can_create': 'on',
            'admin_can_edit': 'on',
            'admin_can_delete': 'on',
            'admin_can_manage_people': 'on',
            'admin_can_manage_categories': 'on',
            'admin_can_manage_roles': 'on',
        })
        new_u = User.objects.create_user(username='promote_me', email='prom@example.org', password='Password123!')
        new_u.profile.status = Profile.STATUS_APPROVED
        new_u.profile.save()
        self.client.force_login(self.staff_admin)
        self.assertEqual(
            self.client.post(reverse('dashboard:users'), {
                'action': 'bulk_change_role',
                'selected_users': [new_u.id],
                'new_role': 'admin',
            }).status_code,
            302,
        )
        new_u.refresh_from_db()
        self.assertTrue(new_u.is_staff)
        self.assertEqual(new_u.profile.role, Profile.ROLE_ADMIN)

        # Permitted Admin STILL gets 403 trying to grant super_admin
        self.assertEqual(
            self.client.post(reverse('dashboard:users'), {
                'action': 'change_role',
                'user_id': new_u.id,
                'new_role': 'super_admin',
                'confirm_superadmin': 'CONFIRM',
            }).status_code,
            403,
        )

    def test_part4_categories_all_scopes_reassign_delete_toggle_reorder_and_trash(self):
        from django.utils.html import escape
        from core.models import Category, Story, TypedOption
        from core.taxonomy import get_suggestions_for_scope

        # 1. All 9 scopes render cleanly for Admin
        self.client.force_login(self.staff_admin)
        url = reverse('dashboard:categories_manage')
        get_res = self.client.get(url)
        self.assertEqual(get_res.status_code, 200)
        for _, scope_label in TypedOption.SCOPE_CHOICES:
            self.assertContains(get_res, escape(scope_label))

        # 2. Story Category creation -> syncs core.Category, reorder, disable hides from suggestions
        self.client.post(url, {
            'action': 'create',
            'scope': TypedOption.SCOPE_STORY_CATEGORY,
            'name': 'Youth Resilience',
        })
        self.client.post(url, {
            'action': 'create',
            'scope': TypedOption.SCOPE_STORY_CATEGORY,
            'name': 'Digital Inclusion',
        })
        opt_old = TypedOption.objects.get(scope=TypedOption.SCOPE_STORY_CATEGORY, name='Youth Resilience')
        opt_new = TypedOption.objects.get(scope=TypedOption.SCOPE_STORY_CATEGORY, name='Digital Inclusion')
        cat_old = Category.objects.get(name='Youth Resilience')

        story = Story.objects.create(
            title='Bright Path',
            slug='bright-path-cat-test',
            category=cat_old,
            summary='Summary',
            content='Story body',
            author='Editorial Team',
        )

        # Trying normal delete on in-use option is blocked & keeps option active
        blk_res = self.client.post(url, {'action': 'delete', 'option_id': opt_old.id})
        self.assertEqual(blk_res.status_code, 302)
        self.assertIn(f'in_use={opt_old.id}', blk_res.url)
        opt_old.refresh_from_db()
        self.assertFalse(opt_old.is_deleted)

        # Reorder opt_new
        self.client.post(url, {'action': 'reorder', 'option_id': opt_new.id, 'display_order': '3'})
        opt_new.refresh_from_db()
        self.assertEqual(opt_new.display_order, 3)

        # Reassign & Delete moves story to opt_new and soft-deletes opt_old to Trash
        self.client.post(url, {
            'action': 'reassign_delete',
            'option_id': opt_old.id,
            'target_id': opt_new.id,
        })
        story.refresh_from_db()
        self.assertEqual(story.category.name, 'Digital Inclusion')
        opt_old.refresh_from_db()
        self.assertTrue(opt_old.is_deleted)

        # Disable opt_new -> excluded from active suggestions
        self.client.post(url, {'action': 'toggle', 'option_id': opt_new.id})
        opt_new.refresh_from_db()
        self.assertFalse(opt_new.is_active)
        self.assertNotIn('Digital Inclusion', get_suggestions_for_scope(TypedOption.SCOPE_STORY_CATEGORY))

        # Re-enable opt_new -> returns to suggestions
        self.client.post(url, {'action': 'toggle', 'option_id': opt_new.id})
        self.assertIn('Digital Inclusion', get_suggestions_for_scope(TypedOption.SCOPE_STORY_CATEGORY))

        # Super Admin can permanently delete opt_old from Trash after typing DELETE
        self.client.force_login(self.super_admin)
        self.client.post(reverse('dashboard:trash'), {
            'action': 'permanent_delete',
            'item_type': 'typed_option',
            'item_id': opt_old.id,
            'confirm_word': 'DELETE',
        })
        self.assertFalse(TypedOption.objects.filter(pk=opt_old.id).exists())

    def test_sqlite_locking_hardening_and_on_commit_email_deferral(self):
        from django.conf import settings as dj_settings
        from django.db import transaction
        from mailer.services import submit_background_email_task

        db_cfg = dj_settings.DATABASES['default']
        if 'sqlite3' in db_cfg.get('ENGINE', ''):
            opts = db_cfg.get('OPTIONS', {})
            self.assertGreaterEqual(int(opts.get('timeout', 0)), 30)
            self.assertEqual(opts.get('transaction_mode'), 'IMMEDIATE')
            self.assertIn('WAL', opts.get('init_command', ''))

        # Approving a user runs cleanly in a single atomic/post pass
        pending = User.objects.create_user(username='lock_safe_u', email='locksafe@example.org', password='Password123!')
        self.client.force_login(self.super_admin)
        app_res = self.client.post(reverse('dashboard:users'), {'action': 'approve', 'user_id': pending.id})
        self.assertEqual(app_res.status_code, 302)
        pending.profile.refresh_from_db()
        self.assertEqual(pending.profile.status, Profile.STATUS_APPROVED)

        # submit_background_email_task must defer via transaction.on_commit (not run while uncommitted)
        calls = []
        with transaction.atomic():
            submit_background_email_task(lambda: calls.append('ran'))
            self.assertEqual(calls, [])


@override_settings(
    PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'],
    EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
)
class SystemPerformanceAndMediaOptimizationTests(TestCase):
    """
    Regression tests for system-wide upload, save, query, cache, and media performance:
    1. Streaming upload limits (no 500MB RAM buffering, unlimited file count) & non-OneDrive cache dir
    2. SiteSetting.get_solo() caching + cache invalidation on save
    3. Zero N+1 on /gallery/ regardless of album count (tested with 12 albums)
    4. add_team role_title fix + dirty-check skip on unchanged HeroSlide / TeamMember / SiteSetting saves
    5. Streaming gallery photo upload preserves untouched original + builds sharp variants (incl. EXIF orientation)
    6. HeroSlide & TeamMember uploads generate web/thumb variants; optimize_existing_media --dry-run / --apply
    7. Media serving sets Cache-Control headers & admin album manage paginates cleanly
    """

    def setUp(self):
        from django.core.cache import cache

        cache.clear()
        self.super_admin = User.objects.create_superuser(
            username='perf_super',
            email='perfsuper@beaconsofhope.org',
            password='Password123!',
        )
        self.super_admin.profile.role = Profile.ROLE_SUPER_ADMIN
        self.super_admin.profile.status = Profile.STATUS_APPROVED
        self.super_admin.profile.save()

    def _make_jpeg(self, name='sample.jpg', size=(1600, 1200), color=(40, 110, 160), orientation=None):
        from io import BytesIO
        from PIL import Image
        from django.core.files.uploadedfile import SimpleUploadedFile

        buf = BytesIO()
        img = Image.new('RGB', size, color=color)
        save_kwargs = {'format': 'JPEG', 'quality': 90}
        if orientation is not None:
            exif = img.getexif()
            exif[0x0112] = orientation
            save_kwargs['exif'] = exif.tobytes()
        img.save(buf, **save_kwargs)
        buf.seek(0)
        return SimpleUploadedFile(name, buf.read(), content_type='image/jpeg')

    def test_streaming_upload_settings_and_site_setting_cache(self):
        from django.conf import settings as dj_settings
        from django.core.cache import cache
        from core.models import SiteSetting

        # Streaming threshold <= 5 MB and unlimited file count
        self.assertLessEqual(dj_settings.FILE_UPLOAD_MAX_MEMORY_SIZE, 5 * 1024 * 1024)
        self.assertIsNone(dj_settings.DATA_UPLOAD_MAX_NUMBER_FILES)

        # SiteSetting.get_solo(use_cache=True) populates cache on first call, then hits 0 SQL queries
        cache.clear()
        try:
            ss1 = SiteSetting.get_solo(use_cache=True)
            with self.assertNumQueries(0):
                ss2 = SiteSetting.get_solo(use_cache=True)
            self.assertEqual(ss1.pk, ss2.pk)

            # Updating SiteSetting invalidates the cache immediately
            ss1.tagline = 'Fast & Reliable Community Impact'
            ss1.save()
            ss3 = SiteSetting.get_solo(use_cache=True)
            self.assertEqual(ss3.tagline, 'Fast & Reliable Community Impact')
        finally:
            cache.clear()

    def test_public_gallery_zero_n_plus_one_across_twelve_albums(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        from gallery.models import Album, MediaItem

        def create_album(idx):
            alb = Album.objects.create(
                title=f'Perf Album {idx}',
                slug=f'perf-album-{idx}',
                visibility=Album.VISIBILITY_PUBLIC,
                order=idx,
            )
            MediaItem.objects.create(
                album=alb,
                media_type=MediaItem.TYPE_PHOTO,
                caption=f'Photo {idx}',
            )

        for i in range(2):
            create_album(i)

        # Warm up and measure query count for 2 albums
        self.client.get(reverse('gallery:index'))
        with CaptureQueriesContext(connection) as ctx_2:
            res2 = self.client.get(reverse('gallery:index'))
        self.assertEqual(res2.status_code, 200)

        # Add 10 more albums (12 total) and assert EXACT same constant query count (zero N+1!)
        for i in range(2, 12):
            create_album(i)
        with CaptureQueriesContext(connection) as ctx_12:
            res12 = self.client.get(reverse('gallery:index'))
        self.assertEqual(res12.status_code, 200)
        self.assertContains(res12, 'Perf Album 0')
        self.assertContains(res12, 'Perf Album 11')
        self.assertEqual(len(ctx_12), len(ctx_2))
        self.assertLessEqual(len(ctx_12), 6)

    def test_add_team_role_title_fix_variants_and_dirty_check_skip_on_unchanged_saves(self):
        import shutil
        import tempfile
        from core.models import AuditLog, HeroSlide, SiteSetting, TeamMember

        tmp_media = tempfile.mkdtemp(prefix='bohn_test_perf_')
        try:
            with override_settings(MEDIA_ROOT=tmp_media):
                self.client.force_login(self.super_admin)

                # 1. add_team with template's role_title field creates TeamMember & builds photo_thumb
                photo = self._make_jpeg('leader.jpg', size=(1200, 1200))
                res_tm = self.client.post(
                    reverse('dashboard:home_settings'),
                    {
                        'action': 'add_team',
                        'name': 'Dr. Grace Moraa',
                        'role_title': 'Executive Director',
                        'bio': 'Leads youth transformation programs.',
                        'photo': photo,
                    },
                )
                self.assertEqual(res_tm.status_code, 302)
                tm = TeamMember.objects.get(name='Dr. Grace Moraa')
                self.assertEqual(tm.role, 'Executive Director')
                self.assertTrue(bool(tm.photo))
                self.assertTrue(bool(tm.photo_thumb))

                # 2. Editing TeamMember with NO changes skips redundant AuditLog write
                audit_before = AuditLog.objects.count()
                res_noop = self.client.post(
                    reverse('dashboard:home_item_manage'),
                    {
                        'action': 'edit',
                        'item_type': 'team',
                        'item_id': tm.id,
                        'name': tm.name,
                        'role_title': tm.role,
                        'bio': tm.bio,
                    },
                )
                self.assertEqual(res_noop.status_code, 302)
                self.assertEqual(AuditLog.objects.count(), audit_before)

                # 3. Editing TeamMember with 1 changed field updates DB & records AuditLog
                res_chg = self.client.post(
                    reverse('dashboard:home_item_manage'),
                    {
                        'action': 'edit',
                        'item_type': 'team',
                        'item_id': tm.id,
                        'name': tm.name,
                        'role_title': 'Chief Executive Director',
                        'bio': tm.bio,
                    },
                )
                self.assertEqual(res_chg.status_code, 302)
                tm.refresh_from_db()
                self.assertEqual(tm.role, 'Chief Executive Director')
                self.assertEqual(AuditLog.objects.count(), audit_before + 1)

                # 4. HeroSlide add builds crisp image_web & image_thumb while keeping untouched original
                hero_img = self._make_jpeg('hero.jpg', size=(2800, 1600))
                res_slide = self.client.post(
                    reverse('dashboard:home_settings'),
                    {
                        'action': 'add_slide',
                        'title': 'Empowering Youth',
                        'subtitle': 'Skills for tomorrow',
                        'image': hero_img,
                    },
                )
                self.assertEqual(res_slide.status_code, 302)
                slide = HeroSlide.objects.get(title='Empowering Youth')
                self.assertTrue(bool(slide.image))
                self.assertTrue(bool(slide.image_web))
                self.assertTrue(bool(slide.image_thumb))

                # Editing HeroSlide with NO changes skips redundant AuditLog
                audit_before = AuditLog.objects.count()
                self.client.post(
                    reverse('dashboard:home_item_manage'),
                    {
                        'action': 'edit',
                        'item_type': 'slide',
                        'item_id': slide.id,
                        'title': slide.title,
                        'subtitle': slide.subtitle,
                        'badge': slide.badge,
                        'primary_button_text': slide.primary_button_text,
                        'primary_button_url': slide.primary_button_url,
                        'is_active': 'on' if slide.is_active else '',
                    },
                )
                self.assertEqual(AuditLog.objects.count(), audit_before)

                # 5. SiteSetting save with NO changes skips redundant AuditLog
                ss = SiteSetting.get_solo()
                audit_before = AuditLog.objects.count()
                self.client.post(
                    reverse('dashboard:site_settings'),
                    {
                        'site_name': ss.site_name,
                        'tagline': ss.tagline,
                        'primary_color': ss.primary_color,
                        'secondary_color': ss.secondary_color,
                        'contact_email': ss.contact_email,
                        'contact_phone': ss.contact_phone,
                        'contact_address': ss.contact_address,
                        'registration_enabled': 'on' if ss.registration_enabled else '',
                        'allow_public_gallery_download': 'on' if ss.allow_public_gallery_download else '',
                        'allow_html_source_for_superadmin': 'on' if ss.allow_html_source_for_superadmin else '',
                        'max_image_upload_mb': str(ss.max_image_upload_mb),
                        'max_video_upload_mb': str(ss.max_video_upload_mb),
                    },
                )
                self.assertEqual(AuditLog.objects.count(), audit_before)
        finally:
            shutil.rmtree(tmp_media, ignore_errors=True)

    def test_gallery_streaming_upload_exif_variants_and_optimize_existing_command(self):
        import shutil
        import tempfile
        from django.core.management import call_command
        from core.models import HeroSlide
        from gallery.models import Album, MediaItem

        tmp_media = tempfile.mkdtemp(prefix='bohn_test_gal_')
        try:
            with override_settings(MEDIA_ROOT=tmp_media):
                self.client.force_login(self.super_admin)
                album = Album.objects.create(title='Sharp Photos', slug='sharp-photos', visibility=Album.VISIBILITY_PUBLIC)

                # Upload EXIF-rotated photo (orientation=6 swaps 1600x1200 -> 1200x1600)
                upload = self._make_jpeg('rotated.jpg', size=(1600, 1200), orientation=6)
                res = self.client.post(
                    reverse('dashboard:gallery_upload_ajax', kwargs={'album_id': album.id}),
                    {'file': upload},
                )
                self.assertEqual(res.status_code, 200)
                payload = res.json()
                self.assertEqual(payload['status'], 'success')
                self.assertIn('processing_status', payload)

                item = MediaItem.objects.get(pk=payload['id'])
                self.assertEqual(item.processing_status, MediaItem.PROC_READY)
                self.assertEqual((item.width, item.height), (1200, 1600))
                self.assertTrue(bool(item.original_file))
                self.assertTrue(bool(item.large_web_file))
                self.assertTrue(bool(item.medium_file))
                self.assertTrue(bool(item.thumbnail_file))

                # optimize_existing_media --dry-run does not mutate; --apply generates missing variants
                slide = HeroSlide.objects.create(title='Legacy Slide', image=self._make_jpeg('legacy.jpg', size=(1800, 1000)))
                self.assertFalse(bool(slide.image_web))
                call_command('optimize_existing_media', dry_run=True)
                slide.refresh_from_db()
                self.assertFalse(bool(slide.image_web))

                call_command('optimize_existing_media', apply=True)
                slide.refresh_from_db()
                self.assertTrue(bool(slide.image_web))
                self.assertTrue(bool(slide.image_thumb))
                self.assertTrue(bool(slide.image))

                # Admin album manage view exposes media_total_count and paginates
                res_mgr = self.client.get(reverse('dashboard:album_manage', kwargs={'album_id': album.id}))
                self.assertEqual(res_mgr.status_code, 200)
                self.assertEqual(res_mgr.context['media_total_count'], 1)
        finally:
            shutil.rmtree(tmp_media, ignore_errors=True)

    def test_part2_keep_originals_toggle_corrupt_rejection_hash_idempotency_retry_and_srcset(self):
        import shutil
        import tempfile
        from django.core.files.uploadedfile import SimpleUploadedFile
        from core.models import SiteSetting
        from gallery.models import Album, MediaItem
        from gallery.services import WEBP_SUPPORTED, build_media_item_variants

        tmp_media = tempfile.mkdtemp(prefix='bohn_test_part2_')
        try:
            with override_settings(MEDIA_ROOT=tmp_media):
                self.client.force_login(self.super_admin)
                album = Album.objects.create(title='Part 2 Sharp Album', slug='part2-sharp-album', visibility=Album.VISIBILITY_PUBLIC)

                # 1. keep_original_gallery_photos defaults True and toggles cleanly in Site Settings
                ss = SiteSetting.get_solo()
                self.assertTrue(ss.keep_original_gallery_photos)
                res_toggle = self.client.post(
                    reverse('dashboard:site_settings'),
                    {
                        '_media_policy_present': '1',
                        'site_name': ss.site_name,
                        'tagline': ss.tagline,
                        'primary_color': ss.primary_color,
                        'secondary_color': ss.secondary_color,
                        'contact_email': ss.contact_email,
                        'contact_phone': ss.contact_phone,
                        'contact_address': ss.contact_address,
                        'registration_enabled': 'on',
                        'allow_public_gallery_download': 'on',
                        'allow_html_source_for_superadmin': 'on',
                        'max_image_upload_mb': str(ss.max_image_upload_mb),
                        'max_video_upload_mb': str(ss.max_video_upload_mb),
                    },
                )
                self.assertEqual(res_toggle.status_code, 302)
                ss.refresh_from_db()
                self.assertFalse(ss.keep_original_gallery_photos)

                # Album manage page reflects browser optimizer active when Keep Originals is OFF
                mgr_res = self.client.get(reverse('dashboard:album_manage', kwargs={'album_id': album.id}))
                self.assertContains(mgr_res, 'Browser 2400px WebP Optimizer: ON')

                # 2. Corrupt/fake JPEG upload returns friendly HTTP 400 (never 500) and stores nothing
                corrupt = SimpleUploadedFile('broken.jpg', b'NOT_A_REAL_JPEG_BYTES_12345', content_type='image/jpeg')
                bad_res = self.client.post(
                    reverse('dashboard:gallery_upload_ajax', kwargs={'album_id': album.id}),
                    {'file': corrupt},
                )
                self.assertEqual(bad_res.status_code, 400)
                self.assertEqual(bad_res.json()['status'], 'error')
                self.assertEqual(MediaItem.objects.filter(album=album).count(), 0)

                # 3. Valid upload produces WebP variants (when supported) + SHA-256 hash idempotency (no reprocess!)
                good = self._make_jpeg('sharp_photo.jpg', size=(1600, 1200))
                ok_res = self.client.post(
                    reverse('dashboard:gallery_upload_ajax', kwargs={'album_id': album.id}),
                    {'file': good},
                )
                self.assertEqual(ok_res.status_code, 200)
                item = MediaItem.objects.get(pk=ok_res.json()['id'])
                self.assertTrue(bool(item.source_sha256))
                if WEBP_SUPPORTED:
                    self.assertTrue(item.large_web_file.name.endswith('.webp'))
                    self.assertTrue(item.medium_file.name.endswith('.webp'))
                    self.assertTrue(item.thumbnail_file.name.endswith('.webp'))

                orig_large_name = item.large_web_file.name
                # Calling build_media_item_variants again without force MUST skip reprocessing
                self.assertTrue(build_media_item_variants(item.pk, force=False))
                item.refresh_from_db()
                self.assertEqual(item.large_web_file.name, orig_large_name)

                # 4. Failed item shows clearly in album_manage and recovers via retry_media
                MediaItem.objects.filter(pk=item.pk).update(
                    processing_status=MediaItem.PROC_FAILED,
                    processing_error='Simulated transient decode failure',
                )
                mgr_fail = self.client.get(reverse('dashboard:album_manage', kwargs={'album_id': album.id}))
                self.assertContains(mgr_fail, 'Simulated transient decode failure')
                self.assertContains(mgr_fail, 'Retry Processing')

                retry_res = self.client.post(
                    reverse('dashboard:gallery_item_manage'),
                    {'action': 'retry_media', 'media_id': item.pk},
                    HTTP_X_REQUESTED_WITH='XMLHttpRequest',
                )
                self.assertEqual(retry_res.status_code, 200)
                item.refresh_from_db()
                self.assertEqual(item.processing_status, MediaItem.PROC_READY)
                self.assertEqual(item.processing_error, '')

                # 5. Status polling endpoint returns ready item cleanly
                st_res = self.client.get(
                    reverse('dashboard:album_media_status_ajax', kwargs={'album_id': album.id}) + f'?ids={item.pk}'
                )
                self.assertEqual(st_res.status_code, 200)
                self.assertEqual(st_res.json()['items'][0]['processing_status'], MediaItem.PROC_READY)

                # 6. Public album detail renders srcset, sizes, loading="lazy", and explicit width & height
                pub_res = self.client.get(reverse('gallery:album_detail', kwargs={'slug': album.slug}))
                self.assertEqual(pub_res.status_code, 200)
                self.assertContains(pub_res, 'srcset="')
                self.assertContains(pub_res, 'loading="lazy"')
                self.assertContains(pub_res, f'width="{item.width}"')
                self.assertContains(pub_res, f'height="{item.height}"')
        finally:
            shutil.rmtree(tmp_media, ignore_errors=True)

    def test_part3_inline_ajax_team_save_and_bulk_update_reorder(self):
        import json
        import time
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        from core.models import HeroSlide, TeamMember

        self.client.force_login(self.super_admin)
        tm = TeamMember.objects.create(name='Inline Leader', role='Coordinator', bio='Initial bio')

        # 1. Per-item inline AJAX save returns JSON in < 1.0s and updates only this record
        t0 = time.perf_counter()
        res_edit = self.client.post(
            reverse('dashboard:home_item_manage'),
            {
                'action': 'edit',
                'item_type': 'team',
                'item_id': tm.pk,
                'name': 'Inline Leader Updated',
                'role_title': 'Lead Coordinator',
                'bio': 'Updated inline via AJAX',
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        self.assertEqual(res_edit.status_code, 200)
        self.assertLess(elapsed_ms, 1000.0)
        body = res_edit.json()
        self.assertEqual(body['status'], 'success')
        self.assertEqual(body['item']['name'], 'Inline Leader Updated')
        self.assertEqual(body['item']['role'], 'Lead Coordinator')

        # 2. Re-submitting identical inline values returns noop without DB writes
        res_noop = self.client.post(
            reverse('dashboard:home_item_manage'),
            {
                'action': 'edit',
                'item_type': 'team',
                'item_id': tm.pk,
                'name': 'Inline Leader Updated',
                'role_title': 'Lead Coordinator',
                'bio': 'Updated inline via AJAX',
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(res_noop.status_code, 200)
        self.assertEqual(res_noop.json()['status'], 'noop')

        # 3. Reordering 10 slides uses bulk_update (constant queries, not 10 UPDATEs)
        slides = [HeroSlide.objects.create(title=f'Slide {i}', subtitle='Sub', order=i) for i in range(10)]
        rev_ids = [s.pk for s in reversed(slides)]
        with CaptureQueriesContext(connection) as ctx_reord:
            r_reord = self.client.post(
                reverse('dashboard:reorder_slides_ajax'),
                data=json.dumps({'order': rev_ids}),
                content_type='application/json',
            )
        self.assertEqual(r_reord.status_code, 200)
        # Session + user + profile + SELECT slides + 1 bulk UPDATE + AuditLog <= 8 queries (not 14+)
        self.assertLessEqual(len(ctx_reord), 9)

    def test_part4_and_5_constant_query_scaling_and_sub_second_targets(self):
        """
        Strict Part 4 & Part 5 regression guard:
        Fails if SQL query counts grow with data size OR if key pages/saves exceed 1.0 second.
        """
        import time
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        from core.models import HeroSlide, TeamMember, Testimonial
        from gallery.models import Album, MediaItem
        from notifications.models import Notification
        from programs.models import Program

        self.client.force_login(self.super_admin)

        # Put notification bell in steady-state (>=5 notifications) like a live dashboard
        Notification.objects.bulk_create([
            Notification(recipient=self.super_admin, title=f'Init {i}', message='Ready') for i in range(6)
        ])

        # Seed small baseline (N=2)
        for i in range(2):
            HeroSlide.objects.create(title=f'Hero Small {i}', subtitle='Sub', order=i, is_active=True)
            TeamMember.objects.create(name=f'Leader Small {i}', role='Lead', order=i, is_active=True)
            Testimonial.objects.create(author_name=f'Author {i}', author_role='Grad', quote='Great!', order=i, is_active=True)
            Program.objects.create(title=f'Prog Small {i}', track='ICT', summary='Sum', is_active=True, show_on_home=True, order=i)
            alb = Album.objects.create(title=f'Alb Small {i}', slug=f'alb-small-{i}', visibility=Album.VISIBILITY_PUBLIC, order=i)
            MediaItem.objects.create(album=alb, media_type=MediaItem.TYPE_PHOTO, caption='Pic')

        # Warm template loaders & session
        self.client.get(reverse('dashboard:home_settings'))
        self.client.get(reverse('dashboard:users'))
        self.client.get(reverse('dashboard:overview'))
        self.client.get(reverse('home'))

        # Measure small dataset query counts
        with CaptureQueriesContext(connection) as q_hs_small:
            r1 = self.client.get(reverse('dashboard:home_settings'))
        self.assertEqual(r1.status_code, 200)

        with CaptureQueriesContext(connection) as q_users_small:
            r2 = self.client.get(reverse('dashboard:users'))
        self.assertEqual(r2.status_code, 200)

        with CaptureQueriesContext(connection) as q_home_small:
            r3 = self.client.get(reverse('home'))
        self.assertEqual(r3.status_code, 200)

        # Scale up data 10x+ (add 25 slides, 25 team members, 20 users, 10 programs, 10 albums)
        HeroSlide.objects.bulk_create([
            HeroSlide(title=f'Hero Big {i}', subtitle='Sub', order=i + 10, is_active=True) for i in range(25)
        ])
        TeamMember.objects.bulk_create([
            TeamMember(name=f'Leader Big {i}', role='Board', order=i + 10, is_active=True) for i in range(25)
        ])
        for i in range(20):
            u = User.objects.create_user(username=f'scale_usr_{i}', email=f'su_{i}@example.invalid', password='Password123!')
            u.profile.status = Profile.STATUS_APPROVED
            u.profile.save(update_fields=['status'])
        for i in range(10):
            alb = Album.objects.create(title=f'Alb Big {i}', slug=f'alb-big-{i}', visibility=Album.VISIBILITY_PUBLIC, order=i + 10)
            MediaItem.objects.create(album=alb, media_type=MediaItem.TYPE_PHOTO, caption=f'Pic Big {i}')

        # Measure scaled dataset query counts + sub-1s timing
        t_hs = time.perf_counter()
        with CaptureQueriesContext(connection) as q_hs_big:
            r_hs_big = self.client.get(reverse('dashboard:home_settings'))
        hs_ms = (time.perf_counter() - t_hs) * 1000.0
        self.assertEqual(r_hs_big.status_code, 200)
        self.assertEqual(len(q_hs_big), len(q_hs_small))  # Queries MUST NOT grow!
        self.assertLess(hs_ms, 1000.0)
        self.assertTrue(r_hs_big.context['team_page'].has_other_pages())

        t_u = time.perf_counter()
        with CaptureQueriesContext(connection) as q_users_big:
            r_u_big = self.client.get(reverse('dashboard:users'))
        u_ms = (time.perf_counter() - t_u) * 1000.0
        self.assertEqual(r_u_big.status_code, 200)
        self.assertEqual(len(q_users_big), len(q_users_small))  # Queries MUST NOT grow!
        self.assertLess(u_ms, 1000.0)

        t_home = time.perf_counter()
        with CaptureQueriesContext(connection) as q_home_big:
            r_home_big = self.client.get(reverse('home'))
        home_ms = (time.perf_counter() - t_home) * 1000.0
        self.assertEqual(r_home_big.status_code, 200)
        self.assertEqual(len(q_home_big), len(q_home_small))  # Queries MUST NOT grow!
        self.assertLess(home_ms, 1000.0)

        t_ov = time.perf_counter()
        r_ov = self.client.get(reverse('dashboard:overview'))
        ov_ms = (time.perf_counter() - t_ov) * 1000.0
        self.assertEqual(r_ov.status_code, 200)
        self.assertLess(ov_ms, 1000.0)



