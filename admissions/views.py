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
from django.views.generic import TemplateView

from accounts.mixins import admin_required
from core.models import AuditLog
from mailer.services import send_templated_email
from notifications.models import Notification
from programs.models import Program
from .forms import CohortForm, TraineeApplicationForm, get_annotated_public_cohorts_queryset
from .models import Cohort, TraineeApplication


class TraineeApplyView(View):
    """Public trainee application form for training cohorts in Kisii County."""
    template_name = 'admissions/apply.html'

    def _build_apply_context(self, form, selected_program=None):
        cohorts = list(form.fields['cohort'].queryset)
        open_cohorts = [c for c in cohorts if c.is_open_for_applications]
        return {
            'form': form,
            'programs': list(Program.objects.filter(is_active=True).order_by('order', 'title')),
            'cohorts': cohorts,
            'open_cohorts': open_cohorts,
            'open_cohorts_count': len(open_cohorts),
            'selected_program_id': selected_program.id if selected_program else (
                int(form['program'].value()) if form['program'].value() and str(form['program'].value()).isdigit() else None
            ),
        }

    def get(self, request):
        initial = {}
        selected_program = None
        program_slug = request.GET.get('program')
        if program_slug:
            selected_program = Program.objects.filter(slug=program_slug, is_active=True).first()
            if selected_program:
                initial['program'] = selected_program

        form = TraineeApplicationForm(initial=initial)
        context = self._build_apply_context(form, selected_program=selected_program)
        return render(request, self.template_name, context)

    def post(self, request):
        form = TraineeApplicationForm(request.POST)
        if form.is_valid():
            from accounts.services import route_submission
            unsaved = form.save(commit=False)
            result = route_submission(
                form.cleaned_data,
                'student',
                request=request,
                instance=unsaved,
                async_email=True,
            )
            application = result['record']
            if result.get('duplicate'):
                messages.info(request, result['message'])
            request.session['last_application_ref'] = application.reference_no
            return redirect('admissions:apply_success')

        context = self._build_apply_context(form)
        return render(request, self.template_name, context)


class ApplySuccessView(TemplateView):
    template_name = 'admissions/apply_success.html'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        ref = self.request.session.get('last_application_ref')
        if ref:
            context['application'] = TraineeApplication.objects.filter(reference_no=ref).first()
        return context


class ApplicationStatusCheckView(View):
    """Self-service endpoint for trainees to verify application status by reference or phone."""
    template_name = 'admissions/check_status.html'

    def get(self, request):
        query = request.GET.get('q', '').strip()
        results = None
        if query:
            results = TraineeApplication.objects.filter(
                Q(reference_no__iexact=query) | Q(phone_whatsapp__icontains=query)
            ).select_related('program', 'cohort')

        context = {
            'query': query,
            'results': results,
        }
        return render(request, self.template_name, context)


# ==========================================
# ADMIN DASHBOARD VIEWS
# ==========================================

