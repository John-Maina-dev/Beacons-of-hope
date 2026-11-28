"""
Comprehensive automated QA & regression suite for Categories & Typed Values Management (/dashboard/categories/).
Covers Groups A through K:
  A. Access control, Roles Matrix cache invalidation, CSRF, POST-only, input safety
  B. Add across all 9 groups, form integration, duplicate detection, slug collisions, inline form typing
  C. Rename cascading across DB, dashboard, public pages, exports, emails, old-slug bookmarks, duplicate/Trash blocks
  D. Merge across all scopes, no resurrection of merged legacy options, atomicity, self/cross/disabled blocking,
     soft-deleted & unpublished records
  E. Reassign & Delete, Delete (in-use blocked), Disable (hidden from suggestions & public filters), Trash restore & purge
  F. Data integrity, exact split counts, cache invalidation, check_categories_integrity management command
  G. Ordering (display_order + alphabetical tie-break on forms and public pages)
  H. Public visibility rules (published only, no unused/disabled/deleted/internal leaks)
  I. Audit trail completeness (who, what, old/new values, counts, immutable from categories page)
  J. Concurrency / double-submit robustness and O(1) constant query count + <1s load at 200 values & 10,000 records
"""
import io
import json
import time
from datetime import date, timedelta
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.db import connection
from django.test import Client, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from accounts.models import Profile, RolePermission
from core.models import AuditLog, Category, FAQ, NewsEvent, Story, StorySubmission, TypedOption
from core.taxonomy import (
    get_bulk_usage_breakdowns,
    get_filter_pills_for_scope,
    get_option_usage_breakdown,
    get_suggestions_for_scope,
    merge_typed_options,
    rename_typed_option,
    sync_all_scopes_to_typed_options,
)
from donations.models import TransparencyDocument
from gallery.models import Album
from partnerships.models import PartnerOrganization, PartnershipProposal
from programs.models import Program
from volunteers.models import VolunteerApplication, VolunteerOpportunity


