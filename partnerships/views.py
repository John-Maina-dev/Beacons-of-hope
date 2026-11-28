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
from django.views.generic import ListView, TemplateView

from accounts.mixins import admin_required
from accounts.models import user_can_delete, user_can_edit
from core.models import AuditLog, TypedOption
from core.taxonomy import (
    build_iexact_filter_q,
    get_suggestions_for_scope,
    normalize_typed_value,
    resolve_filter_values,
)
from django.core.exceptions import PermissionDenied, ValidationError
from mailer.services import send_templated_email
from notifications.models import Notification
from .forms import PartnerOrganizationForm, PartnershipProposalForm
from .models import PartnerOrganization, PartnershipProposal


class PartnershipShowcaseView(View):
    """Public showcase of institutional partners and proposal submission form."""
    template_name = 'partnerships/partners.html'

    def get(self, request):
        form = PartnershipProposalForm()
        partners = PartnerOrganization.objects.filter(is_active=True).order_by('order', 'name')
        context = {
            'form': form,
            'anchor_partners': partners.filter(build_iexact_filter_q('tier', resolve_filter_values(TypedOption.SCOPE_PARTNER_TIER, PartnerOrganization.TIER_ANCHOR))),
            'tech_partners': partners.filter(build_iexact_filter_q('tier', resolve_filter_values(TypedOption.SCOPE_PARTNER_TIER, PartnerOrganization.TIER_TECH))),
            'academic_partners': partners.filter(build_iexact_filter_q('tier', resolve_filter_values(TypedOption.SCOPE_PARTNER_TIER, PartnerOrganization.TIER_ACADEMIC))),
            'community_partners': partners.filter(build_iexact_filter_q('tier', resolve_filter_values(TypedOption.SCOPE_PARTNER_TIER, PartnerOrganization.TIER_COMMUNITY))),
            'all_partners': partners,
        }
        return render(request, self.template_name, context)

    def post(self, request):
        form = PartnershipProposalForm(request.POST)
        if form.is_valid():
            from accounts.services import route_submission
            unsaved = form.save(commit=False)
            result = route_submission(
                form.cleaned_data,
                'partner',
                request=request,
                instance=unsaved,
                async_email=True,
            )
            proposal = result['record']
            if result.get('duplicate'):
                messages.info(request, result['message'])
            request.session['last_proposal_ref'] = proposal.reference_no
            return redirect('partnerships:proposal_success')

        partners = PartnerOrganization.objects.filter(is_active=True).order_by('order', 'name')
        context = {
            'form': form,
            'anchor_partners': partners.filter(build_iexact_filter_q('tier', resolve_filter_values(TypedOption.SCOPE_PARTNER_TIER, PartnerOrganization.TIER_ANCHOR))),
            'tech_partners': partners.filter(build_iexact_filter_q('tier', resolve_filter_values(TypedOption.SCOPE_PARTNER_TIER, PartnerOrganization.TIER_TECH))),
            'academic_partners': partners.filter(build_iexact_filter_q('tier', resolve_filter_values(TypedOption.SCOPE_PARTNER_TIER, PartnerOrganization.TIER_ACADEMIC))),
            'community_partners': partners.filter(build_iexact_filter_q('tier', resolve_filter_values(TypedOption.SCOPE_PARTNER_TIER, PartnerOrganization.TIER_COMMUNITY))),
            'all_partners': partners,
        }
        return render(request, self.template_name, context)


class ProposalSuccessView(TemplateView):
    template_name = 'partnerships/proposal_success.html'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        ref = self.request.session.get('last_proposal_ref')
        if ref:
            context['proposal'] = PartnershipProposal.objects.filter(reference_no=ref).first()
        return context


# ==========================================
# ADMIN DASHBOARD VIEWS
# ==========================================