@admin_required
def dashboard_admissions_view(request):
    """Central admissions command center for reviewing and admitting youth cohorts."""
    # Cohort creation modal handler
    cohort_form = CohortForm()
    open_cohort_modal = request.GET.get('add_cohort') == '1'
    if request.method == 'POST' and request.POST.get('action') == 'create_cohort':
        cohort_form = CohortForm(request.POST)
        if cohort_form.is_valid():
            cohort = cohort_form.save()
            AuditLog.log(
                'COHORT_CREATED',
                actor=request.user,
                target_model='Cohort',
                target_id=cohort.pk,
                details=f'Created cohort "{cohort.name}" for "{cohort.program.title}" (status={cohort.status}, is_active={cohort.is_active})',
                request=request,
            )
            messages.success(request, f'Cohort "{cohort.name}" was successfully registered.')
            return redirect('dashboard:admissions')
        else:
            open_cohort_modal = True
            messages.error(request, 'Please check errors in the new cohort form.')

    # Querying and filtering applications
    qs = TraineeApplication.objects.select_related('program', 'cohort', 'reviewed_by').filter(is_deleted=False)

    # Search filter
    search_q = request.GET.get('q', '').strip()
    if search_q:
        qs = qs.filter(
            Q(full_name__icontains=search_q) |
            Q(reference_no__icontains=search_q) |
            Q(phone_whatsapp__icontains=search_q) |
            Q(sub_county_ward__icontains=search_q) |
            Q(email__icontains=search_q)
        )

    # Status filter
    status_filter = request.GET.get('status', 'all')
    if status_filter != 'all' and status_filter in dict(TraineeApplication.STATUS_CHOICES):
        qs = qs.filter(status=status_filter)

    # Program filter
    program_filter = request.GET.get('program')
    if program_filter:
        qs = qs.filter(program_id=program_filter)

    # Cohort filter
    cohort_filter = request.GET.get('cohort')
    if cohort_filter:
        qs = qs.filter(cohort_id=cohort_filter)

    # Sorting
    qs = qs.order_by('-applied_at')

    # Metrics (single aggregate query instead of 5 separate COUNT queries)
    app_counts = TraineeApplication.objects.filter(is_deleted=False).aggregate(
        total_count=Count('id'),
        pending_count=Count('id', filter=Q(status=TraineeApplication.STATUS_PENDING)),
        accepted_count=Count('id', filter=Q(status=TraineeApplication.STATUS_ACCEPTED)),
        waitlisted_count=Count('id', filter=Q(status=TraineeApplication.STATUS_WAITLISTED)),
        rejected_count=Count('id', filter=Q(status=TraineeApplication.STATUS_REJECTED)),
    )

    # Pagination
    paginator = Paginator(qs, 20)
    page_number = request.GET.get('page')
    page_obj = paginator.get_page(page_number)

    context = {
        'page_obj': page_obj,
        'total_count': app_counts['total_count'] or 0,
        'pending_count': app_counts['pending_count'] or 0,
        'accepted_count': app_counts['accepted_count'] or 0,
        'waitlisted_count': app_counts['waitlisted_count'] or 0,
        'rejected_count': app_counts['rejected_count'] or 0,
        'status_filter': status_filter,
        'search_q': search_q,
        'program_filter': program_filter,
        'cohort_filter': cohort_filter,
        'programs': list(Program.objects.all().order_by('title')),
        'cohorts': list(
            Cohort.objects.select_related('program')
            .annotate(
                _accepted_count=Count(
                    'applications',
                    filter=Q(
                        applications__status=TraineeApplication.STATUS_ACCEPTED,
                        applications__is_deleted=False,
                    ),
                )
            )
            .order_by('-start_date', 'name')
        ),
        'cohort_form': cohort_form,
        'open_cohort_modal': open_cohort_modal,
    }
    return render(request, 'dashboard/admissions.html', context)


@admin_required
def dashboard_application_detail_view(request, application_id):
    """View full trainee application dossier with motivational essay and guardian contact."""
    application = get_object_or_404(
        TraineeApplication.objects.select_related('program', 'cohort', 'reviewed_by'),
        pk=application_id,
    )
    cohorts = Cohort.objects.filter(is_active=True).order_by('-start_date')
    context = {
        'application': application,
        'cohorts': cohorts,
    }
    return render(request, 'dashboard/application_detail.html', context)


@admin_required
def dashboard_application_status_update(request, application_id):
    """Update applicant status via central lifecycle engine with feedback and cohort seat sync."""
    if request.method == 'POST':
        application = get_object_or_404(TraineeApplication, pk=application_id)
        new_status = request.POST.get('status')
        feedback = request.POST.get('admin_feedback', '').strip()
        cohort_id = request.POST.get('cohort_id')

        if new_status in dict(TraineeApplication.STATUS_CHOICES):
            from accounts.services import transition_application_status
            transition_application_status(
                application,
                new_status,
                actor=request.user,
                feedback=feedback,
                cohort=cohort_id,
                request=request,
                async_email=True,
            )
            messages.success(
                request,
                f'Application {application.reference_no} ({application.full_name}) marked as {application.get_status_display()}.',
            )

    return redirect('dashboard:admissions')


@admin_required
def export_admissions_csv(request):
    """Export cohort admissions roster to CSV format."""
    response = HttpResponse(content_type='text/csv')
    response['Content-Disposition'] = 'attachment; filename="bohn_trainee_admissions.csv"'

    writer = csv.writer(response)
    writer.writerow([
        'Reference No', 'Full Name', 'Email', 'Phone', 'Age', 'Gender',
        'Sub-County / Ward', 'Guardian Contact', 'Program', 'Cohort',
        'Has Computer', 'Status', 'Applied At', 'Admin Feedback',
    ])

    apps = TraineeApplication.objects.select_related('program', 'cohort').all().order_by('-applied_at')
    for a in apps:
        writer.writerow([
            a.reference_no,
            a.full_name,
            a.email,
            a.phone_whatsapp,
            a.age,
            a.gender,
            a.sub_county_ward,
            a.guardian_name_contact,
            a.program.title if a.program else '',
            a.cohort.name if a.cohort else 'Unallocated',
            'Yes' if a.has_computer_access else 'No',
            a.get_status_display(),
            a.applied_at.strftime('%Y-%m-%d %H:%M'),
            a.admin_feedback,
        ])

    return response
