import json
import time
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import authenticate, login, logout, update_session_auth_hash
from django.contrib.auth.forms import PasswordChangeForm
from django.contrib.auth.models import User
from django.contrib.auth.views import (
    PasswordResetCompleteView as DjangoPasswordResetCompleteView,
    PasswordResetConfirmView as DjangoPasswordResetConfirmView,
    PasswordResetDoneView as DjangoPasswordResetDoneView,
    PasswordResetView as DjangoPasswordResetView,
)
from django.core.exceptions import PermissionDenied
from django.db.models import Q
from django.http import HttpResponse, HttpResponseForbidden, HttpResponseNotAllowed, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse_lazy
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.utils.http import url_has_allowed_host_and_scheme
from django.views import View

from core.middleware import get_effective_idle_timeout_minutes
from core.models import AuditLog, FAQ, NewsEvent, SiteSetting

try:
    from django_ratelimit.decorators import ratelimit
except ImportError:
    # Resilient fallback decorator if django-ratelimit is not installed
    def ratelimit(*args, **kwargs):
        def decorator(fn):
            return fn
        return decorator

from .forms import RegistrationForm, UserProfileUpdateForm, VolunteerInviteSignupForm
from .mixins import ApprovedUserRequiredMixin, _get_or_ensure_profile, approved_user_required
from .models import (
    MemberAnnouncement,
    MemberAnnouncementRead,
    MemberEvent,
    MemberEventRegistration,
    MemberResource,
    Profile,
    get_user_allowed_audiences,
)
from .services import TYPE_DISPLAY_INTEREST, normalize_user_type_code


@method_decorator(ratelimit(key='ip', rate='5/m', method='POST', block=False), name='post')
class LoginView(View):
    template_name = 'accounts/login.html'

    def get(self, request):
        if request.user.is_authenticated:
            profile = _get_or_ensure_profile(request.user)
            if profile.is_admin_role:
                return redirect('dashboard:overview')
            return redirect('accounts:portal')
        return render(request, self.template_name)

    def post(self, request):
        if getattr(request, 'limited', False):
            messages.error(
                request,
                "Too many login attempts from your network. Please wait a minute and try again.",
            )
            return render(request, self.template_name, status=429)

        identifier = request.POST.get('username', '').strip()
        password = request.POST.get('password', '')
        remember_me = request.POST.get('remember_me')

        # Resolve username or email case-insensitively
        auth_username = identifier
        if identifier:
            matched_user = User.objects.filter(
                Q(username__iexact=identifier) | Q(email__iexact=identifier)
            ).first()
            if matched_user:
                auth_username = matched_user.username

        user = authenticate(request, username=auth_username, password=password)
        if user is None:
            messages.error(request, "Invalid username/email or password. Please try again.")
            return render(request, self.template_name, status=401)

        profile = _get_or_ensure_profile(user)
        if not user.is_superuser and profile.status != Profile.STATUS_APPROVED:
            # Do NOT log the user in; show the awaiting approval / status screen
            return render(
                request,
                'accounts/awaiting_approval.html',
                {
                    'status_type': profile.status,
                    'rejection_reason': profile.rejection_reason,
                    'account_username': user.username,
                },
                status=403,
            )

        login(request, user)
        request.session['last_activity'] = time.time()
        # Cap remember_me cookie age to SESSION_COOKIE_AGE (24h); SessionInactivityMiddleware enforces the 15-min idle timeout
        if remember_me:
            request.session.set_expiry(int(getattr(settings, 'SESSION_COOKIE_AGE', 86400)))
        else:
            request.session.set_expiry(0)  # Expire when browser closes

        next_url = request.POST.get('next') or request.GET.get('next')
        if next_url and url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}):
            return redirect(next_url)

        if profile.is_admin_role:
            return redirect('dashboard:overview')
        return redirect('accounts:portal')