@admin_required
def dashboard_partnerships_view(request):
    """Institutional partnerships hub and equipment proposal pipeline."""
    # Add partner organization handler
    partner_form = PartnerOrganizationForm()
    if request.method == 'POST' and request.POST.get('action') == 'create_partner':
        if not user_can_edit(request.user, 'partnerships'):
            raise PermissionDenied('Your role does not have permission to create or edit partnerships.')
        partner_form = PartnerOrganizationForm(request.POST, request.FILES)
        if partner_form.is_valid():
            p = partner_form.save()
            AuditLog.log(
                'PARTNER_ORG_CREATED',
                actor=request.user,
                target_model='PartnerOrganization',
                target_id=p.pk,
                details=f'Registered partner organization "{p.name}" ({p.get_tier_display()})',
                request=request,
                new_values={'name': p.name, 'tier': p.tier},
            )
            messages.success(request, f'Partner "{p.name}" registered successfully.')
            return redirect('dashboard:partnerships')
        else:
            messages.error(request, 'Please check errors in the partner organization form.')

    # Query non-deleted proposals
    qs = PartnershipProposal.objects.select_related('reviewed_by').filter(is_deleted=False)

    # Search filter
    q = request.GET.get('q', '').strip()
    if q:
        qs = qs.filter(
            Q(organization_name__icontains=q) |
            Q(contact_person__icontains=q) |
            Q(email__icontains=q) |
            Q(reference_no__icontains=q) |
            Q(proposal_details__icontains=q)
        )

    # Status filter
    status = request.GET.get('status', 'all')
    if status != 'all' and status in dict(PartnershipProposal.STATUS_CHOICES):
        qs = qs.filter(status=status)

    # Category filter (partner / equipment / sponsor)
    category_filter = (request.GET.get('category') or 'all').strip().lower()
    if category_filter in dict(PartnershipProposal.PROPOSAL_CATEGORY_CHOICES):
        qs = qs.filter(proposal_category=category_filter)

    # Support type filter
    support = (request.GET.get('support') or '').strip()
    if support:
        candidates = resolve_filter_values(TypedOption.SCOPE_PARTNERSHIP_SUPPORT, support)
        if candidates:
            qs = qs.filter(build_iexact_filter_q('support_type', candidates))

    qs = qs.order_by('-submitted_at')

    # Metrics (active / non-deleted proposals)
    all_props = PartnershipProposal.objects.filter(is_deleted=False)
    total_count = all_props.count()
    new_count = all_props.filter(status=PartnershipProposal.STATUS_NEW).count()
    onboarded_count = all_props.filter(
        status__in=[PartnershipProposal.STATUS_ACCEPTED, PartnershipProposal.STATUS_ONBOARDED, PartnershipProposal.STATUS_COMPLETED]
    ).count()
    equipment_count = all_props.filter(
        Q(proposal_category=PartnershipProposal.CATEGORY_EQUIPMENT)
        | Q(support_type__icontains='equipment')
        | Q(support_type__icontains='hardware')
    ).count()
    partner_cat_count = all_props.filter(proposal_category=PartnershipProposal.CATEGORY_PARTNER).count()
    sponsor_cat_count = all_props.filter(proposal_category=PartnershipProposal.CATEGORY_SPONSOR).count()
    deleted_proposals_count = PartnershipProposal.objects.filter(is_deleted=True).count()

    paginator = Paginator(qs, 20)
    page_obj = paginator.get_page(request.GET.get('page'))

    partners = PartnerOrganization.objects.all().order_by('order', 'name')
    support_suggestions = get_suggestions_for_scope(TypedOption.SCOPE_PARTNERSHIP_SUPPORT)
    partner_tier_suggestions = get_suggestions_for_scope(TypedOption.SCOPE_PARTNER_TIER)

    context = {
        'page_obj': page_obj,
        'partners': partners,
        'partner_form': partner_form,
        'total_count': total_count,
        'new_count': new_count,
        'onboarded_count': onboarded_count,
        'equipment_count': equipment_count,
        'partner_cat_count': partner_cat_count,
        'sponsor_cat_count': sponsor_cat_count,
        'deleted_proposals_count': deleted_proposals_count,
        'status_filter': status,
        'category_filter': category_filter,
        'support_filter': support,
        'search_q': q,
        'status_choices': PartnershipProposal.STATUS_CHOICES,
        'org_type_choices': PartnershipProposal.ORG_TYPE_CHOICES,
        'support_type_choices': [(s, s) for s in support_suggestions],
        'support_suggestions': support_suggestions,
        'partner_tier_suggestions': partner_tier_suggestions,
        'tier_choices': [(t, t) for t in partner_tier_suggestions],
    }
    return render(request, 'dashboard/partnerships.html', context)


