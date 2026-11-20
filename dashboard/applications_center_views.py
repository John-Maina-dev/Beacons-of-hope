import csv
import io
from datetime import datetime
from django.contrib import messages
from django.contrib.auth.models import User
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone

from accounts.mixins import admin_required
from accounts.models import user_can_delete, user_can_edit
from accounts.services import (
    dispatch_application_invitation_or_confirm,
    process_application_reminders_and_escalations,
    reclassify_application,
    transition_application_status,
)
from admissions.models import Cohort, TraineeApplication
from core.models import ApplicationTypeConfig, AuditLog
from mailer.models import EmailLog, EmailTemplate
from notifications.models import ContactMessage
from partnerships.models import PartnershipProposal
from volunteers.models import VolunteerApplication


def _resolve_record(source_type: str, record_id: int):
    """Fetch an application record from its underlying model based on source_type."""
    st = (source_type or '').strip().lower()
    if st == 'student':
        return get_object_or_404(
            TraineeApplication.objects.select_related('program', 'cohort', 'user', 'reviewed_by'),
            pk=record_id,
        )
    if st in ('volunteer', 'mentor', 'intern'):
        return get_object_or_404(
            VolunteerApplication.objects.select_related('opportunity', 'user', 'reviewed_by'),
            pk=record_id,
        )
    if st in ('partner', 'equipment', 'sponsor'):
        return get_object_or_404(
            PartnershipProposal.objects.select_related('user', 'partner_organization', 'reviewed_by'),
            pk=record_id,
        )
    if st == 'enquiry':
        return get_object_or_404(
            ContactMessage.objects.select_related('user'),
            pk=record_id,
        )
    raise PermissionDenied(f'Unknown application type: {source_type}')


def _normalize_unified_item(record) -> dict:
    """Convert any domain application record into a unified dict for the Applications Center table."""
    t_key = getattr(record, 'application_type_key', 'volunteer')
    type_labels = dict(ApplicationTypeConfig.TYPE_CHOICES)

    if isinstance(record, TraineeApplication):
        name = record.full_name
        email = record.email
        phone = record.phone_whatsapp
        context_title = record.program.title if record.program else 'Training Pathway'
        context_subtitle = record.cohort.name if record.cohort else 'Unallocated Cohort'
        submitted_at = record.applied_at
        cohort_id = record.cohort_id
        is_accepted = record.status == TraineeApplication.STATUS_ACCEPTED
    elif isinstance(record, VolunteerApplication):
        name = record.full_name
        email = record.email
        phone = record.phone
        context_title = record.opportunity.title if record.opportunity else record.get_area_of_interest_display()
        context_subtitle = f'{record.get_applicant_type_display()} • {record.country_of_origin}'
        submitted_at = record.created_at
        cohort_id = None
        is_accepted = record.status == VolunteerApplication.STATUS_APPROVED
    elif isinstance(record, PartnershipProposal):
        name = record.contact_person
        email = record.email
        phone = record.phone
        context_title = record.organization_name
        context_subtitle = record.get_support_type_display()
        submitted_at = record.submitted_at
        cohort_id = None
        is_accepted = record.status in (
            PartnershipProposal.STATUS_ACCEPTED,
            PartnershipProposal.STATUS_ONBOARDED,
            PartnershipProposal.STATUS_COMPLETED,
        )
    else:
        name = record.name
        email = record.email
        phone = record.phone
        context_title = record.subject
        context_subtitle = (record.message or '')[:80]
        submitted_at = record.created_at
        cohort_id = None
        is_accepted = record.status == ContactMessage.STATUS_RESPONDED

    return {
        'id': record.pk,
        'composite_id': f'{t_key}:{record.pk}',
        'source_type': t_key,
        'type_label': type_labels.get(t_key, t_key.title()),
        'reference_no': record.reference_no or f'ENQ-{record.pk}',
        'name': name,
        'email': email,
        'phone': phone,
        'context_title': context_title,
        'context_subtitle': context_subtitle,
        'status': record.status,
        'status_display': record.get_status_display() if hasattr(record, 'get_status_display') else record.status.title(),
        'is_accepted': is_accepted,
        'needs_review': bool(getattr(record, 'needs_review', False)),
        'review_reason': getattr(record, 'review_reason', ''),
        'detected_type': getattr(record, 'detected_type', ''),
        'user': getattr(record, 'user', None),
        'invitation_email_status': getattr(record, 'invitation_email_status', ''),
        'submitted_at': submitted_at,
        'cohort_id': cohort_id,
        'detail_url': reverse('dashboard:application_center_detail', kwargs={'source_type': t_key, 'record_id': record.pk}),
        'record': record,
    }