class LogoutView(View):
    """
    POST-only logout view with CSRF protection.
    Destroys the session, sets no-cache headers, and redirects to the login page
    with 'You have been signed out.' GET requests are rejected (405) so links/preloads
    never sign a user out silently.
    """

    def get(self, request):
        return HttpResponseNotAllowed(['POST'])

    def post(self, request):
        reason = (request.GET.get('reason') or request.POST.get('reason') or '').strip().lower()
        timeout_minutes = get_effective_idle_timeout_minutes()
        logout(request)
        request.session.flush()
        if reason == 'inactivity':
            messages.warning(request, f"You were signed out after {timeout_minutes} minutes of inactivity.")
        else:
            messages.info(request, "You have been signed out.")
        response = redirect('accounts:login')
        response['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
        response['Pragma'] = 'no-cache'
        response['Expires'] = '0'
        return response


class KeepAliveView(View):
    """Explicit keep-alive endpoint triggered when the user clicks 'Stay signed in' in the idle warning modal."""

    def _keep_alive(self, request):
        if not request.user.is_authenticated:
            return JsonResponse(
                {
                    'ok': False,
                    'authenticated': False,
                    'expired': True,
                    'login_url': str(reverse_lazy('accounts:login')),
                },
                status=401,
            )
        now = time.time()
        timeout_minutes = get_effective_idle_timeout_minutes()
        request.session['last_activity'] = now
        request.session.modified = True
        return JsonResponse(
            {
                'ok': True,
                'authenticated': True,
                'last_activity': now,
                'timeout_minutes': timeout_minutes,
                'timeout_seconds': timeout_minutes * 60,
            }
        )

    def post(self, request):
        return self._keep_alive(request)

    def get(self, request):
        return self._keep_alive(request)


class RegisterView(View):
    template_name = 'accounts/register.html'
    FORBIDDEN_POST_FIELDS = frozenset({'role', 'is_staff', 'is_superuser', 'groups', 'user_permissions', 'status', 'approved'})

    def get(self, request):
        if request.user.is_authenticated:
            return redirect('accounts:portal')
        site_setting = SiteSetting.get_solo()
        if not site_setting.registration_enabled:
            messages.warning(request, 'Public self-registration is currently closed by the administrator.')
        return render(
            request,
            self.template_name,
            {
                'form': RegistrationForm(),
                'registration_enabled': site_setting.registration_enabled,
            },
        )

    def post(self, request):
        site_setting = SiteSetting.get_solo()
        if not site_setting.registration_enabled:
            messages.error(request, 'Public self-registration is currently closed by the administrator.')
            return render(
                request,
                self.template_name,
                {'form': RegistrationForm(), 'registration_enabled': False},
                status=403,
            )

        # Reject tampered privilege-escalation POST parameters immediately
        tampered_keys = [k for k in self.FORBIDDEN_POST_FIELDS if k in request.POST]
        raw_ut = (request.POST.get('user_type') or '').strip().lower()
        raw_int = (request.POST.get('interest') or '').strip().lower()
        if (
            tampered_keys
            or raw_ut in RegistrationForm.FORBIDDEN_PRIVILEGE_VALUES
            or raw_int in RegistrationForm.FORBIDDEN_PRIVILEGE_VALUES
        ):
            AuditLog.log(
                'SECURITY_TAMPERED_REGISTRATION_REJECTED',
                actor=None,
                target_model='User',
                details=(
                    f'Rejected tampered registration POST from IP {request.META.get("REMOTE_ADDR", "")}: '
                    f'forbidden_keys={tampered_keys}, user_type={raw_ut!r}, interest={raw_int!r}'
                ),
                request=request,
            )
            messages.error(
                request,
                'Invalid or unauthorized role fields detected. Admin and Super Admin accounts can only be created by a Super Admin.',
            )
            return render(
                request,
                self.template_name,
                {'form': RegistrationForm(), 'registration_enabled': True},
                status=403,
            )

        form = RegistrationForm(request.POST)
        if not form.is_valid():
            for field, errors in form.errors.items():
                for err in errors:
                    messages.error(request, f"{err}")
            return render(
                request,
                self.template_name,
                {'form': form, 'registration_enabled': True},
                status=400,
            )

        data = form.cleaned_data
        raw_type = data.get('user_type') or data.get('interest') or Profile.TYPE_SUPPORTER
        user_type_code = normalize_user_type_code(raw_type) or Profile.TYPE_SUPPORTER
        if user_type_code not in RegistrationForm.ALLOWED_PUBLIC_TYPES:
            user_type_code = Profile.TYPE_SUPPORTER
        interest_label = data.get('interest') or TYPE_DISPLAY_INTEREST.get(user_type_code, 'User / Supporter')

        from django.db import transaction
        with transaction.atomic():
            user = User.objects.create_user(
                username=data['username'],
                email=data['email'],
                first_name=data['first_name'],
                last_name=data['last_name'],
                password=data['password'],
                is_staff=False,
                is_superuser=False,
            )
            profile = _get_or_ensure_profile(user)
            profile.phone = data.get('phone', '')
            profile.interest = interest_label
            profile.user_type = user_type_code
            profile.is_student = (user_type_code == Profile.TYPE_STUDENT)
            profile.is_volunteer = (user_type_code == Profile.TYPE_VOLUNTEER)
            profile.is_mentor = (user_type_code == Profile.TYPE_MENTOR)
            profile.is_donor = (user_type_code == Profile.TYPE_DONOR)
            profile.is_partner = (user_type_code == Profile.TYPE_PARTNER)
            profile.status = Profile.STATUS_PENDING
            profile.role = Profile.ROLE_USER
            profile.email_verified = False
            profile.save(
                update_fields=[
                    'phone', 'interest', 'user_type',
                    'is_student', 'is_volunteer', 'is_mentor', 'is_donor', 'is_partner',
                    'status', 'role', 'email_verified', 'updated_at',
                ]
            )

            # Link any existing applications matching this email
            if user.email:
                try:
                    from admissions.models import TraineeApplication
                    from partnerships.models import PartnershipProposal
                    from volunteers.models import VolunteerApplication
                    TraineeApplication.objects.filter(email__iexact=user.email, user__isnull=True).update(user=user)
                    VolunteerApplication.objects.filter(email__iexact=user.email, user__isnull=True).update(user=user)
                    PartnershipProposal.objects.filter(email__iexact=user.email, user__isnull=True).update(user=user)
                except Exception:
                    pass

        messages.success(
            request,
            f"Registration received for {user.username}! Your account is now awaiting administrator approval.",
        )
        return redirect('/accounts/awaiting-approval/?status=pending')


def _suggest_unique_username(full_name: str, email: str) -> str:
    import re
    base = re.sub(r'[^a-z0-9_]', '', (email.split('@')[0] if email and '@' in email else full_name).lower())[:24] or 'member'
    candidate = base
    idx = 2
    while User.objects.filter(username__iexact=candidate).exists():
        candidate = f'{base}{idx}'
        idx += 1
    return candidate


class VolunteerInviteSignupView(View):
    """
    Single-use, expiring token sign-up page for Student, Volunteer, Mentor, Intern, and Partner applicants.
    Pre-fills and locks name and email from the application record, asks for a password
    and optional profile details, and creates an account linked to the application.
    """
    template_name = 'accounts/invite_signup.html'

    def _get_application(self, token: str):
        from accounts.services import find_application_by_invite_token
        return find_application_by_invite_token(token)

    @staticmethod
    def _resolve_role_info(app) -> tuple[str, str, str]:
        """Return (role_label, user_type_code, display_name) for any invited application record."""
        t_key = getattr(app, 'application_type_key', 'volunteer')
        display_name = (
            getattr(app, 'full_name', None)
            or getattr(app, 'contact_person', None)
            or 'Community Applicant'
        )
        mapping = {
            'student': ('Student / Trainee', Profile.TYPE_STUDENT),
            'mentor': ('Mentor', Profile.TYPE_MENTOR),
            'intern': ('Intern', Profile.TYPE_INTERN),
            'volunteer': ('Volunteer', Profile.TYPE_VOLUNTEER),
            'partner': ('Partner', Profile.TYPE_PARTNER),
            'equipment': ('Equipment Partner', Profile.TYPE_PARTNER),
            'sponsor': ('Sponsor / Supporter', Profile.TYPE_DONOR),
        }
        role_label, u_type = mapping.get(t_key, ('Volunteer', Profile.TYPE_VOLUNTEER))
        return role_label, u_type, display_name

    def get(self, request, token: str):
        app = self._get_application(token)
        if not app or not app.is_invitation_valid:
            return render(
                request,
                self.template_name,
                {
                    'invite_invalid': True,
                    'is_used': bool(app and app.invitation_used_at is not None),
                    'is_expired': bool(app and app.is_invitation_expired),
                    'application': app,
                    'prefill_email': app.email if app else '',
                },
                status=400,
            )

        role_label, _, display_name = self._resolve_role_info(app)
        phone_val = getattr(app, 'phone', None) or getattr(app, 'phone_whatsapp', '') or ''
        suggested_username = _suggest_unique_username(display_name, app.email)
        form = VolunteerInviteSignupForm(initial={'username': suggested_username, 'phone': phone_val})
        return render(
            request,
            self.template_name,
            {
                'invite_invalid': False,
                'application': app,
                'role_label': role_label,
                'suggested_username': suggested_username,
                'form': form,
            },
        )

    def post(self, request, token: str):
        from django.db import transaction
        from accounts.services import place_user

        app = self._get_application(token)
        if not app or not app.is_invitation_valid:
            return render(
                request,
                self.template_name,
                {
                    'invite_invalid': True,
                    'is_used': bool(app and app.invitation_used_at is not None),
                    'is_expired': bool(app and app.is_invitation_expired),
                    'application': app,
                    'prefill_email': app.email if app else '',
                },
                status=400,
            )

        role_label, user_type_code, display_name = self._resolve_role_info(app)
        phone_default = getattr(app, 'phone', None) or getattr(app, 'phone_whatsapp', '') or ''
        suggested_username = _suggest_unique_username(display_name, app.email)
        form = VolunteerInviteSignupForm(request.POST)
        if not form.is_valid():
            for field, errors in form.errors.items():
                for err in errors:
                    messages.error(request, str(err))
            return render(
                request,
                self.template_name,
                {
                    'invite_invalid': False,
                    'application': app,
                    'role_label': role_label,
                    'suggested_username': request.POST.get('username') or suggested_username,
                    'form': form,
                },
                status=400,
            )

        data = form.cleaned_data
        email = (app.email or '').strip().lower()
        name_parts = (display_name or '').strip().split(None, 1)
        first_name = name_parts[0] if name_parts else 'Community'
        last_name = name_parts[1] if len(name_parts) > 1 else 'Member'
        username = data.get('username') or suggested_username
        phone = (data.get('phone') or phone_default or '').strip()
        already_accepted_app = app.status in ('accepted', 'approved', 'partner_onboarded')

        with transaction.atomic():
            existing_user = User.objects.filter(email__iexact=email).first()
            if existing_user:
                app.user = existing_user
                app.invitation_used_at = timezone.now()
                app.invitation_email_status = 'existing_user'
                app.save(update_fields=['user', 'invitation_used_at', 'invitation_email_status'])
                messages.info(
                    request,
                    'An account with your email already exists. Your application has been linked — please sign in.',
                )
                return redirect('accounts:login')

            user = User(
                username=username,
                email=email,
                first_name=first_name,
                last_name=last_name,
            )
            user.set_password(data['password'])
            user.save()

            profile = _get_or_ensure_profile(user)
            profile.phone = phone
            profile.user_type = user_type_code
            profile.interest = role_label
            profile.is_student = user_type_code == Profile.TYPE_STUDENT
            profile.is_mentor = user_type_code == Profile.TYPE_MENTOR
            profile.is_intern = user_type_code == Profile.TYPE_INTERN
            profile.is_volunteer = user_type_code in (Profile.TYPE_VOLUNTEER, Profile.TYPE_INTERN)
            profile.is_partner = user_type_code == Profile.TYPE_PARTNER
            profile.is_donor = user_type_code == Profile.TYPE_DONOR
            profile.status = Profile.STATUS_APPROVED if already_accepted_app else Profile.STATUS_PENDING
            profile.role = Profile.ROLE_USER
            profile.email_verified = True
            profile.email_verified_at = timezone.now()
            profile.save(
                update_fields=[
                    'phone', 'user_type', 'interest',
                    'is_student', 'is_mentor', 'is_intern', 'is_volunteer', 'is_partner', 'is_donor',
                    'status', 'role', 'email_verified', 'email_verified_at', 'updated_at',
                ]
            )

            app.user = user
            app.invitation_used_at = timezone.now()
            app.invitation_email_status = 'accepted'
            app.save(update_fields=['user', 'invitation_used_at', 'invitation_email_status'])

            if already_accepted_app:
                place_user(
                    user,
                    new_user_type=user_type_code,
                    cohort=getattr(app, 'cohort', None),
                    program=getattr(app, 'program', None),
                    send_notifications=False,
                    request=request,
                )

            AuditLog.log(
                'INVITE_ACCOUNT_CREATED',
                actor=user,
                target_model=app.__class__.__name__,
                target_id=app.pk,
                details=f'Created {profile.get_status_display()} {role_label} account @{user.username} via invitation token for {app.reference_no}',
                request=request,
            )

        messages.success(
            request,
            f'Your {role_label} account (@{user.username}) has been created'
            + (' and is ready to sign in!' if already_accepted_app else ' and is now Pending administrator review.'),
        )
        if already_accepted_app:
            return redirect('accounts:login')
        return redirect('/accounts/awaiting-approval/?status=pending')


@method_decorator(ratelimit(key='ip', rate='5/m', method='POST', block=False), name='post')
class RequestNewInviteLinkView(View):
    """
    Self-service endpoint allowing an applicant whose invitation link expired or was lost
    to request a fresh 7-day invitation link without revealing whether an email is registered.
    """

    def post(self, request):
        if getattr(request, 'limited', False):
            messages.error(request, 'Too many requests. Please wait a minute and try again.')
            return redirect('accounts:login')

        identifier = (request.POST.get('email_or_ref') or request.POST.get('email') or '').strip()
        if identifier:
            from accounts.services import dispatch_application_invitation_or_confirm
            from admissions.models import TraineeApplication
            from partnerships.models import PartnershipProposal
            from volunteers.models import VolunteerApplication

            app = (
                VolunteerApplication.objects.filter(
                    Q(email__iexact=identifier) | Q(reference_no__iexact=identifier),
                    is_deleted=False,
                ).order_by('-created_at').first()
                or TraineeApplication.objects.filter(
                    Q(email__iexact=identifier) | Q(reference_no__iexact=identifier),
                    is_deleted=False,
                ).order_by('-applied_at').first()
                or PartnershipProposal.objects.filter(
                    Q(email__iexact=identifier) | Q(reference_no__iexact=identifier),
                    is_deleted=False,
                ).order_by('-submitted_at').first()
            )
            if app and app.email and not User.objects.filter(email__iexact=app.email).exists():
                try:
                    dispatch_application_invitation_or_confirm(
                        app,
                        request=request,
                        async_send=True,
                        force_new_token=True,
                    )
                except Exception:
                    pass

        messages.success(
            request,
            'If a pending application matches the details you entered, a fresh 7-day account invitation link has been sent to that email address.',
        )
        return redirect('accounts:login')


class AwaitingApprovalView(View):
    template_name = 'accounts/awaiting_approval.html'

    def get(self, request):
        status_type = request.GET.get('status', Profile.STATUS_PENDING)
        return render(request, self.template_name, {'status_type': status_type})


class UserPortalView(ApprovedUserRequiredMixin, View):
    template_name = 'accounts/portal.html'

    def _build_portal_context(self, request, profile, form):
        from admissions.models import Cohort, TraineeApplication
        from donations.models import Donation
        from donations.views import _decorate_user_donation, build_user_donations_summary
        from notifications.models import ContactMessage, Notification, UserNotificationPreference
        from partnerships.models import PartnershipProposal
        from volunteers.models import VolunteerApplication, VolunteerOpportunity

        user = request.user
        active_tab = (request.GET.get('tab') or 'overview').strip().lower()
        if active_tab not in ('overview', 'announcements', 'events', 'resources', 'activity', 'donations', 'notifications', 'contact', 'profile'):
            active_tab = 'overview'

        allowed_audiences = get_user_allowed_audiences(user)

        # 1. Announcements & Read State
        ann_qs = MemberAnnouncement.visible_for_user_queryset(user)
        read_ids = set(
            MemberAnnouncementRead.objects.filter(user=user, announcement__in=ann_qs)
            .values_list('announcement_id', flat=True)
        )
        unread_announcements_count = ann_qs.exclude(id__in=read_ids).count()

        ann_search = request.GET.get('ann_q', '').strip()
        ann_category = request.GET.get('ann_category', '').strip()
        ann_importance = request.GET.get('ann_importance', '').strip()
        ann_unread_only = request.GET.get('unread_only', '').strip() == '1'

        filtered_ann_qs = ann_qs
        if ann_search:
            filtered_ann_qs = filtered_ann_qs.filter(
                Q(title__icontains=ann_search)
                | Q(summary__icontains=ann_search)
                | Q(content__icontains=ann_search)
            )
        if ann_category and ann_category in dict(MemberAnnouncement.CATEGORY_CHOICES):
            filtered_ann_qs = filtered_ann_qs.filter(category=ann_category)
        if ann_importance and ann_importance in dict(MemberAnnouncement.IMPORTANCE_CHOICES):
            filtered_ann_qs = filtered_ann_qs.filter(importance=ann_importance)
        if ann_unread_only:
            filtered_ann_qs = filtered_ann_qs.exclude(id__in=read_ids)

        announcements_list = list(filtered_ann_qs[:30])
        for ann in announcements_list:
            ann.is_read_by_me = ann.id in read_ids

        latest_announcements = list(ann_qs[:4])
        for ann in latest_announcements:
            ann.is_read_by_me = ann.id in read_ids

        org_news = NewsEvent.objects.filter(status='published').order_by('-published_at')[:6]

        # 2. Events, Cohorts & Volunteer Opportunities
        events_qs = MemberEvent.visible_for_user_queryset(user)
        user_rsvp_map = {
            reg.event_id: reg
            for reg in MemberEventRegistration.objects.filter(user=user, event__in=events_qs)
        }
        events_list = list(events_qs[:20])
        for ev in events_list:
            reg = user_rsvp_map.get(ev.id)
            ev.my_rsvp_status = reg.status if reg else ''
            ev.my_registration = reg
            ev.active_rsvp_count = ev.registrations.filter(status=MemberEventRegistration.STATUS_ATTENDING).count()

        upcoming_cohorts = Cohort.objects.filter(
            is_active=True,
            status__in=[Cohort.STATUS_UPCOMING, Cohort.STATUS_OPEN, Cohort.STATUS_IN_PROGRESS],
        ).select_related('program')[:6]
        active_opportunities = VolunteerOpportunity.objects.filter(is_active=True)[:6]

        # 3. Resources & Documents (Audience Filtered)
        res_category = request.GET.get('res_category', '').strip()
        resources_qs = MemberResource.visible_for_user_queryset(user)
        if res_category and res_category in dict(MemberResource.CATEGORY_CHOICES):
            resources_qs = resources_qs.filter(category=res_category)
        resources_list = list(resources_qs[:40])

        from donations.models import TransparencyDocument
        public_docs = TransparencyDocument.objects.filter(is_active=True).order_by('-published_date')[:10]

        # 4. My Donations Summary & Recent Donations
        donations_summary = build_user_donations_summary(user)
        recent_my_donations = [
            _decorate_user_donation(d)
            for d in Donation.objects.filter(user=user, is_deleted=False)
            .select_related('dedicated_program')
            .prefetch_related('mpesa_transactions')
            .order_by('-created_at')[:5]
        ]

        # 5. My Activity (Volunteer Applications, Trainee Enrolments, Proposals, Certificates, Organisation Messages)
        email = (user.email or '').strip()
        q_my = Q(user=user) | (Q(email__iexact=email) if email else Q(pk__in=[]))
        my_volunteer_apps = list(
            VolunteerApplication.objects.filter(q_my, is_deleted=False)
            .select_related('opportunity')
            .order_by('-created_at')
        )
        my_trainee_apps = list(
            TraineeApplication.objects.filter(q_my, is_deleted=False)
            .select_related('program', 'cohort')
            .order_by('-applied_at')
        )
        my_partner_proposals = list(
            PartnershipProposal.objects.filter(q_my, is_deleted=False)
            .select_related('partner_organization')
            .order_by('-submitted_at')
        )
        my_org_messages = list(
            ContactMessage.objects.filter(q_my, is_deleted=False)
            .order_by('-created_at')[:20]
        )
        my_event_registrations = list(
            MemberEventRegistration.objects.filter(user=user)
            .select_related('event')
            .order_by('-created_at')
        )

        # 6. Notifications Center
        user_role = profile.role if profile else 'user'
        notif_qs = Notification.objects.filter(
            Q(recipient=user) | Q(is_broadcast=True, target_role__in=['', user_role])
        ).order_by('-created_at')
        notif_unread_only = request.GET.get('notif_unread', '') == '1'
        if notif_unread_only:
            notif_qs = notif_qs.filter(is_read=False)
        my_notifications = list(notif_qs[:30])

        # 7. FAQs & Notification Preferences
        faqs = FAQ.objects.filter(is_active=True).order_by('category', 'order', 'id')
        notif_prefs, _ = UserNotificationPreference.objects.get_or_create(user=user)

        return {
            'profile': profile,
            'form': form,
            'active_tab': active_tab,
            'allowed_audiences': allowed_audiences,
            'announcements_list': announcements_list,
            'latest_announcements': latest_announcements,
            'unread_announcements_count': unread_announcements_count,
            'ann_search': ann_search,
            'ann_category': ann_category,
            'ann_importance': ann_importance,
            'ann_unread_only': ann_unread_only,
            'ann_categories': MemberAnnouncement.CATEGORY_CHOICES,
            'ann_importances': MemberAnnouncement.IMPORTANCE_CHOICES,
            'org_news': org_news,
            'events_list': events_list,
            'upcoming_events': events_list[:4],
            'upcoming_cohorts': upcoming_cohorts,
            'active_opportunities': active_opportunities,
            'resources_list': resources_list,
            'res_category': res_category,
            'res_categories': MemberResource.CATEGORY_CHOICES,
            'public_docs': public_docs,
            'donations_summary': donations_summary,
            'recent_my_donations': recent_my_donations,
            'my_volunteer_apps': my_volunteer_apps,
            'my_trainee_apps': my_trainee_apps,
            'my_partner_proposals': my_partner_proposals,
            'my_org_messages': my_org_messages,
            'my_event_registrations': my_event_registrations,
            'my_notifications': my_notifications,
            'notif_unread_only': notif_unread_only,
            'faqs': faqs,
            'notif_prefs': notif_prefs,
        }

    def get(self, request):
        profile = _get_or_ensure_profile(request.user)
        form = UserProfileUpdateForm(instance=profile, user=request.user)
        return render(request, self.template_name, self._build_portal_context(request, profile, form))

    def post(self, request):
        profile = _get_or_ensure_profile(request.user)
        form = UserProfileUpdateForm(request.POST, request.FILES, instance=profile, user=request.user)
        if form.is_valid():
            request.user.first_name = form.cleaned_data['first_name']
            request.user.last_name = form.cleaned_data['last_name']
            request.user.email = form.cleaned_data['email']
            request.user.save(update_fields=['first_name', 'last_name', 'email'])
            form.save()
            messages.success(request, "Your profile details have been updated.")
            return redirect(f"{reverse_lazy('accounts:portal')}?tab=profile")
        messages.error(request, "Please correct the highlighted errors.")
        ctx = self._build_portal_context(request, profile, form)
        ctx['active_tab'] = 'profile'
        return render(request, self.template_name, ctx, status=400)


@approved_user_required
def mark_announcement_read_view(request, ann_id):
    """Mark a single MemberAnnouncement as read by the authenticated member (server-side audience check)."""
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    ann = get_object_or_404(MemberAnnouncement, pk=ann_id)
    if not ann.is_visible_to_user(request.user):
        raise PermissionDenied("You do not have permission to access this announcement.")
    MemberAnnouncementRead.objects.get_or_create(announcement=ann, user=request.user)
    if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        return JsonResponse({'ok': True, 'announcement_id': ann.id})
    messages.success(request, f'Marked "{ann.title}" as read.')
    return redirect(f"{reverse_lazy('accounts:portal')}?tab=announcements")


@approved_user_required
def mark_all_announcements_read_view(request):
    """Mark all visible MemberAnnouncements as read for the authenticated member."""
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    visible_qs = MemberAnnouncement.visible_for_user_queryset(request.user)
    existing_ids = set(
        MemberAnnouncementRead.objects.filter(user=request.user, announcement__in=visible_qs)
        .values_list('announcement_id', flat=True)
    )
    new_reads = [
        MemberAnnouncementRead(announcement=ann, user=request.user)
        for ann in visible_qs
        if ann.id not in existing_ids
    ]
    if new_reads:
        MemberAnnouncementRead.objects.bulk_create(new_reads, ignore_conflicts=True)
    messages.success(request, 'All announcements marked as read.')
    return redirect(f"{reverse_lazy('accounts:portal')}?tab=announcements")


@approved_user_required
def member_event_rsvp_view(request, event_id):
    """Register interest / RSVP for a MemberEvent (with server-side audience verification)."""
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    event = get_object_or_404(MemberEvent, pk=event_id, is_published=True)
    if event.audience not in get_user_allowed_audiences(request.user):
        raise PermissionDenied("This event is restricted to a different member audience.")
    if not event.allow_rsvp:
        messages.warning(request, 'Registration is closed for this event.')
        return redirect(f"{reverse_lazy('accounts:portal')}?tab=events")

    status_val = (request.POST.get('status') or MemberEventRegistration.STATUS_ATTENDING).strip().lower()
    if status_val not in dict(MemberEventRegistration.STATUS_CHOICES):
        status_val = MemberEventRegistration.STATUS_ATTENDING
    notes_val = (request.POST.get('notes') or '').strip()[:250]

    if status_val == MemberEventRegistration.STATUS_ATTENDING and event.max_attendees > 0:
        current_count = event.registrations.filter(status=MemberEventRegistration.STATUS_ATTENDING).exclude(user=request.user).count()
        if current_count >= event.max_attendees:
            messages.error(request, 'This event has reached maximum capacity.')
            return redirect(f"{reverse_lazy('accounts:portal')}?tab=events")

    reg, _ = MemberEventRegistration.objects.update_or_create(
        event=event,
        user=request.user,
        defaults={'status': status_val, 'notes': notes_val},
    )
    messages.success(request, f'Your RSVP for "{event.title}" has been saved ({reg.get_status_display()}).')
    return redirect(f"{reverse_lazy('accounts:portal')}?tab=events")


@approved_user_required
def member_resource_download_view(request, resource_id):
    """Download a members-only resource after verifying server-side audience permissions."""
    resource = get_object_or_404(MemberResource, pk=resource_id)
    if not resource.is_visible_to_user(request.user):
        raise PermissionDenied("You do not have permission to download this resource.")
    if not resource.file:
        raise PermissionDenied("File is not available.")

    resource.downloads_count += 1
    resource.save(update_fields=['downloads_count'])

    import mimetypes
    import os
    try:
        file_handle = resource.file.open('rb')
        content_type, _ = mimetypes.guess_type(resource.file.name)
        response = HttpResponse(file_handle.read(), content_type=content_type or 'application/octet-stream')
        filename = os.path.basename(resource.file.name)
        response['Content-Disposition'] = f'attachment; filename="{filename}"'
        file_handle.close()
        return response
    except Exception:
        return redirect(resource.file.url)


@approved_user_required
def portal_contact_submit_view(request):
    """Submit a message from the Member Portal directly to the admin Contact Inbox."""
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    from notifications.models import ContactMessage, Notification

    subject = (request.POST.get('subject') or '').strip()[:200]
    message_body = (request.POST.get('message') or '').strip()
    if not subject or not message_body:
        messages.error(request, 'Please enter both a subject and message.')
        return redirect(f"{reverse_lazy('accounts:portal')}?tab=contact")

    profile = _get_or_ensure_profile(request.user)
    sender_name = request.user.get_full_name() or request.user.username
    sender_email = request.user.email or f'{request.user.username}@member.local'
    sender_phone = profile.phone or ''

    msg_obj = ContactMessage.objects.create(
        name=sender_name,
        email=sender_email,
        phone=sender_phone,
        subject=f'[Member Portal] {subject}'[:200],
        message=message_body,
    )
    Notification.broadcast(
        title=f'Member Message: {subject[:80]}',
        message=f'From {sender_name} (@{request.user.username}): {message_body[:140]}',
        link_url='/dashboard/notifications/',
        target_role='admin',
        notification_type=Notification.TYPE_INFO,
    )
    AuditLog.log(
        'MEMBER_PORTAL_MESSAGE_SENT',
        actor=request.user,
        target_model='ContactMessage',
        target_id=msg_obj.id,
        details=subject,
        request=request,
    )
    messages.success(request, 'Your message has been sent to our team. You can track replies under My Activity.')
    return redirect(f"{reverse_lazy('accounts:portal')}?tab=contact")


@approved_user_required
def portal_update_preferences_view(request):
    """Update email and in-app notification preferences from the Member Portal."""
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    from notifications.models import UserNotificationPreference

    prefs, _ = UserNotificationPreference.objects.get_or_create(user=request.user)
    prefs.email_on_approval = request.POST.get('email_on_approval') == 'on'
    prefs.email_on_role_change = request.POST.get('email_on_role_change') == 'on'
    prefs.email_on_announcements = request.POST.get('email_on_announcements') == 'on'
    prefs.email_on_new_albums = request.POST.get('email_on_new_albums') == 'on'
    prefs.in_app_notifications = request.POST.get('in_app_notifications') == 'on'
    prefs.save()
    messages.success(request, 'Your communication and notification preferences have been saved.')
    return redirect(f"{reverse_lazy('accounts:portal')}?tab=profile")


@approved_user_required
def portal_change_password_view(request):
    """Allow an authenticated member to change their password directly in the Member Portal."""
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    pw_form = PasswordChangeForm(user=request.user, data=request.POST)
    if pw_form.is_valid():
        user = pw_form.save()
        update_session_auth_hash(request, user)
        AuditLog.log('USER_PASSWORD_CHANGED', actor=request.user, details='Password changed via Member Portal', request=request)
        messages.success(request, 'Your password has been updated.')
    else:
        for errs in pw_form.errors.values():
            for err in errs:
                messages.error(request, str(err))
    return redirect(f"{reverse_lazy('accounts:portal')}?tab=profile")


@method_decorator(ratelimit(key='ip', rate='5/m', method='POST', block=False), name='post')
class PasswordResetView(DjangoPasswordResetView):
    template_name = 'accounts/password_reset.html'
    email_template_name = 'accounts/password_reset_email.html'
    subject_template_name = 'accounts/password_reset_subject.txt'
    success_url = reverse_lazy('accounts:password_reset_done')

    def post(self, request, *args, **kwargs):
        if getattr(request, 'limited', False):
            messages.error(
                request,
                "Too many password reset requests. Please wait a minute and try again.",
            )
            return render(request, self.template_name, status=429)
        return super().post(request, *args, **kwargs)

    def form_valid(self, form):
        email = form.cleaned_data.get('email', '').strip()
        if email:
            for user in User.objects.filter(email__iexact=email):
                profile = getattr(user, 'profile', None)
                if profile:
                    profile.last_reset_sent_at = timezone.now()
                    profile.save(update_fields=['last_reset_sent_at'])
        return super().form_valid(form)


class PasswordResetDoneView(DjangoPasswordResetDoneView):
    template_name = 'accounts/password_reset_done.html'


@method_decorator(ratelimit(key='ip', rate='10/m', method='POST', block=False), name='post')
class PasswordResetConfirmView(DjangoPasswordResetConfirmView):
    template_name = 'accounts/password_reset_confirm.html'
    success_url = reverse_lazy('accounts:password_reset_complete')

    def post(self, request, *args, **kwargs):
        if getattr(request, 'limited', False):
            messages.error(request, "Too many reset confirmation attempts. Please wait a minute.")
            return render(request, self.template_name, {'validlink': True}, status=429)
        return super().post(request, *args, **kwargs)


class PasswordResetCompleteView(DjangoPasswordResetCompleteView):
    template_name = 'accounts/password_reset_complete.html'


class DataExportView(ApprovedUserRequiredMixin, View):
    """GDPR Article 20: Right to data portability. Exports full personal data JSON archive."""

    def get(self, request):
        user = request.user
        profile = _get_or_ensure_profile(user)
        pref = getattr(user, 'notification_preferences', None)

        user_data = {
            'metadata': {
                'system': 'Beacons of Hope Community Platform',
                'exported_at': timezone.now().isoformat(),
                'export_type': 'GDPR Personal Data Archive',
            },
            'user_account': {
                'id': user.id,
                'username': user.username,
                'email': user.email,
                'first_name': user.first_name,
                'last_name': user.last_name,
                'date_joined': user.date_joined.isoformat(),
                'last_login': user.last_login.isoformat() if user.last_login else None,
            },
            'profile_details': {
                'phone': profile.phone,
                'role': profile.role,
                'status': profile.status,
                'interest': profile.interest,
                'approved_at': profile.approved_at.isoformat() if profile.approved_at else None,
            },
            'communication_preferences': {
                'email_on_approval': pref.email_on_approval if pref else True,
                'email_on_role_change': pref.email_on_role_change if pref else True,
                'email_on_announcements': pref.email_on_announcements if pref else True,
                'email_on_new_albums': pref.email_on_new_albums if pref else True,
                'in_app_notifications': pref.in_app_notifications if pref else True,
            },
            'notifications_received': [
                {
                    'id': n.id,
                    'title': n.title,
                    'message': n.message,
                    'type': n.notification_type,
                    'created_at': n.created_at.isoformat(),
                    'is_read': n.is_read,
                }
                for n in user.notifications.all()[:100]
            ] if hasattr(user, 'notifications') else [],
        }

        AuditLog.log("GDPR_DATA_EXPORTED", actor=request.user, details="User downloaded personal data archive", request=request)
        response = HttpResponse(json.dumps(user_data, indent=2, default=str), content_type='application/json')
        response['Content-Disposition'] = f'attachment; filename="beacons_personal_data_{user.username}.json"'
        return response


class AccountDeleteView(ApprovedUserRequiredMixin, View):
    """GDPR Article 17: Right to erasure. Authenticated user requests permanent account deletion."""

    def post(self, request):
        user = request.user
        password = request.POST.get('password', '').strip()

        if not user.check_password(password):
            messages.error(request, "Incorrect password. Account deletion aborted for security.")
            return redirect('accounts:portal')

        # Safeguard: prevent deletion of the sole active superuser
        if user.is_superuser:
            active_superusers = User.objects.filter(is_superuser=True, is_active=True).exclude(pk=user.pk).count()
            if active_superusers == 0:
                messages.error(request, "This account is the sole active Super Admin and cannot be self-deleted.")
                return redirect('accounts:portal')

        username = user.username
        AuditLog.log("GDPR_ACCOUNT_DELETED", actor=user, details=f"Self-initiated account deletion for {username}", request=request)
        logout(request)
        user.delete()
        messages.success(request, "Your account and associated personal data have been permanently removed.")
        return redirect('home')