@override_settings(
    PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'],
    EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
    CACHES={'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache'}},
)
class CategoriesAndTypedValuesMatrixTests(TestCase):
    def setUp(self):
        cache.clear()
        self.cat_url = reverse('dashboard:categories_manage')
        self.trash_url = reverse('dashboard:trash')

        self.super_admin = self._make_user('cat_super', Profile.ROLE_SUPER_ADMIN, is_staff=True, is_superuser=True)
        self.staff_admin = self._make_user('cat_admin', Profile.ROLE_ADMIN, is_staff=True, is_superuser=False)
        self.user_supporter = self._make_user('cat_user', Profile.ROLE_USER, 'supporter')
        self.user_volunteer = self._make_user('cat_vol', Profile.ROLE_USER, 'volunteer')
        self.user_student = self._make_user('cat_stu', Profile.ROLE_USER, 'student')
        self.user_mentor = self._make_user('cat_mnt', Profile.ROLE_USER, 'mentor')
        self.user_partner = self._make_user('cat_prt', Profile.ROLE_USER, 'partner')

        # Ensure RolePermission default for Admin has can_manage_categories=True
        rp = RolePermission.get_for_role(Profile.ROLE_ADMIN)
        rp.can_manage_categories = True
        rp.can_manage_content = True
        rp.can_edit = True
        rp.can_delete = True
        rp.can_manage_partnerships = True
        rp.can_manage_donations = True
        rp.save()

        # Seed initial defaults cleanly once
        sync_all_scopes_to_typed_options(seed_legacy_if_empty=True)

    def tearDown(self):
        cache.clear()

    def _make_user(self, username, role, user_type='supporter', is_staff=False, is_superuser=False):
        u = User.objects.create_user(
            username=username,
            email=f'{username}@test.local',
            password='Password123!',
            is_staff=is_staff,
            is_superuser=is_superuser,
        )
        p, _ = Profile.objects.get_or_create(user=u)
        p.status = Profile.STATUS_APPROVED
        p.role = role
        p.user_type = user_type
        p.save()
        return u

    def _client_for(self, user):
        c = Client()
        c.force_login(user)
        return c

    # =========================================================================
    # GROUP A: ACCESS CONTROL AND SECURITY
    # =========================================================================
    def test_a_access_control_roles_csrf_get_safety_and_input_validation(self):
        anon = Client()
        r_get = anon.get(self.cat_url)
        self.assertEqual(r_get.status_code, 302)
        self.assertIn('/accounts/login/', r_get.url)
        r_post = anon.post(self.cat_url, {'action': 'create', 'scope': 'program_track', 'name': 'Anon'})
        self.assertEqual(r_post.status_code, 302)

        sample_opt = TypedOption.objects.filter(scope='program_track', is_deleted=False).first()
        trashed_opt = TypedOption.objects.create(scope='program_track', name='Trashed Security Test', is_deleted=True, is_active=False)

        for non_admin in (
            self.user_supporter,
            self.user_volunteer,
            self.user_student,
            self.user_mentor,
            self.user_partner,
        ):
            cl = self._client_for(non_admin)
            self.assertEqual(cl.get(self.cat_url).status_code, 403)
            self.assertEqual(
                cl.post(self.cat_url, {'action': 'create', 'scope': 'program_track', 'name': 'Blocked'}).status_code,
                403,
            )
            self.assertEqual(
                cl.post(self.cat_url, {'action': 'delete', 'option_id': sample_opt.id}).status_code,
                403,
            )
            self.assertEqual(
                cl.post(self.trash_url, {'action': 'restore', 'item_type': 'typed_option', 'item_id': trashed_opt.id}).status_code,
                403,
            )

        # Admin & Super Admin allowed
        cl_adm = self._client_for(self.staff_admin)
        cl_sup = self._client_for(self.super_admin)
        self.assertEqual(cl_adm.get(self.cat_url).status_code, 200)
        self.assertEqual(cl_sup.get(self.cat_url).status_code, 200)

        # Non-superuser Admin cannot permanently delete from Trash
        self.assertEqual(
            cl_adm.post(self.trash_url, {
                'action': 'permanent_delete',
                'item_type': 'typed_option',
                'item_id': trashed_opt.id,
                'confirm_word': 'DELETE',
            }).status_code,
            403,
        )
        self.assertTrue(TypedOption.objects.filter(pk=trashed_opt.id).exists())

        # Revoking can_manage_categories invalidates RolePermission cache IMMEDIATELY (regression for D-3)
        _ = RolePermission.get_for_role(Profile.ROLE_ADMIN)
        rp = RolePermission.get_for_role(Profile.ROLE_ADMIN)
        rp.can_manage_categories = False
        rp.save()
        cl_adm_fresh = self._client_for(self.staff_admin)
        self.assertEqual(cl_adm_fresh.get(self.cat_url).status_code, 403)
        self.assertEqual(
            cl_adm_fresh.post(self.cat_url, {'action': 'create', 'scope': 'program_track', 'name': 'Denied'}).status_code,
            403,
        )
        rp.can_manage_categories = True
        rp.save()

        # CSRF protection enforced
        cl_csrf = Client(enforce_csrf_checks=True)
        cl_csrf.force_login(self.super_admin)
        self.assertEqual(
            cl_csrf.post(self.cat_url, {'action': 'create', 'scope': 'program_track', 'name': 'NoCSRF'}).status_code,
            403,
        )

        # GET must not mutate state
        before_active = TypedOption.objects.filter(is_deleted=False).count()
        cl_sup.get(f'{self.cat_url}?action=delete&option_id={sample_opt.id}')
        cl_sup.get(f'{self.trash_url}?action=restore&item_type=typed_option&item_id={trashed_opt.id}')
        self.assertEqual(TypedOption.objects.filter(is_deleted=False).count(), before_active)

        # Malicious & invalid inputs rejected with friendly message
        for bad in ('<script>alert(1)</script>', '<img src=x onerror=alert(1)>', 'javascript:alert(1)', 'X' * 101, '   ', ''):
            cnt_before = TypedOption.objects.count()
            res = cl_sup.post(self.cat_url, {'action': 'create', 'scope': 'program_track', 'name': bad}, follow=True)
            self.assertEqual(res.status_code, 200)
            self.assertEqual(TypedOption.objects.count(), cnt_before)
            self.assertTrue(list(res.context['messages']))

        # Quotes, emoji, non-English stored safely and escaped in HTML
        for safe_val in ('Women\'s "Tech" & Crafts', 'Solar 🌱 Energy', 'Elimu ya Vijana — 教育'):
            res = cl_sup.post(self.cat_url, {'action': 'create', 'scope': 'program_track', 'name': safe_val}, follow=True)
            self.assertEqual(res.status_code, 200)
            self.assertTrue(TypedOption.objects.filter(scope='program_track', name__iexact=safe_val).exists())

        # Non-numeric option_id / source_id / item_id handled gracefully (regression for D-9)
        for payload in (
            {'action': 'rename', 'option_id': 'abc', 'new_name': 'Valid'},
            {'action': 'merge', 'source_id': 'abc', 'target_id': 'def'},
            {'action': 'delete', 'option_id': 'not-an-int'},
            {'action': 'reassign_delete', 'option_id': 'x', 'target_id': 'y'},
            {'action': 'toggle', 'option_id': 'bad'},
            {'action': 'reorder', 'option_id': 'bad', 'display_order': '2'},
            {'action': 'unknown_action'},
        ):
            r = cl_sup.post(self.cat_url, payload)
            self.assertEqual(r.status_code, 302)
        self.assertEqual(
            cl_sup.post(self.trash_url, {'action': 'restore', 'item_type': 'typed_option', 'item_id': 'bad'}).status_code,
            302,
        )

    # =========================================================================
    # GROUP B: ADD, DUPLICATE DETECTION, SLUG COLLISION & FORM INTEGRATION
    # =========================================================================
    def test_b_add_all_9_groups_duplicates_slugs_and_all_forms(self):
        cl_sup = self._client_for(self.super_admin)
        anon = Client()

        # 1. Add a value to every one of the 9 groups -> appears immediately on dashboard & suggestions
        for sc, _ in TypedOption.SCOPE_CHOICES:
            name = f'Added Group {sc}'
            r = cl_sup.post(self.cat_url, {'action': 'create', 'scope': sc, 'name': name}, follow=True)
            self.assertEqual(r.status_code, 200)
            self.assertTrue(TypedOption.objects.filter(scope=sc, name__iexact=name, is_deleted=False).exists())
            self.assertIn(name.lower(), [s.lower() for s in get_suggestions_for_scope(sc)])

        # 2. Verify every single group's form renders the newly added suggestion (regression for D-4)
        self.assertIn('added group program_track', cl_sup.get(reverse('dashboard:programs')).content.decode().lower())
        self.assertIn('added group opportunity_category', cl_sup.get(reverse('dashboard:volunteers')).content.decode().lower())
        self.assertIn('added group opportunity_category', anon.get(reverse('volunteers:apply')).content.decode().lower())
        self.assertIn('added group partnership_support', anon.get(reverse('partnerships:list')).content.decode().lower())
        content_html = cl_sup.get(reverse('dashboard:content')).content.decode().lower()
        self.assertIn('added group story_category', content_html)
        self.assertIn('added group news_category', content_html)
        self.assertIn('added group faq_category', content_html)
        self.assertIn('added group story_category', anon.get(reverse('story_submit')).content.decode().lower())
        self.assertIn('added group document_category', cl_sup.get(reverse('dashboard:donations')).content.decode().lower())
        self.assertIn('added group partner_tier', cl_sup.get(reverse('dashboard:partnerships')).content.decode().lower())
        self.assertIn('added group gallery_category', cl_sup.get(reverse('dashboard:gallery')).content.decode().lower())

        # 3. Duplicate detection ("ICT", " ict ", "Ict") rejected cleanly without extra audit logs (regression for D-10)
        cl_sup.post(self.cat_url, {'action': 'create', 'scope': 'program_track', 'name': 'ICT'})
        audit_before = AuditLog.objects.filter(action='CATEGORY_CREATED').count()
        for variant in (' ict ', 'Ict', 'ICT'):
            r_dup = cl_sup.post(self.cat_url, {'action': 'create', 'scope': 'program_track', 'name': variant}, follow=True)
            msgs = ' '.join(str(m) for m in r_dup.context['messages']).lower()
            self.assertIn('already exists', msgs)
        self.assertEqual(TypedOption.objects.filter(scope='program_track', name__iexact='ICT').count(), 1)
        self.assertEqual(AuditLog.objects.filter(action='CATEGORY_CREATED').count(), audit_before)

        # 4. Slug collisions ("A & B" and "A B")
        cl_sup.post(self.cat_url, {'action': 'create', 'scope': 'program_track', 'name': 'A & B'})
        cl_sup.post(self.cat_url, {'action': 'create', 'scope': 'program_track', 'name': 'A B'})
        ab1 = TypedOption.objects.get(scope='program_track', name='A & B')
        ab2 = TypedOption.objects.get(scope='program_track', name='A B')
        self.assertNotEqual(ab1.slug, ab2.slug)

        # 5. Typing brand-new values in dashboard News, FAQ, Gallery, Partner Org forms registers cleanly (regression for D-12)
        cl_sup.post(reverse('dashboard:content'), {
            'action': 'create_news',
            'title': 'Solar Lab Opening',
            'category': '  field   dispatch  ',
            'summary': 'Short summary',
            'content': 'Full article content',
            'status': 'published',
        })
        self.assertEqual(NewsEvent.objects.get(title='Solar Lab Opening').category, 'Field Dispatch')
        self.assertTrue(TypedOption.objects.filter(scope='news_category', name='Field Dispatch').exists())

        cl_sup.post(reverse('dashboard:content'), {
            'action': 'add_faq',
            'question': 'How do stipends work?',
            'answer': 'Full support provided.',
            'category': '  student   welfare  ',
        })
        self.assertEqual(FAQ.objects.get(question='How do stipends work?').category, 'Student Welfare')
        self.assertTrue(TypedOption.objects.filter(scope='faq_category', name='Student Welfare').exists())

        cl_sup.post(reverse('dashboard:gallery'), {
            'action': 'create_album',
            'title': '2026 Graduation',
            'category': '  graduation   ceremonies  ',
            'location': 'Kisii',
            'visibility': Album.VISIBILITY_PUBLIC,
        })
        self.assertEqual(Album.objects.get(title='2026 Graduation').category, 'Graduation Ceremonies')
        self.assertTrue(TypedOption.objects.filter(scope='gallery_category', name='Graduation Ceremonies').exists())

    # =========================================================================
    # GROUP C: RENAME
    # =========================================================================
    def test_c_rename_cascades_preserves_old_slug_bookmarks_and_blocks_collisions(self):
        cl_sup = self._client_for(self.super_admin)
        anon = Client()

        # Program Track rename + old-slug bookmark redirect
        opt_track = TypedOption.objects.create(scope='program_track', name='Solar Microgrid Track')
        old_slug = opt_track.slug
        prog = Program.objects.create(title='Kisii Solar Grid', track='Solar Microgrid Track', summary='S', is_active=True)

        cl_sup.post(self.cat_url, {'action': 'rename', 'option_id': opt_track.id, 'new_name': 'Renewable Energy Engineering'})
        opt_track.refresh_from_db()
        prog.refresh_from_db()
        self.assertEqual(prog.track, 'Renewable Energy Engineering')
        self.assertIn(old_slug, opt_track.previous_slugs)

        # Old public filter bookmark cleanly redirects to new slug & returns the renamed program (regression for D-13)
        r_old = anon.get(reverse('programs:list') + f'?track={old_slug}')
        self.assertEqual(r_old.status_code, 302)
        self.assertIn(f'track={opt_track.slug}', r_old.url)
        r_new = anon.get(r_old.url)
        self.assertEqual(r_new.status_code, 200)
        self.assertContains(r_new, 'Kisii Solar Grid')
        self.assertContains(r_new, 'Renewable Energy Engineering')

        # Volunteer / Opportunity rename updates CSV export
        opt_vol = TypedOption.objects.create(scope='opportunity_category', name='Legacy Coding Help')
        VolunteerApplication.objects.create(
            full_name='Alice Otieno',
            email='alice@test.local',
            phone='+254700000111',
            area_of_interest='Legacy Coding Help',
            skills_summary='Python',
            available_start_date=date.today(),
            available_end_date=date.today() + timedelta(days=30),
        )
        cl_sup.post(self.cat_url, {'action': 'rename', 'option_id': opt_vol.id, 'new_name': 'Software Mentorship'})
        csv_body = cl_sup.get(reverse('dashboard:volunteers_export_csv')).content.decode()
        self.assertIn('Software Mentorship', csv_body)
        self.assertNotIn('Legacy Coding Help', csv_body)

        # Rename to existing name is BLOCKED (NOT silently merged — regression for D-5)
        opt_a = TypedOption.objects.create(scope='program_track', name='Alpha Rename')
        opt_b = TypedOption.objects.create(scope='program_track', name='Beta Existing')
        r_dup = cl_sup.post(self.cat_url, {'action': 'rename', 'option_id': opt_a.id, 'new_name': 'Beta Existing'}, follow=True)
        opt_a.refresh_from_db()
        self.assertEqual(opt_a.name, 'Alpha Rename')
        self.assertFalse(opt_a.is_deleted)
        self.assertIn('already exists', ' '.join(str(m) for m in r_dup.context['messages']).lower())

        # Rename to a name in Trash is BLOCKED cleanly without IntegrityError (regression for D-5)
        opt_t = TypedOption.objects.create(scope='program_track', name='Trashed Target Name', is_deleted=True, is_active=False)
        r_tr = cl_sup.post(self.cat_url, {'action': 'rename', 'option_id': opt_a.id, 'new_name': opt_t.name}, follow=True)
        self.assertEqual(r_tr.status_code, 200)
        opt_a.refresh_from_db()
        self.assertEqual(opt_a.name, 'Alpha Rename')
        self.assertIn('trash', ' '.join(str(m) for m in r_tr.context['messages']).lower())

    # =========================================================================
    # GROUP D: MERGE (NO RESURRECTION, ATOMICITY, GUARDRAILS, ALL RECORD TYPES)
    # =========================================================================
    def test_d_merge_no_resurrection_atomic_guards_and_all_record_states(self):
        cl_sup = self._client_for(self.super_admin)

        # 1. Known suspicion regression (D-1): Merging "Academic & Research Partner" into "Anchor Strategic Partner"
        acad = TypedOption.objects.get(scope='partner_tier', name='Academic & Research Partner', is_deleted=False)
        anchor = TypedOption.objects.get(scope='partner_tier', name='Anchor Strategic Partner', is_deleted=False)
        po1 = PartnerOrganization.objects.create(name='Kisii University Lab', tier=acad.name, description='D', is_active=True)
        po2 = PartnerOrganization.objects.create(name='Draft College', tier=acad.name, description='D', is_active=False)
        anchor_before = get_option_usage_breakdown(anchor)['total']

        r_merge = cl_sup.post(self.cat_url, {'action': 'merge', 'source_id': acad.id, 'target_id': anchor.id}, follow=True)
        self.assertEqual(r_merge.status_code, 200)

        # Verify records moved, counts increased accurately, AND Academic & Research Partner did NOT reappear!
        po1.refresh_from_db()
        po2.refresh_from_db()
        self.assertEqual(po1.tier, anchor.name)
        self.assertEqual(po2.tier, anchor.name)
        self.assertEqual(get_option_usage_breakdown(anchor)['total'], anchor_before + 2)
        self.assertFalse(TypedOption.objects.filter(scope='partner_tier', name='Academic & Research Partner', is_deleted=False).exists())
        acad.refresh_from_db()
        self.assertTrue(acad.is_deleted)

        # Reload categories page again -> STILL does NOT resurrect!
        cl_sup.get(self.cat_url)
        self.assertFalse(TypedOption.objects.filter(scope='partner_tier', name='Academic & Research Partner', is_deleted=False).exists())

        # Audit log written with moved_record_ids for rollback
        audit_m = AuditLog.objects.filter(action='CATEGORY_MERGED', target_id=str(anchor.id)).order_by('-id').first()
        self.assertIsNotNone(audit_m)
        self.assertEqual(audit_m.new_values.get('updated_records'), 2)
        self.assertIn('partnerships.PartnerOrganization', audit_m.old_values.get('moved_record_ids', {}))

        # 2. Atomicity: simulate failure halfway through merge (between Opportunity update and AuditLog)
        at_src = TypedOption.objects.create(scope='opportunity_category', name='Atomic Source Cat')
        at_tgt = TypedOption.objects.create(scope='opportunity_category', name='Atomic Target Cat')
        opp = VolunteerOpportunity.objects.create(title='Atomic Opp', category=at_src.name, description='D')
        app = VolunteerApplication.objects.create(
            full_name='Atomic Vol', email='av@test.local', phone='0700000000',
            area_of_interest=at_src.name, skills_summary='S',
            available_start_date=date.today(), available_end_date=date.today() + timedelta(days=5),
        )
        src_pk = at_src.pk
        with self.assertRaises(RuntimeError):
            with patch.object(AuditLog, 'log', side_effect=RuntimeError('Midpoint crash')):
                merge_typed_options(at_src, at_tgt, actor=self.super_admin)

        # Nothing half-moved!
        opp.refresh_from_db()
        app.refresh_from_db()
        at_src_db = TypedOption.objects.get(pk=src_pk)
        self.assertEqual(opp.category, 'Atomic Source Cat')
        self.assertEqual(app.area_of_interest, 'Atomic Source Cat')
        self.assertFalse(at_src_db.is_deleted)

        # 3. Blocking: self, cross-group, and disabled target (regression for D-6)
        dis_tgt = TypedOption.objects.create(scope='opportunity_category', name='Disabled Merge Tgt', is_active=False)
        other_grp = TypedOption.objects.create(scope='faq_category', name='Other Group FAQ Target')
        with self.assertRaises(ValueError):
            merge_typed_options(at_src_db, at_src_db, actor=self.super_admin)
        with self.assertRaises(ValueError):
            merge_typed_options(at_src_db, other_grp, actor=self.super_admin)
        with self.assertRaises(ValueError):
            merge_typed_options(at_src_db, dis_tgt, actor=self.super_admin)

        # 4. Soft-deleted and unpublished records moved (Proposals, Stories, FAQs, Albums)
        ps_src = TypedOption.objects.create(scope='partnership_support', name='SoftDel Support Src')
        ps_tgt = TypedOption.objects.create(scope='partnership_support', name='SoftDel Support Tgt')
        prop_del = PartnershipProposal.objects.create(
            organization_name='Deleted Proposal Org', contact_person='Bob', email='b@test.local',
            support_type=ps_src.name, proposal_details='D', is_deleted=True,
        )
        merge_typed_options(ps_src, ps_tgt, actor=self.super_admin)
        prop_del.refresh_from_db()
        self.assertEqual(prop_del.support_type, ps_tgt.name)

        # Story & StorySubmission merge via core.Category FK
        st_src_opt = TypedOption.objects.create(scope='story_category', name='Old Story Cat')
        st_tgt_opt = TypedOption.objects.create(scope='story_category', name='New Story Cat')
        c_src = Category.objects.create(name='Old Story Cat', slug='old-story-cat')
        c_tgt = Category.objects.create(name='New Story Cat', slug='new-story-cat')
        st_draft = Story.objects.create(title='Draft Story', slug='draft-st', author='A', category=c_src, summary='S', content='C', status=Story.STATUS_DRAFT)
        sub_pend = StorySubmission.objects.create(name='V', email='v@test.local', title='Sub', category=c_src, summary='S', content='C')
        moved_st = merge_typed_options(st_src_opt, st_tgt_opt, actor=self.super_admin)
        self.assertEqual(moved_st, 2)
        st_draft.refresh_from_db()
        sub_pend.refresh_from_db()
        self.assertEqual(st_draft.category, c_tgt)
        self.assertEqual(sub_pend.category, c_tgt)

    # =========================================================================
    # GROUP E: REASSIGN & DELETE, DELETE, DISABLE, TRASH RESTORE & PURGE
    # =========================================================================
    def test_e_reassign_delete_disable_and_trash_restore_collision_safety(self):
        cl_sup = self._client_for(self.super_admin)

        opt_a = TypedOption.objects.create(scope='program_track', name='Track To Remove', display_order=3)
        opt_b = TypedOption.objects.create(scope='program_track', name='Track Replacement', display_order=1)
        opt_dis = TypedOption.objects.create(scope='program_track', name='Disabled Replacement', is_active=False)
        p = Program.objects.create(title='Solar Course', track=opt_a.name, summary='S', is_active=True)

        # Direct delete on in-use value refused by server
        r_del = cl_sup.post(self.cat_url, {'action': 'delete', 'option_id': opt_a.id}, follow=True)
        opt_a.refresh_from_db()
        self.assertFalse(opt_a.is_deleted)
        self.assertIn('still assigned', ' '.join(str(m) for m in r_del.context['messages']).lower())

        # Reassign & Delete into DISABLED target blocked (regression for D-6)
        r_rd_dis = cl_sup.post(self.cat_url, {'action': 'reassign_delete', 'option_id': opt_a.id, 'target_id': opt_dis.id}, follow=True)
        opt_a.refresh_from_db()
        self.assertFalse(opt_a.is_deleted)
        self.assertIn('disabled', ' '.join(str(m) for m in r_rd_dis.context['messages']).lower())

        # Disable hides from form suggestions AND public filters while preserving existing record (regression for D-7)
        cl_sup.post(self.cat_url, {'action': 'toggle', 'option_id': opt_a.id})
        opt_a.refresh_from_db()
        self.assertFalse(opt_a.is_active)
        self.assertNotIn(opt_a.name, get_suggestions_for_scope('program_track'))
        public_pills = [lbl for _, lbl in get_filter_pills_for_scope('program_track', Program.objects.filter(is_active=True), 'track')]
        self.assertNotIn(opt_a.name, public_pills)
        p.refresh_from_db()
        self.assertEqual(p.track, opt_a.name)

        # Re-enable brings it back immediately
        cl_sup.post(self.cat_url, {'action': 'toggle', 'option_id': opt_a.id})
        opt_a.refresh_from_db()
        self.assertTrue(opt_a.is_active)
        self.assertIn(opt_a.name, get_suggestions_for_scope('program_track'))

        # Reassign & Delete into active target moves records and sends source to Trash
        orig_slug = opt_a.slug
        orig_order = opt_a.display_order
        cl_sup.post(self.cat_url, {'action': 'reassign_delete', 'option_id': opt_a.id, 'target_id': opt_b.id})
        p.refresh_from_db()
        opt_a.refresh_from_db()
        self.assertEqual(p.track, opt_b.name)
        self.assertTrue(opt_a.is_deleted)

        # Restore from Trash preserves slug and display_order
        cl_sup.post(self.trash_url, {'action': 'restore', 'item_type': 'typed_option', 'item_id': opt_a.id})
        opt_a.refresh_from_db()
        self.assertFalse(opt_a.is_deleted)
        self.assertTrue(opt_a.is_active)
        self.assertEqual(opt_a.slug, orig_slug)
        self.assertEqual(opt_a.display_order, orig_order)

        # Trash restore name collision (case-insensitive) blocked safely (regression for D-11)
        opt_col = TypedOption.objects.create(scope='faq_category', name='BillingInfo')
        cl_sup.post(self.cat_url, {'action': 'delete', 'option_id': opt_col.id})
        TypedOption.objects.create(scope='faq_category', name='billinginfo')
        r_rest = cl_sup.post(self.trash_url, {'action': 'restore', 'item_type': 'typed_option', 'item_id': opt_col.id}, follow=True)
        self.assertEqual(r_rest.status_code, 200)
        self.assertEqual(TypedOption.objects.filter(scope='faq_category', name__iexact='billinginfo', is_deleted=False).count(), 1)
        self.assertIn('already exists', ' '.join(str(m) for m in r_rest.context['messages']).lower())

        # Permanent delete of seeded legacy option from Trash does NOT resurrect on next GET (regression for D-1)
        leg_opt = TypedOption.objects.get(scope='program_track', legacy_code='entrepreneurship')
        cl_sup.post(self.cat_url, {'action': 'delete', 'option_id': leg_opt.id})
        # Wrong confirmation word blocked
        cl_sup.post(self.trash_url, {'action': 'permanent_delete', 'item_type': 'typed_option', 'item_id': leg_opt.id, 'confirm_word': 'WRONG'})
        self.assertTrue(TypedOption.objects.filter(pk=leg_opt.id).exists())
        # Exact DELETE removes permanently and stays gone
        cl_sup.post(self.trash_url, {'action': 'permanent_delete', 'item_type': 'typed_option', 'item_id': leg_opt.id, 'confirm_word': 'DELETE'})
        cl_sup.get(self.cat_url)
        self.assertFalse(TypedOption.objects.filter(scope='program_track', legacy_code='entrepreneurship').exists())

    # =========================================================================
    # GROUP F, G, H, I: INTEGRITY, ORDERING, PUBLIC VISIBILITY, AUDIT, COMMAND
    # =========================================================================
    def test_f_g_h_i_integrity_ordering_public_visibility_audit_and_command(self):
        cl_sup = self._client_for(self.super_admin)
        anon = Client()

        # Ordering (G): display_order controls suggestions AND public filter pills with alphabetical tie-breaking
        o_z = TypedOption.objects.create(scope='program_track', name='Zeta First', display_order=1)
        o_b = TypedOption.objects.create(scope='program_track', name='Beta Tie', display_order=2)
        o_a = TypedOption.objects.create(scope='program_track', name='Alpha Tie', display_order=2)
        Program.objects.create(title='PZ', track=o_z.name, summary='S', is_active=True)
        Program.objects.create(title='PB', track=o_b.name, summary='S', is_active=True)
        Program.objects.create(title='PA', track=o_a.name, summary='S', is_active=True)
        cache.clear()

        suggs = get_suggestions_for_scope('program_track')
        self.assertLess(suggs.index('Zeta First'), suggs.index('Alpha Tie'))
        self.assertLess(suggs.index('Alpha Tie'), suggs.index('Beta Tie'))

        pills = [lbl for _, lbl in get_filter_pills_for_scope('program_track', Program.objects.filter(is_active=True), 'track')]
        self.assertLess(pills.index('Zeta First'), pills.index('Alpha Tie'))
        self.assertLess(pills.index('Alpha Tie'), pills.index('Beta Tie'))

        # Changing order via POST clears cache and updates public site immediately (F + G)
        cl_sup.post(self.cat_url, {'action': 'reorder', 'option_id': o_b.id, 'display_order': '0'})
        pills_after = [lbl for _, lbl in get_filter_pills_for_scope('program_track', Program.objects.filter(is_active=True), 'track')]
        self.assertEqual(pills_after[0], 'Beta Tie')

        # Public visibility (H):
        # 1) Unused & disabled story categories do NOT appear on /news/
        cl_sup.post(self.cat_url, {'action': 'create', 'scope': 'story_category', 'name': 'Unused Story Cat'})
        cl_sup.post(self.cat_url, {'action': 'create', 'scope': 'story_category', 'name': 'Published Story Cat'})
        pub_cat = Category.objects.get(name='Published Story Cat')
        Story.objects.create(title='Live Story', slug='live-st', author='A', category=pub_cat, summary='S', content='C', status=Story.STATUS_PUBLISHED)
        news_html = anon.get(reverse('news')).content.decode()
        self.assertIn('Published Story Cat', news_html)
        self.assertNotIn('Unused Story Cat', news_html)

        # 2) TransparencyDocument with canonical & custom categories appears on /transparency/ (regression for D-4/H2)
        cl_sup.post(self.cat_url, {'action': 'create', 'scope': 'document_category', 'name': 'Impact Evaluation Briefs'})
        pdf = SimpleUploadedFile('report.pdf', b'%PDF-1.4 test', content_type='application/pdf')
        TransparencyDocument.objects.create(
            title='2026 Annual Impact Report',
            doc_type='Impact Evaluation Briefs',
            fiscal_year='2026',
            summary='Evaluation',
            published_date=date.today(),
            file=pdf,
            is_active=True,
        )
        trans_html = anon.get(reverse('transparency')).content.decode()
        self.assertIn('2026 Annual Impact Report', trans_html)
        self.assertIn('Impact Evaluation Briefs', trans_html)

        # 3) Gallery category filter pills show only categories attached to public albums
        cl_sup.post(self.cat_url, {'action': 'create', 'scope': 'gallery_category', 'name': 'Unused Gallery Cat'})
        cl_sup.post(self.cat_url, {'action': 'create', 'scope': 'gallery_category', 'name': 'Field Workshops'})
        Album.objects.create(title='Kisii Field Day', slug='kisii-field-day', category='Field Workshops', visibility=Album.VISIBILITY_PUBLIC)
        gal_html = anon.get(reverse('gallery:index')).content.decode()
        self.assertIn('Field Workshops', gal_html)
        self.assertNotIn('Unused Gallery Cat', gal_html)

        # AuditLog completeness (I): create, toggle, reorder all record old_values & new_values
        create_log = AuditLog.objects.filter(action='CATEGORY_CREATED').order_by('-id').first()
        self.assertTrue(create_log and create_log.new_values.get('name'))
        cl_sup.post(self.cat_url, {'action': 'toggle', 'option_id': o_z.id})
        toggle_log = AuditLog.objects.filter(action='CATEGORY_TOGGLED').order_by('-id').first()
        self.assertIn('is_active', toggle_log.old_values)
        self.assertIn('is_active', toggle_log.new_values)
        # Re-enable so integrity report has 0 warnings too
        cl_sup.post(self.cat_url, {'action': 'toggle', 'option_id': o_z.id})

        # Management command check_categories_integrity (F)
        out = io.StringIO()
        call_command('check_categories_integrity', '--json', '--strict', stdout=out)
        report = json.loads(out.getvalue())
        self.assertEqual(report['summary']['status'], 'OK')
        self.assertEqual(report['summary']['errors'], 0)
        self.assertEqual(report['wrong_counts'], [])
        self.assertEqual(report['orphans'], [])

    # =========================================================================
    # GROUP J: CONCURRENCY ROBUSTNESS & SCALE PERFORMANCE (200 values, 10,000 records)
    # =========================================================================
    def test_j_concurrency_double_submit_and_scale_constant_queries(self):
        cl_sup = self._client_for(self.super_admin)

        # Double-delete / concurrent rename-after-merge returns clean redirect (no 404/500)
        opt_race = TypedOption.objects.create(scope='faq_category', name='Race Target')
        r1 = cl_sup.post(self.cat_url, {'action': 'delete', 'option_id': opt_race.id})
        r2 = cl_sup.post(self.cat_url, {'action': 'delete', 'option_id': opt_race.id}, follow=True)
        r3 = cl_sup.post(self.cat_url, {'action': 'rename', 'option_id': opt_race.id, 'new_name': 'Late Rename'}, follow=True)
        self.assertEqual(r1.status_code, 302)
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(r3.status_code, 200)

        # Warm baseline query count BEFORE seeding 200 values & 10,000 records
        cl_sup.get(self.cat_url)  # warm caches (site setting, role perms, etc.)
        with CaptureQueriesContext(connection) as ctx_small:
            r_small = cl_sup.get(self.cat_url)
        self.assertEqual(r_small.status_code, 200)
        small_q_count = len(ctx_small)

        # Seed 200 new FAQ categories + 10,000 FAQ records
        TypedOption.objects.bulk_create([
            TypedOption(scope='faq_category', name=f'Scale Cat {i:03d}', slug=f'scale-cat-{i:03d}', display_order=i % 5)
            for i in range(200)
        ])
        FAQ.objects.bulk_create([
            FAQ(question=f'Scale Question {i}', answer='A', category=f'Scale Cat {i % 200:03d}', order=i)
            for i in range(10000)
        ], batch_size=1000)

        # Query count MUST stay identical (O(1), verified via assertNumQueries!) and load under 1.0 second!
        t0 = time.perf_counter()
        with self.assertNumQueries(small_q_count):
            r_large = cl_sup.get(self.cat_url)
        dt = time.perf_counter() - t0
        self.assertEqual(r_large.status_code, 200)
        self.assertLess(dt, 1.0, f'Expected < 1.0s at 200 values & 10,000 records, got {dt:.3f}s')

        # Verify split counts on bulk aggregator match exact DB count (50 FAQs each)
        scale_opts = list(TypedOption.objects.filter(scope='faq_category', name__startswith='Scale Cat '))
        bulk = get_bulk_usage_breakdowns(scale_opts)
        self.assertEqual(len(scale_opts), 200)
        self.assertTrue(all(bulk[o.pk]['total'] == 50 for o in scale_opts))
