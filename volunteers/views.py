import csv
from django.contrib import messages
from django.contrib.auth.models import User
from django.core.paginator import Paginator
from django.db.models import Count, Q
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views import View
from django.views.generic import DetailView, ListView, TemplateView

from accounts.mixins import admin_required
from core.models import AuditLog, TypedOption
from core.taxonomy import (
    build_iexact_filter_q,
    get_filter_pills_for_scope,
    get_suggestions_for_scope,
    invalidate_scope_suggestions_cache,
    resolve_filter_values,
)
from django.conf import settings
from django.core.cache import cache
from django.utils.decorators import method_decorator
from django.utils.html import format_html
from mailer.models import EmailLog, EmailTemplate
from mailer.services import _deliver_email_worker, render_branded_email, send_templated_email, submit_background_email_task
from notifications.models import Notification
from .forms import VolunteerApplicationForm, VolunteerOpportunityForm
from .models import VolunteerApplication, VolunteerOpportunity

try:
    from django_ratelimit.decorators import ratelimit
except ImportError:
    def ratelimit(*args, **kwargs):
        def decorator(fn):
            return fn
        return decorator


def dispatch_volunteer_application_email(
    application: VolunteerApplication,
    *,
    request=None,
    async_send: bool = True,
    force_new_token: bool = False,
    sender_user=None,
) -> bool:
    """
    Send the post-submission email for a Volunteer or Mentor application:
    - If a User with that email already exists, link the application to that User and send
      an email telling them to log in (never creating a duplicate account).
    - Otherwise issue a 7-day single-use invitation token and send the branded
      Volunteer or Mentor account invitation email in the background with retries.
    - Records delivery status on `application.invitation_email_status` and `EmailLog`
      so failures are visible in the dashboard with a Resend button and never block submission.
    """
    email = (application.email or '').strip()
    if not email:
        return False

    base_url = getattr(settings, 'SITE_URL', 'http://127.0.0.1:8000').rstrip('/')
    existing_user = User.objects.filter(email__iexact=email).first()
    role_title = (
        application.opportunity.title
        if application.opportunity
        else application.get_area_of_interest_display()
    )
    app_role_label = 'Mentor' if application.is_mentor_application else 'Volunteer'
    availability_str = f"{application.available_start_date:%b %d, %Y} to {application.available_end_date:%b %d, %Y}"

    if existing_user and not force_new_token:
        if application.user_id != existing_user.id or application.invitation_email_status != 'existing_user':
            application.user = existing_user
            application.invitation_email_status = 'existing_user'
            application.save(update_fields=['user', 'invitation_email_status'])
        login_path = reverse('accounts:login')
        login_url = request.build_absolute_uri(login_path) if request else f'{base_url}{login_path}'
        return send_templated_email(
            template_key='application_linked_existing_account',
            recipient=email,
            context={
                'name': application.full_name,
                'reference_no': application.reference_no,
                'application_role': app_role_label,
                'role': role_title,
                'login_url': login_url,
            },
            sender_user=sender_user,
            async_send=async_send,
        )

    token = application.issue_invitation_token(expiry_days=7)
    invite_path = reverse('accounts:volunteer_invite_signup', kwargs={'token': token})
    invite_url = request.build_absolute_uri(invite_path) if request else f'{base_url}{invite_path}'
    template_key = 'mentor_application_invite' if application.is_mentor_application else 'volunteer_application_invite'

    try:
        template = EmailTemplate.objects.get(template_key=template_key)
    except EmailTemplate.DoesNotExist:
        EmailTemplate.seed_default_templates()
        template = EmailTemplate.objects.filter(template_key=template_key).first()

    if not template:
        application.invitation_email_status = 'failed'
        application.invitation_last_error = f'Missing EmailTemplate {template_key}'
        application.save(update_fields=['invitation_email_status', 'invitation_last_error'])
        return False

    from mailer.models import EmailConfiguration
    config = EmailConfiguration.get_solo()
    ctx = {
        'name': application.full_name,
        'reference_no': application.reference_no,
        'application_role': app_role_label,
        'role': role_title,
        'phone': application.phone,
        'availability': availability_str,
        'skills_summary': (application.skills_summary or '')[:240],
        'invite_url': invite_url,
        'site_name': config.from_name or 'Beacons of Hope',
        'contact_email': config.reply_to or config.from_email or 'contact@beaconsofhope.org',
    }
    subject, raw_html, text_body = template.render_content(ctx)
    branded_html = render_branded_email(subject, raw_html, ctx)

    is_test_locmem = 'locmem' in getattr(settings, 'EMAIL_BACKEND', '').lower()
    app_id = application.pk

    def _deliver_and_record():
        ok = _deliver_email_worker(
            email,
            subject,
            branded_html,
            text_body,
            sender_user=sender_user,
            max_retries=(0 if is_test_locmem else 2),
        )
        last_log = EmailLog.objects.filter(recipient=email, subject=subject).order_by('-id').first()
        err_msg = (last_log.error_message if last_log and not ok else '') or ''
        VolunteerApplication.objects.filter(pk=app_id).update(
            invitation_email_status=('sent' if ok else 'failed'),
            invitation_last_error=err_msg[:500],
        )
        return ok

    if async_send and not is_test_locmem:
        VolunteerApplication.objects.filter(pk=app_id).update(invitation_email_status='pending', invitation_last_error='')
        submit_background_email_task(_deliver_and_record)
        return True
    else:
        return _deliver_and_record()