def _collect_unified_applications(request) -> tuple[list[dict], dict]:
    """Gather, count, filter, and sort all applications across the 4 intake tables."""
    ApplicationTypeConfig.seed_defaults()

    trainees = list(
        TraineeApplication.objects.select_related('program', 'cohort', 'user', 'user__profile')
        .filter(is_deleted=False)
    )
    volunteers = list(
        VolunteerApplication.objects.select_related('opportunity', 'user', 'user__profile')
        .filter(is_deleted=False)
    )
    proposals = list(
        PartnershipProposal.objects.select_related('user', 'user__profile', 'partner_organization')
        .filter(is_deleted=False)
    )
    enquiries = list(
        ContactMessage.objects.select_related('user', 'user__profile')
        .filter(is_deleted=False)
        .exclude(status=ContactMessage.STATUS_RECLASSIFIED)
    )

    all_items = (
        [_normalize_unified_item(r) for r in trainees]
        + [_normalize_unified_item(r) for r in volunteers]
        + [_normalize_unified_item(r) for r in proposals]
        + [_normalize_unified_item(r) for r in enquiries]
    )

    counts = {
        'all': len(all_items),
        'student': sum(1 for i in all_items if i['source_type'] == 'student'),
        'volunteer': sum(1 for i in all_items if i['source_type'] == 'volunteer'),
        'mentor': sum(1 for i in all_items if i['source_type'] == 'mentor'),
        'intern': sum(1 for i in all_items if i['source_type'] == 'intern'),
        'partner': sum(1 for i in all_items if i['source_type'] == 'partner'),
        'equipment': sum(1 for i in all_items if i['source_type'] == 'equipment'),
        'sponsor': sum(1 for i in all_items if i['source_type'] == 'sponsor'),
        'enquiry': sum(1 for i in all_items if i['source_type'] == 'enquiry'),
        'needs_review': sum(1 for i in all_items if i['needs_review']),
    }

    # Filter by tab/type
    tab = (request.GET.get('type') or request.GET.get('tab') or 'all').strip().lower()
    filtered = all_items
    if tab == 'needs_review':
        filtered = [i for i in filtered if i['needs_review']]
    elif tab != 'all' and tab in counts:
        filtered = [i for i in filtered if i['source_type'] == tab]

    # Search filter
    q = (request.GET.get('q') or '').strip().lower()
    if q:
        filtered = [
            i for i in filtered
            if q in (i['name'] or '').lower()
            or q in (i['email'] or '').lower()
            or q in (i['phone'] or '').lower()
            or q in (i['reference_no'] or '').lower()
            or q in (i['context_title'] or '').lower()
            or q in (i['context_subtitle'] or '').lower()
        ]

    # Status filter
    status_f = (request.GET.get('status') or 'all').strip().lower()
    if status_f != 'all':
        if status_f == 'pending':
            filtered = [i for i in filtered if i['status'] in ('pending', 'new', 'submitted')]
        elif status_f == 'accepted':
            filtered = [i for i in filtered if i['status'] in ('accepted', 'approved', 'partner_onboarded', 'completed', 'responded')]
        elif status_f == 'rejected':
            filtered = [i for i in filtered if i['status'] in ('rejected', 'declined')]
        else:
            filtered = [i for i in filtered if i['status'] == status_f]

    # Cohort filter
    cohort_f = (request.GET.get('cohort') or '').strip()
    if cohort_f.isdigit():
        c_id = int(cohort_f)
        filtered = [i for i in filtered if i['cohort_id'] == c_id]

    # Date range filter
    date_from = (request.GET.get('date_from') or '').strip()
    date_to = (request.GET.get('date_to') or '').strip()
    if date_from:
        try:
            df = datetime.strptime(date_from, '%Y-%m-%d').date()
            filtered = [i for i in filtered if i['submitted_at'] and i['submitted_at'].date() >= df]
        except ValueError:
            pass
    if date_to:
        try:
            dt = datetime.strptime(date_to, '%Y-%m-%d').date()
            filtered = [i for i in filtered if i['submitted_at'] and i['submitted_at'].date() <= dt]
        except ValueError:
            pass

    # Sorting
    sort_by = (request.GET.get('sort') or '-date').strip()
    if sort_by == 'date':
        filtered.sort(key=lambda x: x['submitted_at'] or timezone.now())
    elif sort_by == 'name':
        filtered.sort(key=lambda x: (x['name'] or '').lower())
    elif sort_by == 'status':
        filtered.sort(key=lambda x: x['status'])
    else:
        filtered.sort(key=lambda x: x['submitted_at'] or timezone.now(), reverse=True)

    return filtered, counts


