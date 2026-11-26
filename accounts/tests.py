from datetime import timedelta

from django.contrib.auth.models import User
from django.core import mail
from django.core.cache import cache
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import Profile


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class Phase2RolesAndAuthTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = Client()
        self.admin_user = User.objects.create_superuser(
            username='admin_boss',
            email='boss@beaconsofhope.org',
            password='AdminPassword123!',
        )
        self.admin_user.profile.status = Profile.STATUS_APPROVED
        self.admin_user.profile.role = Profile.ROLE_SUPER_ADMIN
        self.admin_user.profile.save()

    def tearDown(self):
        cache.clear()

    def test_registration_creates_pending_user_and_sends_emails(self):
        mail.outbox.clear()
        res = self.client.post(reverse('accounts:register'), {
            'username': 'new_member',
            'email': 'member@example.com',
            'first_name': 'Grace',
            'last_name': 'Nyaboke',
            'phone': '+254700000001',
            'interest': 'Trainee',
            'password': 'StrongPassword123!',
            'password_confirm': 'StrongPassword123!',
        })
        self.assertEqual(res.status_code, 302)
        self.assertIn('/accounts/awaiting-approval/', res.url)

        user = User.objects.get(username='new_member')
        self.assertEqual(user.profile.status, Profile.STATUS_PENDING)
        self.assertEqual(user.profile.role, Profile.ROLE_USER)
        # Registration email to user + alert email to admin
        recipients = [email for msg in mail.outbox for email in msg.to]
        self.assertIn('member@example.com', recipients)
        self.assertIn('boss@beaconsofhope.org', recipients)

    def test_pending_user_cannot_login_or_access_portal(self):
        user = User.objects.create_user(
            username='pending_user',
            email='pending@example.com',
            password='StrongPassword123!',
        )
        self.assertEqual(user.profile.status, Profile.STATUS_PENDING)

        login_res = self.client.post(reverse('accounts:login'), {
            'username': 'pending_user',
            'password': 'StrongPassword123!',
        })
        self.assertEqual(login_res.status_code, 403)
        self.assertContains(login_res, 'Awaiting Administrator Approval', status_code=403)

        # Ensure not authenticated
        portal_res = self.client.get(reverse('accounts:portal'))
        self.assertEqual(portal_res.status_code, 302)
        self.assertIn('/accounts/login/', portal_res.url)

    def test_approved_regular_user_can_access_portal_but_not_admin_dashboard(self):
        user = User.objects.create_user(
            username='approved_user',
            email='approved@example.com',
            password='StrongPassword123!',
        )
        user.profile.mark_approved(actor=self.admin_user)

        login_res = self.client.post(reverse('accounts:login'), {
            'username': 'approved@example.com',  # Login via email also works
            'password': 'StrongPassword123!',
            'remember_me': 'on',
        })
        self.assertEqual(login_res.status_code, 302)
        self.assertIn(reverse('accounts:portal'), login_res.url)
        # Remember me sets non-zero expiry
        self.assertGreater(self.client.session.get_expiry_age(), 3600)

        portal_res = self.client.get(reverse('accounts:portal'))
        self.assertEqual(portal_res.status_code, 200)
        self.assertContains(portal_res, 'Overview')

        profile_res = self.client.get(reverse('accounts:portal') + '?tab=profile')
        self.assertEqual(profile_res.status_code, 200)
        self.assertContains(profile_res, 'Profile Details')

        # Server-side RBAC: regular approved user gets 403 on dashboard
        dash_res = self.client.get(reverse('dashboard:overview'))
        self.assertEqual(dash_res.status_code, 403)
        users_res = self.client.get(reverse('dashboard:users'))
        self.assertEqual(users_res.status_code, 403)

    def test_middleware_kicks_out_newly_suspended_user(self):
        user = User.objects.create_user(
            username='active_user',
            email='active@example.com',
            password='StrongPassword123!',
        )
        user.profile.mark_approved(actor=self.admin_user)
        self.client.login(username='active_user', password='StrongPassword123!')

        # Admin suspends user while user has an active session
        user.profile.mark_suspended()
        res = self.client.get(reverse('accounts:portal'))
        self.assertEqual(res.status_code, 302)
        self.assertIn('/accounts/awaiting-approval/?status=suspended', res.url)

    def test_admin_can_approve_reject_and_send_single_use_reset_link(self):
        pending = User.objects.create_user(
            username='applicant1',
            email='applicant1@example.com',
            password='StrongPassword123!',
        )
        self.client.login(username='admin_boss', password='AdminPassword123!')

        # Approve user via dashboard
        mail.outbox.clear()
        res = self.client.post(reverse('dashboard:users'), {
            'user_id': pending.pk,
            'action': 'approve',
        })
        self.assertEqual(res.status_code, 302)
        pending.refresh_from_db()
        self.assertEqual(pending.profile.status, Profile.STATUS_APPROVED)
        self.assertTrue(any('Approved' in m.subject for m in mail.outbox))

        # Send reset link via dashboard
        mail.outbox.clear()
        self.assertIsNone(pending.profile.last_reset_sent_at)
        res = self.client.post(reverse('dashboard:users'), {
            'user_id': pending.pk,
            'action': 'send_reset',
        })
        self.assertEqual(res.status_code, 302)
        pending.refresh_from_db()
        self.assertIsNotNone(pending.profile.last_reset_sent_at)
        self.assertEqual(len(mail.outbox), 1)

        # Extract single-use reset URL from email and verify it works once and fails on reuse
        body = mail.outbox[0].body
        reset_path = [line.strip() for line in body.splitlines() if '/accounts/reset/' in line][0]
        get_res = self.client.get(reset_path, follow=True)
        self.assertEqual(get_res.status_code, 200)
        set_password_url = get_res.redirect_chain[-1][0]
        confirm_res = self.client.post(set_password_url, {
            'new_password1': 'BrandNewPassword123!',
            'new_password2': 'BrandNewPassword123!',
        }, follow=True)
        self.assertEqual(confirm_res.status_code, 200)
        self.assertContains(confirm_res, 'Password Reset Complete')

        # Reusing the same link should show invalid/expired link
        reuse_res = self.client.get(reset_path)
        self.assertContains(reuse_res, 'Expired or Invalid Link')

    def test_login_and_password_reset_rate_limiting(self):
        # 5 allowed login POSTs per minute; 6th returns 429
        for _ in range(5):
            r = self.client.post(reverse('accounts:login'), {
                'username': 'nobody',
                'password': 'wrong',
            })
            self.assertEqual(r.status_code, 401)
        limited_res = self.client.post(reverse('accounts:login'), {
            'username': 'nobody',
            'password': 'wrong',
        })
        self.assertEqual(limited_res.status_code, 429)

        # Reset rate limit
        cache.clear()
        for _ in range(5):
            r = self.client.post(reverse('accounts:password_reset'), {'email': 'noone@example.com'})
            self.assertEqual(r.status_code, 302)
        limited_reset = self.client.post(reverse('accounts:password_reset'), {'email': 'noone@example.com'})
        self.assertEqual(limited_reset.status_code, 429)

    def test_gdpr_data_export_json_format(self):
        """Verify GDPR Article 20 personal data archive generation."""
        user = User.objects.create_user(
            username='gdpr_user',
            email='gdpr@example.com',
            password='TestPassword123!',
        )
        user.profile.status = Profile.STATUS_APPROVED
        user.profile.save()

        self.client.force_login(user)
        res = self.client.get(reverse('accounts:export_data'))
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res['Content-Type'], 'application/json')
        self.assertIn('beacons_personal_data_gdpr_user.json', res['Content-Disposition'])

        import json
        payload = json.loads(res.content)
        self.assertEqual(payload['user_account']['username'], 'gdpr_user')
        self.assertEqual(payload['user_account']['email'], 'gdpr@example.com')
        self.assertIn('profile_details', payload)

    def test_gdpr_account_deletion_with_password_and_safeguards(self):
        """Verify GDPR Article 17 self-deletion with password challenge."""
        user = User.objects.create_user(
            username='delete_me',
            email='del@example.com',
            password='DeletePassword123!',
        )
        user.profile.status = Profile.STATUS_APPROVED
        user.profile.save()

        self.client.force_login(user)

        # 1. Wrong password rejected
        wrong_res = self.client.post(reverse('accounts:delete_account'), {'password': 'WrongPassword!'}, follow=True)
        self.assertTrue(User.objects.filter(username='delete_me').exists())

        # 2. Correct password executes deletion
        del_res = self.client.post(reverse('accounts:delete_account'), {'password': 'DeletePassword123!'}, follow=True)
        self.assertEqual(del_res.status_code, 200)
        self.assertFalse(User.objects.filter(username='delete_me').exists())

        # 3. Sole superadmin cannot self-delete
        self.client.force_login(self.admin_user)
        sole_res = self.client.post(reverse('accounts:delete_account'), {'password': 'AdminPassword123!'}, follow=True)
        self.assertTrue(User.objects.filter(username='admin_boss').exists())
        self.assertContains(sole_res, 'sole active Super Admin')


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class SessionInactivityTimeoutTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = Client()
        self.user = User.objects.create_user(
            username='idle_tester',
            email='idle@beaconsofhope.org',
            password='IdlePassword123!',
        )
        self.user.profile.status = Profile.STATUS_APPROVED
        self.user.profile.role = Profile.ROLE_USER
        self.user.profile.save()

        self.superadmin = User.objects.create_superuser(
            username='super_idle',
            email='super_idle@beaconsofhope.org',
            password='SuperPassword123!',
        )
        self.superadmin.profile.status = Profile.STATUS_APPROVED
        self.superadmin.profile.role = Profile.ROLE_SUPER_ADMIN
        self.superadmin.profile.save()

    def test_session_expires_after_timeout_and_shows_message(self):
        import time

        self.client.post(reverse('accounts:login'), {
            'username': 'idle_tester',
            'password': 'IdlePassword123!',
            'remember_me': 'on',
        })
        # Modal is rendered on authenticated pages
        portal_ok = self.client.get(reverse('accounts:portal'))
        self.assertEqual(portal_ok.status_code, 200)
        self.assertContains(portal_ok, 'bohnIdleTimeoutModal')
        self.assertContains(portal_ok, 'You will be signed out in')

        # Simulate 16 minutes of inactivity (> 15 min default)
        session = self.client.session
        session['last_activity'] = time.time() - (16 * 60)
        session.save()

        expired_res = self.client.get(reverse('accounts:portal'), follow=True)
        self.assertEqual(expired_res.status_code, 200)
        self.assertIn(reverse('accounts:login'), expired_res.redirect_chain[-1][0])
        self.assertContains(expired_res, 'You were signed out after 15 minutes of inactivity.')

    def test_real_activity_extends_session_and_passive_polling_does_not(self):
        import time
        from decimal import Decimal
        from donations.models import Donation

        self.client.force_login(self.user)
        # Initial request sets last_activity
        self.client.get(reverse('accounts:portal'))
        past_ts = time.time() - 300  # 5 minutes ago
        session = self.client.session
        session['last_activity'] = past_ts
        session.save()

        # 1. Passive request with X-Passive-Request: 1 must NOT update last_activity
        self.client.get(
            reverse('accounts:portal'),
            HTTP_X_PASSIVE_REQUEST='1',
        )
        self.assertAlmostEqual(self.client.session['last_activity'], past_ts, places=1)

        # 2. Passive donation status polling endpoint must NOT update last_activity
        d = Donation.objects.create(
            donor_name='Poll Donor',
            donor_email='poll@test.org',
            amount=Decimal('100.00'),
            currency=Donation.KES,
            payment_method=Donation.MPESA,
            status=Donation.STATUS_PENDING,
        )
        self.client.get(reverse('donations:poll_status', kwargs={'reference': d.transaction_reference}))
        self.assertAlmostEqual(self.client.session['last_activity'], past_ts, places=1)

        # 3. Real user navigation updates last_activity
        self.client.get(reverse('accounts:portal'))
        self.assertGreater(self.client.session['last_activity'], past_ts + 200)

        # 4. Stay signed in (keep-alive endpoint) updates last_activity
        session = self.client.session
        session['last_activity'] = past_ts
        session.save()
        ka_res = self.client.post(reverse('accounts:keep_alive'), HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(ka_res.status_code, 200)
        self.assertTrue(ka_res.json()['ok'])
        self.assertGreater(self.client.session['last_activity'], past_ts + 200)

    def test_ajax_returns_401_json_after_expiry(self):
        import time

        self.client.force_login(self.user)
        self.client.get(reverse('accounts:portal'))
        session = self.client.session
        session['last_activity'] = time.time() - (20 * 60)
        session.save()

        ajax_res = self.client.get(
            reverse('accounts:portal'),
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
            HTTP_ACCEPT='application/json',
        )
        self.assertEqual(ajax_res.status_code, 401)
        data = ajax_res.json()
        self.assertFalse(data['authenticated'])
        self.assertTrue(data['expired'])
        self.assertIn('15 minutes of inactivity', data['message'])

    def test_timeout_setting_and_site_setting_override_respected(self):
        import time
        from core.models import SiteSetting

        self.client.force_login(self.superadmin)
        # Override via SiteSetting to 5 minutes
        setting = SiteSetting.get_solo()
        setting.session_idle_timeout_minutes = 5
        setting.save()

        dash_res = self.client.get(reverse('dashboard:overview'))
        self.assertEqual(dash_res.status_code, 200)
        self.assertContains(dash_res, 'data-timeout-seconds="300"')

        # 6 minutes idle (> 5 min override) expires session
        session = self.client.session
        session['last_activity'] = time.time() - (6 * 60)
        session.save()

        exp_res = self.client.get(reverse('dashboard:overview'), follow=True)
        self.assertIn(reverse('accounts:login'), exp_res.redirect_chain[-1][0])
        self.assertContains(exp_res, 'You were signed out after 5 minutes of inactivity.')

    def test_anonymous_donation_and_mpesa_callback_unaffected(self):
        import json
        from decimal import Decimal
        from donations.models import Donation, MpesaTransaction, PaymentIntegrationConfig

        # Anonymous GET /donate/ works
        anon_res = self.client.get(reverse('donations:donate'))
        self.assertEqual(anon_res.status_code, 200)
        self.assertNotContains(anon_res, 'bohnIdleTimeoutModal')

        # M-Pesa callback works without any session
        cfg = PaymentIntegrationConfig.get_solo()
        cfg.set_mpesa_callback_token('cb_token_idle_test')
        cfg.save()
        d = Donation.objects.create(
            donor_name='Callback Donor',
            donor_email='cb@test.org',
            amount=Decimal('500.00'),
            currency=Donation.KES,
            payment_method=Donation.MPESA,
            status=Donation.STATUS_PENDING,
        )
        MpesaTransaction.objects.create(
            donation=d,
            checkout_request_id='ws_CO_IDLE_CB_1',
            phone_number='254712345678',
            amount_kes=500,
            account_reference='BOHN-CB',
            status=MpesaTransaction.STATUS_PENDING,
        )
        cb_res = self.client.post(
            reverse('donations:mpesa_callback', kwargs={'token': 'cb_token_idle_test'}),
            data=json.dumps({
                'Body': {
                    'stkCallback': {
                        'CheckoutRequestID': 'ws_CO_IDLE_CB_1',
                        'ResultCode': 0,
                        'ResultDesc': 'The service request is processed successfully.',
                        'CallbackMetadata': {
                            'Item': [
                                {'Name': 'Amount', 'Value': 500},
                                {'Name': 'MpesaReceiptNumber', 'Value': 'QWE123456'},
                            ]
                        },
                    }
                }
            }),
            content_type='application/json',
        )
        self.assertEqual(cb_res.status_code, 200)
        d.refresh_from_db()
        self.assertEqual(d.status, Donation.STATUS_COMPLETED)




class LogoutAndNoCacheTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = Client()
        self.user = User.objects.create_user(
            username='logout_tester',
            email='logout@test.org',
            password='TestPassword123!',
        )
        self.user.profile.status = Profile.STATUS_APPROVED
        self.user.profile.save()

    def test_post_logout_clears_session_and_redirects_to_login(self):
        self.client.force_login(self.user)
        # Verify authenticated access
        res = self.client.get(reverse('accounts:portal'))
        self.assertEqual(res.status_code, 200)

        # POST to logout
        logout_res = self.client.post(reverse('accounts:logout'), follow=True)
        self.assertEqual(logout_res.status_code, 200)
        self.assertIn(reverse('accounts:login'), logout_res.redirect_chain[-1][0])
        self.assertContains(logout_res, 'You have been signed out.')

        # Attempting to access protected portal now redirects to login
        portal_res = self.client.get(reverse('accounts:portal'))
        self.assertEqual(portal_res.status_code, 302)
        self.assertIn('/accounts/login/', portal_res.url)

    def test_get_logout_returns_405_method_not_allowed(self):
        self.client.force_login(self.user)
        res = self.client.get(reverse('accounts:logout'))
        self.assertEqual(res.status_code, 405)

    def test_authenticated_pages_have_no_cache_headers(self):
        self.client.force_login(self.user)
        res = self.client.get(reverse('accounts:portal'))
        self.assertEqual(res.status_code, 200)
        cache_control = res.headers.get('Cache-Control', '')
        self.assertIn('no-store', cache_control)
        self.assertIn('no-cache', cache_control)


class MemberPortalAndCommunicationsTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = Client()
        self.admin = User.objects.create_superuser(
            username='portal_admin',
            email='admin@beaconsofhope.org',
            password='AdminPassword123!',
        )
        self.admin.profile.status = Profile.STATUS_APPROVED
        self.admin.profile.role = Profile.ROLE_SUPER_ADMIN
        self.admin.profile.save()

        self.volunteer_user = User.objects.create_user(
            username='volunteer_jane',
            email='jane@volunteers.org',
            password='VolunteerPassword123!',
        )
        self.volunteer_user.profile.status = Profile.STATUS_APPROVED
        self.volunteer_user.profile.role = Profile.ROLE_USER
        self.volunteer_user.profile.interest = 'Volunteering'
        self.volunteer_user.profile.save()

        self.donor_user = User.objects.create_user(
            username='donor_john',
            email='john@donors.org',
            password='DonorPassword123!',
        )
        self.donor_user.profile.status = Profile.STATUS_APPROVED
        self.donor_user.profile.role = Profile.ROLE_USER
        self.donor_user.profile.interest = 'Donating'
        self.donor_user.profile.save()

    def test_audience_targeting_restricts_announcements(self):
        from accounts.models import MemberAnnouncement

        # Announcement targeting only volunteers
        ann_vol = MemberAnnouncement.objects.create(
            title='Volunteer Clean-up Drive',
            content='Special session for volunteers',
            audience=MemberAnnouncement.AUDIENCE_VOLUNTEERS,
            is_published=True,
            publish_at=timezone.now(),
            created_by=self.admin,
        )

        # Announcement targeting all members
        ann_all = MemberAnnouncement.objects.create(
            title='Annual General Meeting',
            content='Welcome to all members',
            audience=MemberAnnouncement.AUDIENCE_ALL,
            is_published=True,
            publish_at=timezone.now(),
            created_by=self.admin,
        )

        # Volunteer user can see both
        self.client.force_login(self.volunteer_user)
        res_v = self.client.get(reverse('accounts:portal') + '?tab=announcements')
        self.assertContains(res_v, 'Volunteer Clean-up Drive')
        self.assertContains(res_v, 'Annual General Meeting')

        # Donor user can only see the general announcement
        self.client.force_login(self.donor_user)
        res_d = self.client.get(reverse('accounts:portal') + '?tab=announcements')
        self.assertNotContains(res_d, 'Volunteer Clean-up Drive')
        self.assertContains(res_d, 'Annual General Meeting')

    def test_mark_announcement_as_read(self):
        from accounts.models import MemberAnnouncement, MemberAnnouncementRead

        ann = MemberAnnouncement.objects.create(
            title='Read Tracking Test',
            content='Please read this bulletin',
            audience=MemberAnnouncement.AUDIENCE_ALL,
            is_published=True,
            publish_at=timezone.now(),
            created_by=self.admin,
        )

        self.client.force_login(self.volunteer_user)
        res = self.client.post(reverse('accounts:mark_announcement_read', kwargs={'ann_id': ann.id}))
        self.assertEqual(res.status_code, 302)
        self.assertTrue(MemberAnnouncementRead.objects.filter(user=self.volunteer_user, announcement=ann).exists())

    def test_member_event_rsvp(self):
        from accounts.models import MemberEvent, MemberEventRegistration

        event = MemberEvent.objects.create(
            title='Vocational Workshop 101',
            description='Hands-on training',
            event_date=timezone.now() + timedelta(days=7),
            location='Kisii Center',
            is_published=True,
            created_by=self.admin,
        )

        self.client.force_login(self.volunteer_user)
        res = self.client.post(reverse('accounts:member_event_rsvp', kwargs={'event_id': event.id}), {
            'status': 'attending',
        })
        self.assertEqual(res.status_code, 302)
        reg = MemberEventRegistration.objects.get(user=self.volunteer_user, event=event)
        self.assertEqual(reg.status, 'attending')

    def test_portal_contact_form_submission(self):
        from notifications.models import ContactMessage

        self.client.force_login(self.volunteer_user)
        res = self.client.post(reverse('accounts:portal_contact_submit'), {
            'subject': 'Inquiry about sewing machines',
            'message': 'When will the new sewing equipment arrive?',
        })
        self.assertEqual(res.status_code, 302)
        self.assertTrue(ContactMessage.objects.filter(subject__icontains='sewing machines').exists())

    def test_admin_command_center_communications_crud(self):
        from accounts.models import MemberAnnouncement, MemberEvent, MemberResource

        self.client.force_login(self.admin)
        # Create announcement via dashboard
        res_ann = self.client.post(reverse('dashboard:member_communications'), {
            'action': 'create_announcement',
            'title': 'New Lab Launch',
            'content': 'We are launching the digital skills lab next Monday.',
            'category': 'program',
            'importance': 'important',
            'audience': 'all',
            'is_published': 'on',
        })
        self.assertEqual(res_ann.status_code, 302)
        self.assertTrue(MemberAnnouncement.objects.filter(title='New Lab Launch').exists())

        # Create event via dashboard
        res_ev = self.client.post(reverse('dashboard:member_communications'), {
            'action': 'create_event',
            'title': 'Lab Induction Session',
            'description': 'Orientation for all students',
            'event_date': '2026-12-01 10:00:00',
            'location': 'Lab 1',
            'category': 'training',
            'audience': 'all',
            'is_published': 'on',
            'allow_rsvp': 'on',
        })
        self.assertEqual(res_ev.status_code, 302)
        self.assertTrue(MemberEvent.objects.filter(title='Lab Induction Session').exists())


@override_settings(
    PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'],
    EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
)
class TemplateUrlIntegrityAndPortalResilienceTests(TestCase):
    """
    Prevents NoReverseMatch regressions across all templates and verifies that every main page
    renders without HTTP 500 for every user role/type.
    """

    def setUp(self):
        cache.clear()
        self.client = Client()

    def tearDown(self):
        cache.clear()

    def test_all_template_url_tags_resolve(self):
        """Scan every template under templates/ for {% url %} and {% safe_url %} and assert every name resolves."""
        import os
        import re
        from django.conf import settings
        from django.urls import NoReverseMatch, get_resolver

        templates_root = os.path.join(str(settings.BASE_DIR), 'templates')
        resolver = get_resolver()

        def collect_urls(patterns, namespace=''):
            out = set()
            for p in patterns:
                if hasattr(p, 'url_patterns'):
                    ns = f'{namespace}:{p.namespace}' if (namespace and p.namespace) else (p.namespace or namespace)
                    out |= collect_urls(p.url_patterns, ns)
                elif p.name:
                    out.add(f'{namespace}:{p.name}' if namespace else p.name)
            return out

        known_names = collect_urls(resolver.url_patterns)
        tag_re = re.compile(r'\{%\s*(?:url|safe_url)\s+[\'"]([^\'"]+)[\'"](.*?)%\}', re.DOTALL)

        unresolved = []
        arg_errors = []

        def check_args(name, args_str):
            clean = re.sub(r'(?:^|\s+)as\s+\w+\s*$', '', args_str.strip()).strip()
            if not clean:
                try:
                    reverse(name)
                    return True, ''
                except NoReverseMatch as exc:
                    return False, str(exc)
            tokens = clean.split()
            pos_args, kw_args = [], {}
            for tok in tokens:
                if '=' in tok:
                    k, v = tok.split('=', 1)
                    if v.startswith(("'", '"')) and v.endswith(("'", '"')):
                        kw_args[k] = v[1:-1]
                    elif any(w in k.lower() for w in ('id', 'pk', 'year')):
                        kw_args[k] = 1
                    else:
                        kw_args[k] = 'sample-slug'
                else:
                    if tok.startswith(("'", '"')) and tok.endswith(("'", '"')):
                        pos_args.append(tok[1:-1])
                    elif any(w in tok.lower() for w in ('.id', '.pk', '_id', 'year')):
                        pos_args.append(1)
                    else:
                        pos_args.append('sample-slug')
            candidates = [(pos_args, kw_args)]
            if pos_args:
                candidates.append(([1] * len(pos_args), kw_args))
                candidates.append((['sample-slug'] * len(pos_args), kw_args))
            if kw_args:
                candidates.append((pos_args, {k: 1 for k in kw_args}))
                candidates.append((pos_args, {k: 'sample-slug' for k in kw_args}))
            last_err = ''
            for pa, kwa in candidates:
                try:
                    reverse(name, args=pa or None, kwargs=kwa or None)
                    return True, ''
                except NoReverseMatch as exc:
                    last_err = str(exc)
            return False, last_err

        for root, _, files in os.walk(templates_root):
            for fn in sorted(files):
                if not fn.endswith('.html'):
                    continue
                fp = os.path.join(root, fn)
                rel = os.path.relpath(fp, templates_root)
                with open(fp, encoding='utf-8', errors='replace') as f:
                    text = f.read()
                for m in tag_re.finditer(text):
                    name = m.group(1).strip()
                    args_str = m.group(2).strip()
                    line_no = text[:m.start()].count('\n') + 1
                    if name not in known_names:
                        unresolved.append(f'{rel}:{line_no} -> {name}')
                    else:
                        ok, err = check_args(name, args_str)
                        if not ok:
                            arg_errors.append(f'{rel}:{line_no} -> {name} ({args_str}): {err}')

        self.assertEqual(unresolved, [], f'Unresolved template URL names found: {unresolved}')
        self.assertEqual(arg_errors, [], f'Template URL argument mismatches found: {arg_errors}')

    def test_no_raw_django_syntax_breaking_inline_js_or_css(self):
        """
        Scan every HTML template under templates/ to ensure Django template tags ({{ ... }} / {% ... %})
        are never placed raw inside <script>, inline on*="..." JS handlers, inline style="...", or <style>
        blocks in ways that break JS/CSS syntax parsers or cause nested-quote bugs.
        """
        import os
        import re
        from django.conf import settings

        templates_root = os.path.join(str(settings.BASE_DIR), 'templates')
        script_re = re.compile(r'<script\b([^>]*)>(.*?)</script>', re.DOTALL | re.IGNORECASE)
        style_block_re = re.compile(r'<style\b[^>]*>(.*?)</style>', re.DOTALL | re.IGNORECASE)
        handler_re = re.compile(
            r'\b(on(?:click|submit|change|input|keyup|keydown|focus|blur|error|load))\s*=\s*"([^"]*)"',
            re.IGNORECASE,
        )
        style_attr_re = re.compile(r'\bstyle\s*=\s*"([^"]*)"', re.IGNORECASE)

        issues = []
        for root, _, files in os.walk(templates_root):
            for fn in sorted(files):
                if not fn.endswith('.html'):
                    continue
                fp = os.path.join(root, fn)
                rel = os.path.relpath(fp, templates_root)
                with open(fp, encoding='utf-8', errors='replace') as f:
                    text = f.read()

                # 1. Check <script> blocks (skip non-JS script types like application/json)
                for m in script_re.finditer(text):
                    attrs = m.group(1) or ''
                    if re.search(r'type\s*=\s*["\']application/(?:ld\+)?json["\']', attrs, re.IGNORECASE):
                        continue
                    base_line = text[:m.start(2)].count('\n') + 1
                    for idx, line in enumerate(m.group(2).splitlines()):
                        if '{{' not in line and '{%' not in line:
                            continue
                        in_q = None
                        escaped = False
                        i = 0
                        n = len(line)
                        while i < n:
                            ch = line[i]
                            if escaped:
                                escaped = False
                                i += 1
                                continue
                            if ch == '\\' and in_q:
                                escaped = True
                                i += 1
                                continue
                            if in_q:
                                if ch == in_q:
                                    in_q = None
                                i += 1
                                continue
                            if ch in ('"', "'", '`'):
                                in_q = ch
                                i += 1
                                continue
                            if line[i:i + 2] in ('{{', '{%'):
                                issues.append(
                                    f'{rel}:{base_line + idx} [SCRIPT_UNQUOTED_DJANGO] -> {line.strip()[:120]}'
                                )
                                break
                            i += 1

                # 2. Check inline JS event handlers on*="..."
                for m in handler_re.finditer(text):
                    attr, val = m.group(1), m.group(2)
                    if '{{' not in val and '{%' not in val:
                        continue
                    ln = text[:m.start()].count('\n') + 1
                    in_s = False
                    i = 0
                    n = len(val)
                    flagged = False
                    while i < n:
                        ch = val[i]
                        if ch == '\\' and in_s:
                            i += 2
                            continue
                        if ch == "'":
                            in_s = not in_s
                            i += 1
                            continue
                        if not in_s and val[i:i + 2] in ('{{', '{%'):
                            issues.append(f'{rel}:{ln} [HANDLER_UNQUOTED_{attr}] -> {val[:120]}')
                            flagged = True
                            break
                        i += 1
                    if not flagged and (
                        re.search(r"'[^']*\{\{[^}]*'[^}]*\}\}", val)
                        or re.search(r"'[^']*\{%[^%]*'[^%]*%\}", val)
                    ):
                        issues.append(f'{rel}:{ln} [HANDLER_NESTED_QUOTE_{attr}] -> {val[:120]}')

                # 3. Check inline style="..." attributes
                for m in style_attr_re.finditer(text):
                    val = m.group(1)
                    if '{{' in val or '{%' in val:
                        ln = text[:m.start()].count('\n') + 1
                        issues.append(f'{rel}:{ln} [STYLE_ATTR_DJANGO] -> {val[:120]}')

                # 4. Check <style>...</style> blocks
                for m in style_block_re.finditer(text):
                    base_line = text[:m.start(1)].count('\n') + 1
                    for idx, line in enumerate(m.group(1).splitlines()):
                        if '{{' in line or '{%' in line:
                            issues.append(
                                f'{rel}:{base_line + idx} [STYLE_BLOCK_DJANGO] -> {line.strip()[:120]}'
                            )

        self.assertEqual(
            issues,
            [],
            'Found raw Django template syntax breaking inline JS/CSS:\n' + '\n'.join(issues),
        )

    def test_safe_url_tag_returns_empty_string_for_missing_optional_route(self):
        from core.templatetags.bohn_tags import safe_url
        self.assertEqual(safe_url('partnerships:list'), reverse('partnerships:list'))
        self.assertEqual(safe_url('nonexistent:missing_optional_route'), '')

    def _create_user_with_type(self, username, email, *, role=Profile.ROLE_USER, user_type=Profile.TYPE_SUPPORTER,
                               is_staff=False, is_superuser=False, **flags):
        u = User.objects.create_user(
            username=username,
            email=email,
            password='Password123!',
            first_name=username.title(),
            last_name='Tester',
            is_staff=is_staff,
            is_superuser=is_superuser,
        )
        p, _ = Profile.objects.get_or_create(user=u)
        p.status = Profile.STATUS_APPROVED
        p.role = role
        p.user_type = user_type
        for k, v in flags.items():
            setattr(p, k, v)
        p.save()
        return u

    def test_every_main_page_renders_without_500_for_all_user_types(self):
        """Request every public, portal, and dashboard page across all 8 user types; assert zero 500s."""
        users_by_type = {
            'visitor': None,
            'normal_user': self._create_user_with_type('role_normal', 'normal@test.org', user_type=Profile.TYPE_SUPPORTER),
            'student': self._create_user_with_type('role_student', 'student@test.org', user_type=Profile.TYPE_STUDENT, is_student=True),
            'volunteer': self._create_user_with_type('role_volunteer', 'vol@test.org', user_type=Profile.TYPE_VOLUNTEER, is_volunteer=True),
            'mentor': self._create_user_with_type('role_mentor', 'mentor@test.org', user_type=Profile.TYPE_MENTOR, is_mentor=True),
            'partner': self._create_user_with_type('role_partner', 'partner@test.org', user_type=Profile.TYPE_PARTNER, is_partner=True),
            'admin': self._create_user_with_type('role_admin', 'admin@test.org', role=Profile.ROLE_ADMIN, is_staff=True),
            'super_admin': self._create_user_with_type('role_super', 'super@test.org', role=Profile.ROLE_SUPER_ADMIN, is_staff=True, is_superuser=True),
        }

        public_urls = [
            '/',
            '/about/',
            '/programs/',
            '/admissions/apply/',
            '/volunteers/',
            '/volunteers/apply/',
            '/partnerships/',
            '/donations/donate/',
            '/donations/transparency/',
            '/gallery/',
            '/news/',
            '/contact/',
            '/accounts/login/',
            '/accounts/register/',
        ]
        portal_urls = [
            '/accounts/portal/',
            '/accounts/portal/?tab=overview',
            '/accounts/portal/?tab=announcements',
            '/accounts/portal/?tab=events',
            '/accounts/portal/?tab=resources',
            '/accounts/portal/?tab=activity',
            '/accounts/portal/?tab=donations',
            '/accounts/portal/?tab=notifications',
            '/accounts/portal/?tab=contact',
            '/accounts/portal/?tab=profile',
            reverse('accounts:my_donations'),
            reverse('donations:my_donations'),
        ]
        dashboard_urls = [
            '/dashboard/',
            '/dashboard/applications/',
            '/dashboard/applications/settings/',
            '/dashboard/users/',
            '/dashboard/programs/',
            '/dashboard/admissions/',
            '/dashboard/volunteers/',
            '/dashboard/mentors/',
            '/dashboard/donations/',
            '/dashboard/donations/errors/',
            '/dashboard/integrations/',
            '/dashboard/integrations/paypal/',
            '/dashboard/partnerships/',
            '/dashboard/home-settings/',
            '/dashboard/site-settings/',
            '/dashboard/categories/',
            '/dashboard/content/',
            '/dashboard/gallery/',
            '/dashboard/member-communications/',
            '/dashboard/mailer/',
            '/dashboard/notifications/',
            '/dashboard/audit/',
            '/dashboard/backups/',
            '/dashboard/trash/',
        ]

        all_urls = public_urls + portal_urls + dashboard_urls

        for role_label, user_obj in users_by_type.items():
            client = Client()
            if user_obj is not None:
                client.force_login(user_obj)
            for url in all_urls:
                resp = client.get(url)
                self.assertNotEqual(
                    resp.status_code,
                    500,
                    f'HTTP 500 on {url} for user_type={role_label}',
                )
                self.assertIn(
                    resp.status_code,
                    (200, 302, 403),
                    f'Unexpected HTTP {resp.status_code} on {url} for user_type={role_label}',
                )
                # Approved logged-in users must get 200 on every portal tab
                if user_obj is not None and url in portal_urls:
                    self.assertEqual(
                        resp.status_code,
                        200,
                        f'Expected 200 on portal URL {url} for {role_label}, got {resp.status_code}',
                    )
                # Super Admin must get 200 on every dashboard page
                if role_label == 'super_admin' and url in dashboard_urls:
                    self.assertEqual(
                        resp.status_code,
                        200,
                        f'Expected 200 on dashboard URL {url} for super_admin, got {resp.status_code}',
                    )

    def test_portal_activity_and_donations_with_and_without_data_and_proposal_submit(self):
        from decimal import Decimal
        from donations.models import Donation
        from notifications.models import ContactMessage
        from partnerships.models import PartnershipProposal

        member = self._create_user_with_type('portal_partner', 'pp@example.org', user_type=Profile.TYPE_PARTNER, is_partner=True)
        self.client.force_login(member)

        # 1. Empty state rendering on Activity and Donations tabs
        res_empty_act = self.client.get('/accounts/portal/?tab=activity')
        self.assertEqual(res_empty_act.status_code, 200)
        self.assertContains(res_empty_act, 'No partnership proposals submitted from this account.')
        self.assertContains(res_empty_act, f'{reverse("partnerships:list")}#proposal-form')

        res_empty_don = self.client.get('/accounts/portal/?tab=donations')
        self.assertEqual(res_empty_don.status_code, 200)
        self.assertContains(res_empty_don, 'You have not made a donation linked to this account yet.')

        # 2. Follow Submit Proposal link to partnerships form and submit as logged-in user
        form_page = self.client.get(reverse('partnerships:list'))
        self.assertEqual(form_page.status_code, 200)
        self.assertContains(form_page, 'id="proposal-form"')

        post_res = self.client.post(reverse('partnerships:list'), {
            'organization_name': 'Kisii Solar Alliance',
            'contact_person': 'Portal Partner',
            'email': 'pp@example.org',
            'phone': '+254711223344',
            'website': 'https://kisiisolar.example.org',
            'org_type': PartnershipProposal.ORG_CORP,
            'support_type': 'Donate Hardware (Laptops, Solar, Drip Kits)',
            'proposal_details': 'Donating 15 solar training kits for Kisii youth workshops.',
        })
        self.assertEqual(post_res.status_code, 302)
        self.assertEqual(post_res.url, reverse('partnerships:proposal_success'))

        # Add a completed donation and an inquiry with a staff reply
        Donation.objects.create(
            user=member,
            donor_name='Portal Partner',
            donor_email='pp@example.org',
            amount=Decimal('50.00'),
            currency=Donation.USD,
            payment_method=Donation.PAYPAL,
            status=Donation.STATUS_COMPLETED,
            paypal_capture_id='CAP-PORTAL-1',
        )
        ContactMessage.objects.create(
            user=member,
            name='Portal Partner',
            email='pp@example.org',
            subject='Solar kit logistics',
            message='When can we deliver the kits?',
            replied_message='We can receive them on Tuesday at 10am.',
        )

        # 3. Populated state renders cleanly on Activity and Donations tabs
        res_pop_act = self.client.get('/accounts/portal/?tab=activity')
        self.assertEqual(res_pop_act.status_code, 200)
        self.assertContains(res_pop_act, 'Kisii Solar Alliance')
        self.assertContains(res_pop_act, 'Donate Hardware (Laptops, Solar, Drip Kits)')
        self.assertContains(res_pop_act, 'We can receive them on Tuesday at 10am.')

        res_pop_don = self.client.get('/accounts/portal/?tab=donations')
        self.assertEqual(res_pop_don.status_code, 200)
        self.assertContains(res_pop_don, 'USD 50.00')