class VolunteerListView(ListView):
    model = VolunteerOpportunity
    template_name = 'volunteers/volunteer_list.html'
    context_object_name = 'opportunities'

    def get(self, request, *args, **kwargs):
        from core.taxonomy import resolve_redirect_slug_for_scope
        category = (request.GET.get('category') or '').strip()
        if category and category.lower() != 'all':
            new_slug = resolve_redirect_slug_for_scope(TypedOption.SCOPE_OPPORTUNITY_CATEGORY, category)
            if new_slug and new_slug != category:
                params = request.GET.copy()
                params['category'] = new_slug
                return redirect(f'{request.path}?{params.urlencode()}')
        return super().get(request, *args, **kwargs)

    def get_queryset(self):
        qs = VolunteerOpportunity.objects.filter(is_active=True).order_by('order', 'title')
        category = (self.request.GET.get('category') or '').strip()
        if category and category.lower() != 'all':
            candidates = resolve_filter_values(TypedOption.SCOPE_OPPORTUNITY_CATEGORY, category)
            if candidates:
                qs = qs.filter(build_iexact_filter_q('category', candidates))
        return qs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        active_qs = VolunteerOpportunity.objects.filter(is_active=True)
        raw_cat = (self.request.GET.get('category') or 'all').strip()
        context['current_category'] = raw_cat
        context['current_category_values'] = [v.lower() for v in resolve_filter_values(TypedOption.SCOPE_OPPORTUNITY_CATEGORY, raw_cat)]
        context['categories'] = get_filter_pills_for_scope(TypedOption.SCOPE_OPPORTUNITY_CATEGORY, active_qs, 'category')
        context['total_opportunities'] = active_qs.count()
        return context


class VolunteerOpportunityDetailView(DetailView):
    model = VolunteerOpportunity
    template_name = 'volunteers/opportunity_detail.html'
    context_object_name = 'opportunity'
    slug_url_kwarg = 'slug'

    def get_queryset(self):
        if self.request.user.is_authenticated and (self.request.user.is_staff or self.request.user.is_superuser):
            return VolunteerOpportunity.objects.all()
        return VolunteerOpportunity.objects.filter(is_active=True)