@admin_required
def applications_center_view(request):
    """
    Unified Applications Center with tabs per type + All + Needs Review, search,
    filters (status, cohort, date), sorting, pagination, bulk actions, and CSV/Excel export.
    """
    filtered_items, counts = _collect_unified_applications(request)
    paginator = Paginator(filtered_items, 20)
    page_obj = paginator.get_page(request.GET.get('page'))

    tab = (request.GET.get('type') or request.GET.get('tab') or 'all').strip().lower()
    cohorts = list(Cohort.objects.select_related('program').filter(is_active=True).order_by('-start_date'))
    type_configs = list(ApplicationTypeConfig.objects.all().order_by('id'))

    context = {
        'page_obj': page_obj,
        'counts': counts,
        'active_tab': tab,
        'search_q': request.GET.get('q', '').strip(),
        'status_filter': request.GET.get('status', 'all').strip(),
        'cohort_filter': request.GET.get('cohort', '').strip(),
        'date_from': request.GET.get('date_from', '').strip(),
        'date_to': request.GET.get('date_to', '').strip(),
        'sort_by': request.GET.get('sort', '-date').strip(),
        'cohorts': cohorts,
        'type_configs': type_configs,
        'reclassify_choices': [
            ('student', 'Student / Trainee Admission'),
            ('volunteer', 'Volunteer'),
            ('mentor', 'Mentor'),
            ('intern', 'Intern'),
            ('partner', 'Partner (Institutional)'),
            ('equipment', 'Equipment Proposal'),
            ('sponsor', 'Sponsor / Supporter'),
        ],
    }
    return render(request, 'dashboard/applications_center.html', context)