@admin_required
def dashboard_proposal_detail_view(request, proposal_id):
    """Full detail & edit view for a single Institutional Partnership or Equipment Proposal."""
    prop = get_object_or_404(PartnershipProposal.objects.select_related('reviewed_by', 'deleted_by'), pk=proposal_id)

    if request.method == 'POST':
        op = request.POST.get('op') or request.POST.get('action', 'edit')
        if op == 'delete':
            if not user_can_delete(request.user, 'partnerships'):
                raise PermissionDenied('Your role does not have permission to delete partnership proposals.')
            prop.soft_delete(actor=request.user)
            AuditLog.log(
                'PARTNERSHIP_PROPOSAL_ARCHIVED_TO_TRASH',
                actor=request.user,
                target_model='PartnershipProposal',
                target_id=prop.pk,
                details=f'Moved proposal {prop.reference_no} ({prop.organization_name}) to Trash',
                request=request,
                old_values={'is_deleted': False, 'organization_name': prop.organization_name},
                new_values={'is_deleted': True},
            )
            messages.warning(request, f'Proposal {prop.reference_no} ("{prop.organization_name}") moved to Trash & Archive.')
            return redirect('dashboard:partnerships')

        # Edit / update status & fields
        if not user_can_edit(request.user, 'partnerships'):
            raise PermissionDenied('Your role does not have permission to edit partnership proposals.')

        old_vals = {
            'organization_name': prop.organization_name,
            'contact_person': prop.contact_person,
            'email': prop.email,
            'phone': prop.phone,
            'status': prop.status,
            'org_type': prop.org_type,
            'support_type': prop.support_type,
        }
        prop.organization_name = request.POST.get('organization_name', prop.organization_name).strip()
        prop.contact_person = request.POST.get('contact_person', prop.contact_person).strip()
        prop.email = request.POST.get('email', prop.email).strip()
        prop.phone = request.POST.get('phone', prop.phone).strip()
        prop.website = request.POST.get('website', prop.website).strip()
        if request.POST.get('org_type') in dict(PartnershipProposal.ORG_TYPE_CHOICES):
            prop.org_type = request.POST.get('org_type')
        raw_support = request.POST.get('support_type')
        if raw_support is not None and raw_support.strip():
            try:
                prop.support_type = normalize_typed_value(
                    TypedOption.SCOPE_PARTNERSHIP_SUPPORT,
                    raw_support,
                    field_label='Support / Collaboration Type',
                    max_length=100,
                    required=True,
                )
            except ValidationError as exc:
                messages.error(request, exc.messages[0])
                return redirect('dashboard:partnership_detail', proposal_id=prop.pk)
        details_val = request.POST.get('proposal_details')
        if details_val is None:
            details_val = request.POST.get('proposal_summary')
        if details_val is not None:
            prop.proposal_details = details_val.strip()
        if 'admin_notes' in request.POST:
            prop.admin_notes = request.POST.get('admin_notes', '').strip()
        if request.POST.get('status') in dict(PartnershipProposal.STATUS_CHOICES):
            prop.status = request.POST.get('status')
            prop.reviewed_at = timezone.now()
            prop.reviewed_by = request.user
        prop.save()

        new_vals = {
            'organization_name': prop.organization_name,
            'contact_person': prop.contact_person,
            'email': prop.email,
            'phone': prop.phone,
            'status': prop.status,
            'org_type': prop.org_type,
            'support_type': prop.support_type,
        }
        AuditLog.log(
            'PARTNERSHIP_PROPOSAL_UPDATED',
            actor=request.user,
            target_model='PartnershipProposal',
            target_id=prop.pk,
            details=f'Updated proposal {prop.reference_no} ({prop.organization_name}) -> {prop.get_status_display()}',
            request=request,
            old_values=old_vals,
            new_values=new_vals,
        )
        messages.success(request, f'Proposal {prop.reference_no} ("{prop.organization_name}") updated.')
        return redirect('dashboard:partnership_detail', proposal_id=prop.pk)

    support_suggestions = get_suggestions_for_scope(TypedOption.SCOPE_PARTNERSHIP_SUPPORT)
    context = {
        'proposal': prop,
        'status_choices': PartnershipProposal.STATUS_CHOICES,
        'org_type_choices': PartnershipProposal.ORG_TYPE_CHOICES,
        'support_type_choices': [(s, s) for s in support_suggestions],
        'support_suggestions': support_suggestions,
    }
    return render(request, 'dashboard/partnership_detail.html', context)