@method_decorator(ratelimit(key='ip', rate='10/m', method='POST', block=False), name='post')
class VolunteerApplyView(View):
    template_name = 'volunteers/apply.html'

    def get(self, request):
        initial = {}
        role_param = (request.GET.get('type') or request.GET.get('application_role') or '').strip().lower()
        if role_param in (VolunteerApplication.ROLE_VOLUNTEER, VolunteerApplication.ROLE_MENTOR):
            initial['application_role'] = role_param
        opp_slug = request.GET.get('role')
        if opp_slug:
            opp = VolunteerOpportunity.objects.filter(slug=opp_slug, is_active=True).first()
            if opp:
                initial['opportunity'] = opp
                initial['area_of_interest'] = opp.get_category_display()
                if 'mentor' in opp.title.lower() or 'mentor' in opp.category.lower():
                    initial.setdefault('application_role', VolunteerApplication.ROLE_MENTOR)

        form = VolunteerApplicationForm(initial=initial)
        context = {
            'form': form,
            'opportunities': VolunteerOpportunity.objects.filter(is_active=True),
        }
        return render(request, self.template_name, context)

    def post(self, request):
        if getattr(request, 'limited', False):
            messages.error(request, 'Too many submissions from your network. Please wait a minute and try again.')
            return render(
                request,
                self.template_name,
                {'form': VolunteerApplicationForm(request.POST, request.FILES), 'opportunities': VolunteerOpportunity.objects.filter(is_active=True)},
                status=429,
            )

        form = VolunteerApplicationForm(request.POST, request.FILES)
        if form.is_valid():
            from accounts.services import route_submission
            unsaved = form.save(commit=False)
            result = route_submission(
                form.cleaned_data,
                unsaved.application_role or 'volunteer',
                request=request,
                instance=unsaved,
                async_email=True,
            )
            application = result['record']
            if result.get('duplicate'):
                messages.info(request, result['message'])
            request.session['last_volunteer_ref'] = application.reference_no
            return redirect('volunteers:apply_success')

        context = {
            'form': form,
            'opportunities': VolunteerOpportunity.objects.filter(is_active=True),
        }
        return render(request, self.template_name, context)


class VolunteerSuccessView(TemplateView):
    template_name = 'volunteers/apply_success.html'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        ref = self.request.session.get('last_volunteer_ref')
        if ref:
            context['application'] = VolunteerApplication.objects.filter(reference_no=ref).first()
        return context


# ==========================================
# ADMIN DASHBOARD VIEWS
# ==========================================