@admin_required
def application_center_detail_view(request, source_type: str, record_id: int):
    """
    Unified Application Detail page showing all submitted data, linked User account & cross-application
    history, internal notes, status timeline, and one-click actions: Approve, Reject, Waitlist,
    Request More Info, Reclassify, Resend Email, Resend Account Invitation, Edit, and Soft Delete.
    """
    record = _resolve_record(source_type, record_id)
    item = _normalize_unified_item(record)
    t_key = item['source_type']
    config = ApplicationTypeConfig.get_for_type(t_key)

    if request.method == 'POST':
        action = (request.POST.get('action') or '').strip().lower()

        if action in ('approve', 'reject', 'waitlist', 'more_info', 'under_review', 'withdrawn'):
            feedback = (request.POST.get('feedback') or request.POST.get('admin_notes') or '').strip()
            cohort_id = request.POST.get('cohort_id')
            transition_application_status(
                record,
                action,
                actor=request.user,
                feedback=feedback,
                cohort=cohort_id,
                request=request,
                async_email=True,
            )
            messages.success(
                request,
                f'Application {item["reference_no"]} ({item["name"]}) updated to {record.get_status_display() if hasattr(record, "get_status_display") else record.status}.',
            )
            return redirect('dashboard:application_center_detail', source_type=record.application_type_key, record_id=record.pk)

        elif action == 'add_note':
            note_text = (request.POST.get('internal_note') or '').strip()
            if note_text and hasattr(record, 'append_internal_note'):
                record.append_internal_note(request.user.username, note_text)
                record.save(update_fields=['internal_notes_log'])
                AuditLog.log(
                    'APPLICATION_NOTE_ADDED',
                    actor=request.user,
                    target_model=record.__class__.__name__,
                    target_id=record.pk,
                    details=f'Added internal note on {item["reference_no"]}: {note_text[:120]}',
                    request=request,
                )
                messages.success(request, 'Internal note saved to application dossier.')
            return redirect('dashboard:application_center_detail', source_type=t_key, record_id=record.pk)

        elif action == 'reclassify':
            new_type = (request.POST.get('new_type') or '').strip().lower()
            note_text = (request.POST.get('reclassify_note') or '').strip()
            if new_type:
                res = reclassify_application(
                    record,
                    new_type,
                    actor=request.user,
                    note=note_text,
                    request=request,
                )
                new_rec = res['record']
                messages.success(
                    request,
                    f'Reclassified {res["old_reference_no"]} ({res["old_type"]}) -> {res["new_reference_no"]} ({res["new_type"]}).',
                )
                return redirect(
                    'dashboard:application_center_detail',
                    source_type=new_rec.application_type_key,
                    record_id=new_rec.pk,
                )

        elif action in ('resend_invite', 'resend_email'):
            ok = dispatch_application_invitation_or_confirm(
                record,
                config=config,
                request=request,
                async_send=False,
                force_new_token=(action == 'resend_invite' and getattr(record, 'user_id', None) is None),
                sender_user=request.user,
            )
            AuditLog.log(
                'APPLICATION_EMAIL_RESENT',
                actor=request.user,
                target_model=record.__class__.__name__,
                target_id=record.pk,
                details=f'Resent {action} to {item["email"]} for {item["reference_no"]} (ok={ok})',
                request=request,
            )
            if ok:
                messages.success(request, f'Email sent to {item["email"]} for {item["reference_no"]}.')
            else:
                messages.error(request, f'Could not deliver email to {item["email"]}. Check Email Engine logs.')
            return redirect('dashboard:application_center_detail', source_type=t_key, record_id=record.pk)

        elif action == 'soft_delete':
            scope = 'partnerships' if t_key in ('partner', 'equipment', 'sponsor') else 'people'
            if not user_can_delete(request.user, scope):
                raise PermissionDenied('Only authorized administrators can delete applications.')
            record.soft_delete(actor=request.user)
            AuditLog.log(
                'APPLICATION_ARCHIVED_TO_TRASH',
                actor=request.user,
                target_model=record.__class__.__name__,
                target_id=record.pk,
                details=f'Moved application {item["reference_no"]} ({item["name"]}) to Trash',
                request=request,
            )
            messages.warning(request, f'Application {item["reference_no"]} moved to Trash & Archive.')
            return redirect('dashboard:applications_center')

    # Gather cross-application history for the same person (by user or email)
    email = (item['email'] or '').strip().lower()
    linked_user = item['user'] or (User.objects.filter(email__iexact=email).first() if email else None)
    person_history = []
    if email or linked_user:
        q_p = Q()
        if linked_user:
            q_p |= Q(user=linked_user)
        if email:
            q_p |= Q(email__iexact=email)

        for r in TraineeApplication.objects.filter(q_p, is_deleted=False):
            person_history.append(_normalize_unified_item(r))
        for r in VolunteerApplication.objects.filter(q_p, is_deleted=False):
            person_history.append(_normalize_unified_item(r))
        for r in PartnershipProposal.objects.filter(q_p, is_deleted=False):
            person_history.append(_normalize_unified_item(r))
        for r in ContactMessage.objects.filter(q_p, is_deleted=False):
            person_history.append(_normalize_unified_item(r))

    recent_emails = list(EmailLog.objects.filter(recipient__iexact=email).order_by('-sent_at')[:10]) if email else []
    cohorts = list(Cohort.objects.select_related('program').filter(is_active=True).order_by('-start_date'))

    context = {
        'item': item,
        'record': record,
        'config': config,
        'linked_user': linked_user,
        'person_history': person_history,
        'recent_emails': recent_emails,
        'cohorts': cohorts,
        'reclassify_choices': [
            ('student', 'Student / Trainee Admission'),
            ('volunteer', 'Volunteer'),
            ('mentor', 'Mentor'),
            ('intern', 'Intern'),
            ('partner', 'Partner (Institutional)'),
            ('equipment', 'Equipment Proposal'),
            ('sponsor', 'Sponsor / Supporter'),
        ],
    }
    return render(request, 'dashboard/application_center_detail.html', context)