@admin_required
def dashboard_proposal_status_update(request, proposal_id):
    """Update status and admin notes of a partnership proposal and promote PartnerOrganization & User on acceptance."""
    if request.method == 'POST':
        prop = get_object_or_404(PartnershipProposal, pk=proposal_id)
        new_status = request.POST.get('status')
        notes = (request.POST.get('admin_notes') or '').strip()

        if new_status in dict(PartnershipProposal.STATUS_CHOICES):
            from accounts.services import transition_application_status
            transition_application_status(
                prop,
                new_status,
                actor=request.user,
                feedback=notes,
                request=request,
                async_email=True,
            )
            messages.success(
                request,
                f'Proposal {prop.reference_no} ({prop.organization_name}) marked as {prop.get_status_display()}.',
            )

    if request.POST.get('next') == 'detail':
        return redirect('dashboard:partnership_detail', proposal_id=proposal_id)
    return redirect('dashboard:partnerships')


@admin_required
def dashboard_partner_toggle(request, partner_id):
    """Toggle partner active status."""
    if request.method == 'POST':
        p = get_object_or_404(PartnerOrganization, pk=partner_id)
        p.is_active = not p.is_active
        p.save(update_fields=['is_active'])
        state = 'active' if p.is_active else 'inactive'
        AuditLog.log(
            'PARTNER_ORG_TOGGLED',
            actor=request.user,
            target_model='PartnerOrganization',
            target_id=p.pk,
            details=f'Toggled partner organization "{p.name}" to {state}',
            request=request,
        )
        messages.success(request, f'Partner "{p.name}" is now {state}.')
    return redirect('dashboard:partnerships')


@admin_required
def dashboard_partner_delete(request, partner_id):
    """Delete a partner organization."""
    if request.method == 'POST':
        p = get_object_or_404(PartnerOrganization, pk=partner_id)
        name = p.name
        p.delete()
        AuditLog.log(
            'PARTNER_ORG_DELETED',
            actor=request.user,
            target_model='PartnerOrganization',
            target_id=partner_id,
            details=f'Deleted partner organization "{name}"',
            request=request,
            old_values={'name': name},
        )
        messages.warning(request, f'Partner organization "{name}" was deleted.')
    return redirect('dashboard:partnerships')


@admin_required
def export_partnerships_csv(request):
    """Export partnership proposals to CSV format."""
    response = HttpResponse(content_type='text/csv')
    response['Content-Disposition'] = 'attachment; filename="bohn_partnership_proposals.csv"'

    writer = csv.writer(response)
    writer.writerow([
        'Reference No', 'Organization Name', 'Contact Person', 'Email',
        'Phone', 'Website', 'Org Type', 'Support Type', 'Status',
        'Submitted At', 'Admin Notes',
    ])

    props = PartnershipProposal.objects.filter(is_deleted=False).order_by('-submitted_at')
    for p in props:
        writer.writerow([
            p.reference_no,
            p.organization_name,
            p.contact_person,
            p.email,
            p.phone,
            p.website,
            p.get_org_type_display(),
            p.get_support_type_display(),
            p.get_status_display(),
            p.submitted_at.strftime('%Y-%m-%d %H:%M'),
            p.admin_notes,
        ])

    return response