@admin_required
def dashboard_volunteers_view(request, default_role_filter='all'):
    """Admin center for reviewing volunteer and mentor applications and publishing opportunities."""
    opp_form = VolunteerOpportunityForm()
    open_opp_modal = request.GET.get('add_opportunity') == '1'

    if request.method == 'POST' and request.POST.get('action') == 'create_opportunity':
        opp_form = VolunteerOpportunityForm(request.POST)
        if opp_form.is_valid():
            opp = opp_form.save()
            invalidate_scope_suggestions_cache(TypedOption.SCOPE_OPPORTUNITY_CATEGORY)
            cache.delete_many(['home_page_context', 'public_opportunities_list'])
            AuditLog.log(
                'VOLUNTEER_OPPORTUNITY_CREATED',
                actor=request.user,
                target_model='VolunteerOpportunity',
                target_id=opp.pk,
                details=f'Created volunteer opportunity "{opp.title}" (category={opp.category}, is_active={opp.is_active})',
                request=request,
                new_values={'title': opp.title, 'category': opp.category, 'is_active': opp.is_active},
            )
            if opp.is_active:
                opp_url = reverse('volunteers:detail', kwargs={'slug': opp.slug})
                messages.success(
                    request,
                    format_html(
                        'Volunteer opportunity "{}" saved and published on the website. '
                        '<a href="{}" target="_blank" rel="noopener" class="underline font-extrabold ml-1">View on website &rarr;</a>',
                        opp.title,
                        opp_url,
                    ),
                )
            else:
                messages.warning(
                    request,
                    f'Volunteer opportunity "{opp.title}" was saved as Draft / Unpublished (hidden from public site until activated).',
                )
            return redirect('dashboard:volunteers')
        else:
            open_opp_modal = True
            err_summary = '; '.join(
                f'{opp_form.fields[f].label if f in opp_form.fields else f}: {", ".join(errs)}'
                for f, errs in opp_form.errors.items()
            )
            messages.error(request, f'Could not save opportunity — please check: {err_summary}')

    # Query applications
    qs = VolunteerApplication.objects.select_related('opportunity', 'reviewed_by', 'user', 'user__profile').filter(is_deleted=False)

    # Role filter (all / volunteer / mentor / intern)
    role_filter = (request.GET.get('role_filter') or request.GET.get('role') or default_role_filter or 'all').strip().lower()
    if role_filter == VolunteerApplication.ROLE_MENTOR:
        qs = qs.filter(
            Q(application_role=VolunteerApplication.ROLE_MENTOR)
            | Q(applicant_type=VolunteerApplication.TYPE_MENTOR)
            | Q(user__profile__is_mentor=True)
        )
    elif role_filter == VolunteerApplication.ROLE_INTERN:
        qs = qs.filter(
            Q(application_role=VolunteerApplication.ROLE_INTERN)
            | Q(applicant_type=VolunteerApplication.TYPE_INTERN)
            | Q(user__profile__is_intern=True)
        )
    elif role_filter == VolunteerApplication.ROLE_VOLUNTEER:
        qs = qs.filter(
            Q(application_role=VolunteerApplication.ROLE_VOLUNTEER)
            | Q(user__profile__is_volunteer=True)
        )

    # Search
    q = request.GET.get('q', '').strip()
    if q:
        qs = qs.filter(
            Q(full_name__icontains=q) |
            Q(reference_no__icontains=q) |
            Q(email__icontains=q) |
            Q(country_of_origin__icontains=q) |
            Q(area_of_interest__icontains=q)
        )

    # Status filter
    status = request.GET.get('status', 'all')
    if status != 'all' and status in dict(VolunteerApplication.STATUS_CHOICES):
        qs = qs.filter(status=status)

    # Type filter
    applicant_type = request.GET.get('type')
    if applicant_type:
        qs = qs.filter(applicant_type=applicant_type)

    qs = qs.order_by('-created_at')

    # Metrics (single aggregate query)
    vol_counts = VolunteerApplication.objects.filter(is_deleted=False).aggregate(
        total_count=Count('id'),
        pending_count=Count('id', filter=Q(status=VolunteerApplication.STATUS_PENDING)),
        approved_count=Count('id', filter=Q(status=VolunteerApplication.STATUS_APPROVED)),
        international_count=Count('id', filter=Q(applicant_type=VolunteerApplication.TYPE_INTERNATIONAL)),
        volunteers_role_count=Count('id', filter=Q(application_role=VolunteerApplication.ROLE_VOLUNTEER)),
        mentors_role_count=Count('id', filter=Q(application_role=VolunteerApplication.ROLE_MENTOR) | Q(applicant_type=VolunteerApplication.TYPE_MENTOR)),
        failed_invites_count=Count('id', filter=Q(invitation_email_status='failed')),
    )

    paginator = Paginator(qs, 20)
    page_obj = paginator.get_page(request.GET.get('page'))

    opportunities = list(VolunteerOpportunity.objects.all().order_by('order', 'title'))

    context = {
        'page_obj': page_obj,
        'opportunities': opportunities,
        'opp_form': opp_form,
        'open_opp_modal': open_opp_modal,
        'opp_category_suggestions': get_suggestions_for_scope(TypedOption.SCOPE_OPPORTUNITY_CATEGORY),
        'total_count': vol_counts['total_count'] or 0,
        'pending_count': vol_counts['pending_count'] or 0,
        'approved_count': vol_counts['approved_count'] or 0,
        'international_count': vol_counts['international_count'] or 0,
        'volunteers_role_count': vol_counts['volunteers_role_count'] or 0,
        'mentors_role_count': vol_counts['mentors_role_count'] or 0,
        'failed_invites_count': vol_counts['failed_invites_count'] or 0,
        'status_filter': status,
        'applicant_type_filter': applicant_type,
        'role_filter': role_filter,
        'is_mentors_page': (default_role_filter == VolunteerApplication.ROLE_MENTOR),
        'search_q': q,
    }
    return render(request, 'dashboard/volunteers.html', context)


@admin_required
def dashboard_mentors_view(request):
    """Dedicated Mentors list view in the admin dashboard."""
    return dashboard_volunteers_view(request, default_role_filter=VolunteerApplication.ROLE_MENTOR)