@admin_required
def applications_center_bulk_action_view(request):
    """Bulk approve, reject, or reclassify selected applications from the Applications Center."""
    if request.method != 'POST':
        return redirect('dashboard:applications_center')

    bulk_action = (request.POST.get('bulk_action') or '').strip().lower()
    selected = request.POST.getlist('selected_applications')
    reclassify_to = (request.POST.get('bulk_reclassify_type') or '').strip().lower()
    feedback = (request.POST.get('bulk_feedback') or '').strip()

    if not selected:
        messages.warning(request, 'Please select at least one application.')
        return redirect('dashboard:applications_center')

    processed = 0
    for comp_id in selected:
        if ':' not in comp_id:
            continue
        s_type, r_id_str = comp_id.split(':', 1)
        if not r_id_str.isdigit():
            continue
        try:
            rec = _resolve_record(s_type, int(r_id_str))
        except Exception:
            continue

        if bulk_action in ('approve', 'reject', 'waitlist'):
            transition_application_status(
                rec,
                bulk_action,
                actor=request.user,
                feedback=feedback,
                request=request,
                async_email=True,
            )
            processed += 1
        elif bulk_action == 'reclassify' and reclassify_to:
            reclassify_application(
                rec,
                reclassify_to,
                actor=request.user,
                note=feedback,
                request=request,
            )
            processed += 1

    AuditLog.log(
        f'APPLICATIONS_CENTER_BULK_{bulk_action.upper()}',
        actor=request.user,
        target_model='ApplicationsCenter',
        target_id=str(processed),
        details=f'Executed bulk "{bulk_action}" on {processed} application(s)',
        request=request,
    )
    messages.success(request, f'Successfully applied "{bulk_action}" to {processed} application(s).')
    return redirect(request.POST.get('next') or 'dashboard:applications_center')


@admin_required
def applications_center_export_view(request, fmt: str = 'csv'):
    """Export filtered applications from the Applications Center to CSV or Excel (.xlsx)."""
    filtered_items, _ = _collect_unified_applications(request)
    headers = [
        'Reference No', 'Application Type', 'Applicant / Contact Name', 'Email', 'Phone',
        'Context / Pathway / Organization', 'Details / Cohort / Support Type',
        'Status', 'Needs Review', 'Linked Username', 'Invitation Status', 'Submitted At',
    ]
    rows = []
    for i in filtered_items:
        rows.append([
            i['reference_no'],
            i['type_label'],
            i['name'],
            i['email'],
            i['phone'],
            i['context_title'],
            i['context_subtitle'],
            i['status_display'],
            'Yes' if i['needs_review'] else 'No',
            i['user'].username if i['user'] else 'Unlinked',
            i['invitation_email_status'],
            i['submitted_at'].strftime('%Y-%m-%d %H:%M') if i['submitted_at'] else '',
        ])

    if fmt.lower() == 'xlsx':
        try:
            import openpyxl
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.title = 'Applications'
            ws.append(headers)
            for r in rows:
                ws.append(r)
            buf = io.BytesIO()
            wb.save(buf)
            buf.seek(0)
            response = HttpResponse(
                buf.getvalue(),
                content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
            )
            response['Content-Disposition'] = 'attachment; filename="bohn_applications_center.xlsx"'
            return response
        except ImportError:
            pass

    response = HttpResponse(content_type='text/csv')
    response['Content-Disposition'] = 'attachment; filename="bohn_applications_center.csv"'
    writer = csv.writer(response)
    writer.writerow(headers)
    for r in rows:
        writer.writerow(r)
    return response