@admin_required
def dashboard_volunteer_status_update(request, application_id):
    """Approve, waitlist, or decline volunteer, mentor, and intern applications via central lifecycle engine."""
    if request.method == 'POST':
        app = get_object_or_404(VolunteerApplication, pk=application_id)
        new_status = request.POST.get('status')
        notes = request.POST.get('admin_notes', '').strip()

        if new_status in dict(VolunteerApplication.STATUS_CHOICES):
            from accounts.services import transition_application_status
            transition_application_status(
                app,
                new_status,
                actor=request.user,
                feedback=notes,
                request=request,
                async_email=True,
            )
            messages.success(request, f'Application {app.reference_no} ({app.full_name}) updated to {app.get_status_display()}.')

    next_url = request.POST.get('next')
    if next_url and next_url.startswith('/dashboard/'):
        return redirect(next_url)
    return redirect('dashboard:volunteers')


@admin_required
@ratelimit(key='ip', rate='5/m', method='POST', block=False)
def dashboard_volunteer_resend_invite_view(request, application_id):
    """Admin action to re-issue and resend the 7-day account invitation email."""
    if request.method != 'POST':
        return redirect('dashboard:volunteers')
    if getattr(request, 'limited', False):
        messages.error(request, 'Too many invitation resend attempts. Please wait a minute and try again.')
        return redirect('dashboard:volunteers')

    app = get_object_or_404(VolunteerApplication, pk=application_id)
    ok = dispatch_volunteer_application_email(
        app,
        request=request,
        async_send=False,
        force_new_token=(app.user_id is None),
        sender_user=request.user,
    )
    app.refresh_from_db()
    AuditLog.log(
        'VOLUNTEER_INVITE_RESENT',
        actor=request.user,
        target_model='VolunteerApplication',
        target_id=app.pk,
        details=f'Resent account invitation to {app.email} ({app.reference_no}) — status={app.invitation_email_status}',
        request=request,
    )
    if ok:
        messages.success(request, f'Invitation email sent to {app.email} ({app.reference_no}) at {timezone.localtime(app.invitation_sent_at or timezone.now()):%H:%M}.')
    else:
        messages.error(
            request,
            f'Could not deliver invitation email to {app.email}. Error recorded: {app.invitation_last_error or "Check SMTP settings in Email Engine."}',
        )
    next_url = request.POST.get('next')
    if next_url and next_url.startswith('/dashboard/'):
        return redirect(next_url)
    return redirect('dashboard:volunteers')


@admin_required
def dashboard_opportunity_toggle(request, opp_id):
    """Toggle opportunity active status."""
    if request.method == 'POST':
        opp = get_object_or_404(VolunteerOpportunity, pk=opp_id)
        opp.is_active = not opp.is_active
        opp.save(update_fields=['is_active'])
        from core.models import TypedOption
        from core.taxonomy import invalidate_scope_suggestions_cache
        invalidate_scope_suggestions_cache(TypedOption.SCOPE_OPPORTUNITY_CATEGORY)
        state = 'active' if opp.is_active else 'inactive'
        messages.success(request, f'Opportunity "{opp.title}" is now {state}.')
    return redirect('dashboard:volunteers')


@admin_required
def export_volunteers_csv(request):
    """Export volunteer roster to CSV format."""
    response = HttpResponse(content_type='text/csv')
    response['Content-Disposition'] = 'attachment; filename="bohn_volunteers.csv"'

    writer = csv.writer(response)
    writer.writerow([
        'Reference No', 'Full Name', 'Email', 'Phone', 'Country',
        'Applicant Type', 'Area of Interest', 'Opportunity',
        'Available From', 'Available To', 'Needs Accommodation',
        'Status', 'Created At', 'Admin Notes',
    ])

    apps = VolunteerApplication.objects.select_related('opportunity').all().order_by('-created_at')
    for a in apps:
        writer.writerow([
            a.reference_no,
            a.full_name,
            a.email,
            a.phone,
            a.country_of_origin,
            a.get_applicant_type_display(),
            a.get_area_of_interest_display(),
            a.opportunity.title if a.opportunity else 'General Pool',
            a.available_start_date,
            a.available_end_date,
            'Yes' if a.needs_accommodation else 'No',
            a.get_status_display(),
            a.created_at.strftime('%Y-%m-%d %H:%M'),
            a.admin_notes,
        ])

    return response