@admin_required
def automation_settings_view(request):
    """
    Super Admin Automation Settings page:
    Configure per-application-type auto-approval, account invitations, notification recipients,
    reminder days, and email templates, plus trigger Reminders & Escalations on demand.
    """
    ApplicationTypeConfig.seed_defaults()
    EmailTemplate.seed_default_templates()

    if request.method == 'POST':
        if not request.user.is_superuser and getattr(getattr(request.user, 'profile', None), 'role', '') != 'super_admin':
            raise PermissionDenied('Only the Super Admin can modify Automation Settings.')

        action = (request.POST.get('action') or 'save_config').strip()
        if action == 'run_reminders':
            res = process_application_reminders_and_escalations(actor=request.user, dry_run=False, async_email=True)
            AuditLog.log(
                'APPLICATION_REMINDERS_EXECUTED',
                actor=request.user,
                target_model='ApplicationTypeConfig',
                target_id='all',
                details=(
                    f'Executed reminders & escalations: staff_reminders={res["staff_reminders"]}, '
                    f'applicant_reminders={res["applicant_reminders"]}, expired_invitations={res["expired_invitations"]}'
                ),
                request=request,
            )
            messages.success(
                request,
                f'Reminders & escalations executed: {res["staff_reminders"]} staff escalation(s), '
                f'{res["applicant_reminders"]} applicant account reminder(s), and {res["expired_invitations"]} stale invitation(s) expired.',
            )
            return redirect('dashboard:automation_settings')

        type_key = (request.POST.get('type_key') or '').strip()
        cfg = get_object_or_404(ApplicationTypeConfig, type_key=type_key)
        cfg.auto_approve = request.POST.get('auto_approve') == 'on'
        cfg.send_account_invite = request.POST.get('send_account_invite') == 'on'
        cfg.coordinator_title = (request.POST.get('coordinator_title') or cfg.coordinator_title).strip()[:100]
        cfg.notify_roles = (request.POST.get('notify_roles') or 'super_admin,admin').strip()[:150]
        cfg.staff_recipient_emails = (request.POST.get('staff_recipient_emails') or '').strip()
        cfg.send_staff_email_digest = request.POST.get('send_staff_email_digest') == 'on'
        cfg.reminder_pending_days = max(1, int(request.POST.get('reminder_pending_days') or 3))
        cfg.reminder_incomplete_days = max(1, int(request.POST.get('reminder_incomplete_days') or 2))
        cfg.invitation_expiry_days = max(1, int(request.POST.get('invitation_expiry_days') or 7))
        cfg.tpl_submission_confirm = (request.POST.get('tpl_submission_confirm') or cfg.tpl_submission_confirm).strip()
        cfg.tpl_under_review = (request.POST.get('tpl_under_review') or cfg.tpl_under_review).strip()
        cfg.tpl_more_info = (request.POST.get('tpl_more_info') or cfg.tpl_more_info).strip()
        cfg.tpl_accepted = (request.POST.get('tpl_accepted') or cfg.tpl_accepted).strip()
        cfg.tpl_waitlisted = (request.POST.get('tpl_waitlisted') or cfg.tpl_waitlisted).strip()
        cfg.tpl_rejected = (request.POST.get('tpl_rejected') or cfg.tpl_rejected).strip()
        cfg.save()

        AuditLog.log(
            'AUTOMATION_SETTING_UPDATED',
            actor=request.user,
            target_model='ApplicationTypeConfig',
            target_id=cfg.pk,
            details=(
                f'Updated automation settings for {cfg.label} '
                f'(auto_approve={cfg.auto_approve}, send_account_invite={cfg.send_account_invite}, '
                f'reminder_pending_days={cfg.reminder_pending_days})'
            ),
            request=request,
        )
        messages.success(request, f'Automation settings for "{cfg.label}" saved.')
        return redirect('dashboard:automation_settings')

    configs = list(ApplicationTypeConfig.objects.all().order_by('id'))
    templates = list(EmailTemplate.objects.all().order_by('name'))
    return render(
        request,
        'dashboard/automation_settings.html',
        {
            'configs': configs,
            'email_templates': templates,
        },
    )
