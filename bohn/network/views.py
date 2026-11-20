import json
import secrets
from functools import wraps

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.models import User
from django.contrib.auth.tokens import default_token_generator
from django.core.paginator import Paginator
from django.db.models import Avg, Count, Q, Sum
from django.http import Http404, HttpResponseForbidden, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse, reverse_lazy
from django.utils import timezone
from django.utils.encoding import force_bytes
from django.utils.http import url_has_allowed_host_and_scheme, urlsafe_base64_encode
from django.views.decorators.http import require_POST
from django.views.generic import CreateView, DetailView, FormView, ListView, TemplateView

from .forms import (
    BroadcastEmailForm,
    ContactForm,
    DonationForm,
    HeroSlideForm,
    NewsletterForm,
    PartnershipInquiryForm,
    SessionMediaForm,
    SiteSettingsForm,
    SmtpSettingsForm,
    TraineeApplicationForm,
    UserLoginForm,
    UserProfileForm,
    UserRegisterForm,
    VolunteerApplicationForm,
)
from .models import (
    ContactMessage,
    Donation,
    EmailLog,
    HeroSlide,
    ImpactMetric,
    ImpactStory,
    NewsletterSubscriber,
    PartnershipInquiry,
    Program,
    SessionMedia,
    SiteSettings,
    SystemNotification,
    TeamMember,
    TraineeApplication,
    TransparencyDocument,
    UserProfile,
    VolunteerApplication,
)
from .utils.email_service import get_dynamic_email_backend, send_bohn_email

FORM_ERROR_MESSAGE = 'Please correct the highlighted fields and try again.'


# ---------------------------------------------------------------------------
# Access Control Decorators
# ---------------------------------------------------------------------------

def admin_required(view_func):
    """Ensure the user is logged in and holds Admin or Staff privileges."""
    @wraps(view_func)
    def _wrapped_view(request, *args, **kwargs):
        if not request.user.is_authenticated:
            messages.info(request, 'Please sign in with staff credentials to access the Admin Command Center.')
            return redirect(f"{reverse('login')}?next={request.path}")
        profile = getattr(request.user, 'profile', None)
        is_admin = (
            request.user.is_superuser
            or request.user.is_staff
            or (profile and profile.role in (UserProfile.ROLE_ADMIN, UserProfile.ROLE_STAFF))
        )
        if not is_admin:
            messages.error(request, 'You do not have administrative permissions to view this command center.')
            return redirect('portal')
        return view_func(request, *args, **kwargs)
    return _wrapped_view


# ---------------------------------------------------------------------------
# Public Views
# ---------------------------------------------------------------------------

class HomeView(TemplateView):
    template_name = 'network/home.html'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        stories = ImpactStory.objects.select_related('program')
        featured = list(stories.filter(is_featured=True)[:3])
        context['hero_slides'] = HeroSlide.objects.filter(is_active=True)
        context['metrics'] = ImpactMetric.objects.all()
        context['programs'] = Program.objects.filter(is_active=True)[:2]
        context['stories'] = featured or list(stories[:3])
        context['featured_media'] = SessionMedia.objects.filter(is_featured_on_home=True)[:6]
        if not context['featured_media']:
            context['featured_media'] = SessionMedia.objects.all()[:6]
        return context


class AboutView(TemplateView):
    template_name = 'network/about.html'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        members = TeamMember.objects.all()
        context['staff'] = members.filter(member_type=TeamMember.LEADERSHIP)
        context['board'] = members.filter(member_type=TeamMember.BOARD)
        context['community_leaders'] = members.filter(member_type=TeamMember.COMMUNITY)
        return context


class ProgramListView(ListView):
    model = Program
    template_name = 'network/program_list.html'
    context_object_name = 'programs'

    def get_queryset(self):
        return Program.objects.filter(is_active=True)


class ProgramDetailView(DetailView):
    model = Program
    template_name = 'network/program_detail.html'
    context_object_name = 'program'

    def get_queryset(self):
        return Program.objects.filter(is_active=True)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['form'] = TraineeApplicationForm(initial={'program': self.object})
        context['stories'] = self.object.stories.all()[:2]
        context['session_media'] = self.object.session_media.all()[:4]
        return context


class SessionMediaListView(ListView):
    model = SessionMedia
    template_name = 'network/session_media.html'
    context_object_name = 'media_items'
    paginate_by = 12

    def get_queryset(self):
        qs = SessionMedia.objects.select_related('program')
        prog = self.request.GET.get('program')
        mtype = self.request.GET.get('type')
        if prog:
            qs = qs.filter(program__slug=prog)
        if mtype in ('photo', 'video'):
            qs = qs.filter(media_type=mtype)
        return qs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['programs'] = Program.objects.filter(is_active=True)
        context['active_program'] = self.request.GET.get('program', '')
        context['active_type'] = self.request.GET.get('type', 'all')
        return context


class EnrolCreateView(CreateView):
    form_class = TraineeApplicationForm
    template_name = 'network/enrol.html'
    success_url = reverse_lazy('enrol')

    def get_initial(self):
        initial = super().get_initial()
        slug = self.request.GET.get('program')
        if slug:
            program = Program.objects.filter(slug=slug, is_active=True).first()
            if program:
                initial['program'] = program
        return initial

    def form_valid(self, form):
        response = super().form_valid(form)
        trainee = form.instance
        messages.success(
            self.request,
            f'Thank you, {trainee.full_name.split()[0]}! Your enrolment application has been received. '
            'Our Kisii team will contact you on WhatsApp or phone about the next steps.',
        )
        # Notify admins
        SystemNotification.objects.create(
            title=f"New Trainee Application: {trainee.full_name}",
            message=f"{trainee.full_name} applied for {trainee.program.title} ({trainee.sub_county_ward}).",
            notification_type=SystemNotification.TYPE_ACTION,
            link_url=reverse('admin_content_manager'),
        )
        return response

    def form_invalid(self, form):
        messages.error(self.request, FORM_ERROR_MESSAGE)
        return super().form_invalid(form)


class GetInvolvedView(TemplateView):
    template_name = 'network/get_involved.html'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.setdefault('volunteer_form', VolunteerApplicationForm())
        context.setdefault('partner_form', PartnershipInquiryForm())
        context.setdefault('active_tab', self.request.GET.get('tab', 'volunteer'))
        return context

    def post(self, request, *args, **kwargs):
        form_type = request.POST.get('form_type')
        if form_type == 'volunteer':
            form = VolunteerApplicationForm(request.POST, request.FILES)
            if form.is_valid():
                application = form.save()
                messages.success(
                    request,
                    f'Thank you, {application.full_name.split()[0]}! Your volunteer application has been received. '
                    'Our community coordinator will reach out to schedule an orientation.',
                )
                SystemNotification.objects.create(
                    title=f"New Volunteer Application: {application.full_name}",
                    message=f"{application.full_name} ({application.country_of_origin}) applied for {application.get_area_of_interest_display()}.",
                    notification_type=SystemNotification.TYPE_INFO,
                    link_url=reverse('admin_content_manager'),
                )
                return redirect(f"{reverse('get_involved')}?tab=volunteer")
            messages.error(request, FORM_ERROR_MESSAGE)
            context = self.get_context_data(volunteer_form=form, active_tab='volunteer')
            return self.render_to_response(context)

        if form_type == 'partner':
            form = PartnershipInquiryForm(request.POST)
            if form.is_valid():
                inquiry = form.save()
                messages.success(
                    request,
                    f'Thank you, {inquiry.contact_person.split()[0]}. We have received the inquiry from '
                    f'{inquiry.organization_name} and our leadership will review your proposal.',
                )
                SystemNotification.objects.create(
                    title=f"New Partnership Inquiry: {inquiry.organization_name}",
                    message=f"{inquiry.contact_person} submitted an inquiry for {inquiry.get_support_type_display()}.",
                    notification_type=SystemNotification.TYPE_INFO,
                    link_url=reverse('admin_content_manager'),
                )
                return redirect(f"{reverse('get_involved')}?tab=partner")
            messages.error(request, FORM_ERROR_MESSAGE)
            context = self.get_context_data(partner_form=form, active_tab='partner')
            return self.render_to_response(context)

        messages.error(request, 'Unrecognized submission form. Please try again.')
        return redirect('get_involved')


def _new_reference():
    while True:
        reference = f"BOHN-{timezone.localdate():%Y%m%d}-{secrets.token_hex(5).upper()}"
        if not Donation.objects.filter(transaction_reference=reference).exists():
            return reference


class DonationPortalView(FormView):
    form_class = DonationForm
    template_name = 'network/donate.html'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        form = context['form']
        data = form.data if form.is_bound else {}
        slug = self.request.GET.get('program')
        initial_program = ''
        if data.get('dedicated_project'):
            initial_program = data.get('dedicated_project')
        elif slug:
            program = Program.objects.filter(slug=slug, is_active=True).first()
            initial_program = str(program.pk) if program else ''
        context['donation_state'] = {
            'frequency': data.get('frequency', Donation.ONE_TIME),
            'currency': data.get('currency', Donation.USD),
            'method': data.get('payment_method', Donation.CARD),
            'amount': data.get('amount', ''),
            'program': initial_program,
        }
        context['donation_state_json'] = json.dumps(context['donation_state'])
        context['simulation'] = getattr(settings, 'BOHN_PAYMENT_SIMULATION', True)
        return context

    def form_valid(self, form):
        donation = form.save(commit=False)
        donation.transaction_reference = _new_reference()
        if donation.payment_method == Donation.BANK:
            donation.status = Donation.PENDING
        else:
            donation.status = Donation.COMPLETED
        donation.save()

        # Send official tax receipt email
        receipt_url = self.request.build_absolute_uri(donation.get_receipt_url())
        send_bohn_email(
            recipient_list=[donation.donor_email],
            subject=f"Official Donor Receipt & Gratitude: {donation.transaction_reference}",
            html_message=(
                f"<p>Dear <strong>{donation.donor_name}</strong>,</p>"
                f"<p>Thank you deeply for your generous gift of <strong>{donation.currency} {donation.amount:,.2f}</strong> "
                f"to Beacons of Hope Network in Kisii, Kenya.</p>"
                f"<p>Your support directly equips rural youth with web design & digital skills and provides "
                f"sustainable hydroponic farming kits to local families.</p>"
                f"<p>Transaction Reference: <code>{donation.transaction_reference}</code><br>"
                f"Status: <strong>{donation.get_status_display()}</strong></p>"
            ),
            cta_text="Download Official Receipt",
            cta_url=receipt_url,
        )

        messages.success(self.request, 'Thank you for your generosity! Your official donor receipt is ready below.')
        return redirect(donation.get_receipt_url())

    def form_invalid(self, form):
        messages.error(self.request, FORM_ERROR_MESSAGE)
        return super().form_invalid(form)


class DonationReceiptView(DetailView):
    model = Donation
    template_name = 'network/donation_receipt.html'
    context_object_name = 'donation'
    slug_field = 'transaction_reference'
    slug_url_kwarg = 'ref'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['simulation'] = getattr(settings, 'BOHN_PAYMENT_SIMULATION', True)
        return context

    def render_to_response(self, context, **response_kwargs):
        response = super().render_to_response(context, **response_kwargs)
        if self.request.GET.get('download'):
            ref = self.object.transaction_reference
            response['Content-Disposition'] = f'attachment; filename="BoHN-receipt-{ref}.html"'
        return response


class ImpactAndStoriesView(ListView):
    model = ImpactStory
    template_name = 'network/impact.html'
    context_object_name = 'stories'

    def get_queryset(self):
        queryset = ImpactStory.objects.select_related('program')
        slug = self.request.GET.get('program')
        if slug:
            queryset = queryset.filter(program__slug=slug)
        return queryset

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['programs'] = Program.objects.filter(is_active=True)
        context['active_program'] = self.request.GET.get('program', '')
        context['metrics'] = ImpactMetric.objects.all()
        return context


class TransparencyHubView(TemplateView):
    template_name = 'network/transparency.html'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        documents = list(TransparencyDocument.objects.all())
        context['sections'] = [
            {
                'key': key,
                'label': label,
                'documents': [d for d in documents if d.doc_type == key],
            }
            for key, label in TransparencyDocument.DOC_TYPES
        ]
        return context


class ContactView(CreateView):
    form_class = ContactForm
    template_name = 'network/contact.html'
    success_url = reverse_lazy('contact')

    def form_valid(self, form):
        response = super().form_valid(form)
        msg = form.instance
        SystemNotification.objects.create(
            title=f"New Message from {msg.name}",
            message=f"{msg.subject} ({msg.email})",
            notification_type=SystemNotification.TYPE_INFO,
            link_url=reverse('admin_content_manager'),
        )
        messages.success(self.request, 'Thank you for reaching out. A team member in Kisii will reply promptly.')
        return response

    def form_invalid(self, form):
        messages.error(self.request, FORM_ERROR_MESSAGE)
        return super().form_invalid(form)


@require_POST
def newsletter_subscribe(request):
    form = NewsletterForm(request.POST)
    if form.is_valid():
        email = form.cleaned_data['email'].strip().lower()
        subscriber, created = NewsletterSubscriber.objects.get_or_create(email=email)
        if created:
            messages.success(request, 'You are subscribed to our Kisii field updates. Thank you!')
        elif not subscriber.is_active:
            subscriber.is_active = True
            subscriber.save(update_fields=['is_active'])
            messages.success(request, 'Welcome back! Your subscription is active again.')
        else:
            messages.info(request, 'You are already subscribed to our newsletter.')
    else:
        messages.error(request, 'Please enter a valid email address.')

    next_url = request.META.get('HTTP_REFERER', '')
    if next_url and url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}):
        return redirect(next_url)
    return redirect('home')


# ---------------------------------------------------------------------------
# Authentication & User Portal Views
# ---------------------------------------------------------------------------

def user_register(request):
    if request.user.is_authenticated:
        return redirect('portal')

    if request.method == 'POST':
        form = UserRegisterForm(request.POST)
        if form.is_valid():
            username = form.cleaned_data['username']
            email = form.cleaned_data['email']
            password = form.cleaned_data['password']
            first_name = form.cleaned_data['first_name']
            last_name = form.cleaned_data['last_name']
            role = form.cleaned_data['role']
            phone = form.cleaned_data.get('phone_whatsapp', '')
            ward = form.cleaned_data.get('sub_county_ward', '')
            bio = form.cleaned_data.get('bio', '')

            user = User.objects.create_user(
                username=username,
                email=email,
                password=password,
                first_name=first_name,
                last_name=last_name,
            )

            # Profile is auto-created by signal, update its fields
            profile = user.profile
            profile.role = role
            profile.approval_status = UserProfile.STATUS_PENDING
            profile.phone_whatsapp = phone
            profile.sub_county_ward = ward
            profile.bio = bio
            profile.save()

            # Create notification for admins
            SystemNotification.objects.create(
                title=f"New User Registration: {user.get_full_name() or user.username}",
                message=f"{user.get_full_name()} registered as {profile.get_role_display()} ({ward}). Pending review.",
                notification_type=SystemNotification.TYPE_ACTION,
                link_url=reverse('admin_users_list'),
            )

            # Send acknowledgment email
            send_bohn_email(
                recipient_list=[email],
                subject="Account Registration Received - Beacons of Hope Network",
                html_message=(
                    f"<p>Hello <strong>{first_name}</strong>,</p>"
                    f"<p>Thank you for registering an account with Beacons of Hope Network.</p>"
                    f"<p>To protect our community, beneficiaries, and safeguarding standards in Kisii, "
                    f"all new accounts are reviewed by an administrator before activation.</p>"
                    f"<p>You will receive an email confirmation once your account has been approved.</p>"
                ),
            )

            messages.success(
                request,
                'Registration successful! Your account is currently pending administrator approval. '
                'Please see the review status below.'
            )
            return redirect('pending_approval')
        else:
            messages.error(request, FORM_ERROR_MESSAGE)
    else:
        form = UserRegisterForm()

    return render(request, 'network/auth/register.html', {'form': form})


def user_login(request):
    if request.user.is_authenticated:
        profile = getattr(request.user, 'profile', None)
        if profile and profile.role in (UserProfile.ROLE_ADMIN, UserProfile.ROLE_STAFF):
            return redirect('admin_dashboard')
        return redirect('portal')

    if request.method == 'POST':
        form = UserLoginForm(request.POST)
        if form.is_valid():
            ident = form.cleaned_data['username_or_email'].strip()
            password = form.cleaned_data['password']

            # Lookup by username or email
            user_obj = User.objects.filter(Q(username__iexact=ident) | Q(email__iexact=ident)).first()
            if user_obj:
                user = authenticate(request, username=user_obj.username, password=password)
                if user is not None:
                    profile = getattr(user, 'profile', None)
                    if profile and profile.approval_status == UserProfile.STATUS_PENDING:
                        return redirect('pending_approval')
                    if profile and profile.approval_status in (UserProfile.STATUS_SUSPENDED, UserProfile.STATUS_REJECTED):
                        messages.error(request, 'Your account is currently suspended or inactive. Please contact support.')
                        return render(request, 'network/auth/login.html', {'form': form})

                    login(request, user)
                    messages.success(request, f'Welcome back, {user.first_name or user.username}!')
                    next_url = request.GET.get('next')
                    if next_url and url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}):
                        return redirect(next_url)
                    if profile and profile.role in (UserProfile.ROLE_ADMIN, UserProfile.ROLE_STAFF) or user.is_staff:
                        return redirect('admin_dashboard')
                    return redirect('portal')

            messages.error(request, 'Invalid username/email or password. Please verify your credentials.')
    else:
        form = UserLoginForm()

    return render(request, 'network/auth/login.html', {'form': form})


def user_logout(request):
    logout(request)
    messages.success(request, 'You have been signed out safely.')
    return redirect('home')


def pending_approval_view(request):
    return render(request, 'network/auth/pending.html')


def portal_dashboard(request):
    if not request.user.is_authenticated:
        messages.info(request, 'Please sign in to access your user portal.')
        return redirect(f"{reverse('login')}?next={request.path}")

    profile = getattr(request.user, 'profile', None)
    if profile and profile.approval_status == UserProfile.STATUS_PENDING:
        return redirect('pending_approval')

    # Look up applications or gifts associated with this user
    user_email = request.user.email
    trainee_apps = TraineeApplication.objects.filter(Q(email__iexact=user_email) | Q(full_name__icontains=request.user.first_name))
    volunteer_apps = VolunteerApplication.objects.filter(email__iexact=user_email)
    user_donations = Donation.objects.filter(donor_email__iexact=user_email)

    if request.method == 'POST' and 'update_profile' in request.POST:
        profile_form = UserProfileForm(request.POST, request.FILES, instance=profile)
        if profile_form.is_valid():
            profile_form.save()
            messages.success(request, 'Your profile details have been updated successfully.')
            return redirect('portal')
        else:
            messages.error(request, FORM_ERROR_MESSAGE)
    else:
        profile_form = UserProfileForm(instance=profile)

    user_notifs = SystemNotification.objects.filter(
        Q(recipient=request.user) | Q(recipient__isnull=True)
    )[:10]

    context = {
        'profile': profile,
        'profile_form': profile_form,
        'trainee_apps': trainee_apps,
        'volunteer_apps': volunteer_apps,
        'user_donations': user_donations,
        'notifications': user_notifs,
    }
    return render(request, 'network/portal/dashboard.html', context)


@require_POST
def mark_notification_read(request, pk):
    if not request.user.is_authenticated:
        return JsonResponse({'error': 'Unauthorized'}, status=401)
    notif = get_object_or_404(SystemNotification, pk=pk)
    if notif.recipient in (request.user, None):
        notif.is_read = True
        notif.save(update_fields=['is_read'])
    next_url = request.META.get('HTTP_REFERER', reverse('portal'))
    return redirect(next_url)


@require_POST
def mark_all_notifications_read(request):
    if not request.user.is_authenticated:
        return JsonResponse({'error': 'Unauthorized'}, status=401)
    SystemNotification.objects.filter(
        Q(recipient=request.user) | Q(recipient__isnull=True),
        is_read=False
    ).update(is_read=True)
    messages.success(request, 'All notifications marked as read.')
    next_url = request.META.get('HTTP_REFERER', reverse('portal'))
    return redirect(next_url)


# ---------------------------------------------------------------------------
# Custom Frontend Admin Command Center (/dashboard/admin/...)
# ---------------------------------------------------------------------------

@admin_required
def admin_dashboard_overview(request):
    total_donations_count = Donation.objects.filter(status=Donation.COMPLETED).count()
    total_donations_kes = Donation.objects.filter(status=Donation.COMPLETED, currency=Donation.KES).aggregate(s=Sum('amount'))['s'] or 0
    total_donations_usd = Donation.objects.filter(status=Donation.COMPLETED).exclude(currency=Donation.KES).aggregate(s=Sum('amount'))['s'] or 0

    pending_users = UserProfile.objects.filter(approval_status=UserProfile.STATUS_PENDING).count()
    active_trainees = TraineeApplication.objects.filter(status=TraineeApplication.ACCEPTED).count()
    unread_messages = ContactMessage.objects.count()
    active_programs = Program.objects.filter(is_active=True).count()

    total_emails = EmailLog.objects.count()
    sent_emails = EmailLog.objects.filter(status=EmailLog.STATUS_SENT).count()
    delivery_rate = int((sent_emails / total_emails) * 100) if total_emails > 0 else 100

    recent_donations = Donation.objects.all()[:5]
    recent_users = UserProfile.objects.select_related('user').all()[:5]
    recent_applications = TraineeApplication.objects.select_related('program').all()[:5]

    context = {
        'total_donations_count': total_donations_count,
        'total_donations_kes': total_donations_kes,
        'total_donations_usd': total_donations_usd,
        'pending_users': pending_users,
        'active_trainees': active_trainees,
        'unread_messages': unread_messages,
        'active_programs': active_programs,
        'delivery_rate': delivery_rate,
        'recent_donations': recent_donations,
        'recent_users': recent_users,
        'recent_applications': recent_applications,
    }
    return render(request, 'dashboard/admin_overview.html', context)


@admin_required
def admin_users_list(request):
    role_filter = request.GET.get('role', '')
    status_filter = request.GET.get('status', '')
    search = request.GET.get('q', '').strip()

    qs = UserProfile.objects.select_related('user').all()
    if role_filter:
        qs = qs.filter(role=role_filter)
    if status_filter:
        qs = qs.filter(approval_status=status_filter)
    if search:
        qs = qs.filter(
            Q(user__first_name__icontains=search)
            | Q(user__last_name__icontains=search)
            | Q(user__email__icontains=search)
            | Q(user__username__icontains=search)
            | Q(phone_whatsapp__icontains=search)
        )

    paginator = Paginator(qs, 20)
    page_obj = paginator.get_page(request.GET.get('page'))

    context = {
        'page_obj': page_obj,
        'role_filter': role_filter,
        'status_filter': status_filter,
        'search': search,
        'roles': UserProfile.ROLE_CHOICES,
        'statuses': UserProfile.STATUS_CHOICES,
        'pending_count': UserProfile.objects.filter(approval_status=UserProfile.STATUS_PENDING).count(),
    }
    return render(request, 'dashboard/admin_users.html', context)


@admin_required
@require_POST
def admin_user_approve(request, user_id):
    target_user = get_object_or_404(User, pk=user_id)
    profile = target_user.profile
    profile.approval_status = UserProfile.STATUS_APPROVED
    profile.save()

    target_user.is_active = True
    target_user.save()

    # In-app notification
    SystemNotification.objects.create(
        recipient=target_user,
        title="Account Approved! Welcome to BoHN",
        message="Your account has been reviewed and approved by an administrator. You can now access your full portal.",
        notification_type=SystemNotification.TYPE_SUCCESS,
        link_url=reverse('portal'),
    )

    # Official welcome email
    login_url = request.build_absolute_uri(reverse('login'))
    send_bohn_email(
        recipient_list=[target_user.email],
        subject="Welcome! Your Beacons of Hope Network Account is Approved",
        html_message=(
            f"<p>Hello <strong>{target_user.first_name or target_user.username}</strong>,</p>"
            f"<p>We are delighted to inform you that your account has been reviewed and <strong>Approved</strong> "
            f"by our administrative team in Kisii.</p>"
            f"<p>You now have full access to our learning pathways, session updates, and community resources.</p>"
        ),
        triggered_by=request.user,
        cta_text="Access Your Portal Now",
        cta_url=login_url,
    )

    messages.success(request, f"User {target_user.get_full_name() or target_user.username} has been approved and notified by email.")
    return redirect('admin_users_list')


@admin_required
@require_POST
def admin_user_reset_password(request, user_id):
    target_user = get_object_or_404(User, pk=user_id)
    token = default_token_generator.make_token(target_user)
    uidb64 = urlsafe_base64_encode(force_bytes(target_user.pk))
    reset_path = reverse('login')  # In this simplified flow we can provide direct reset or login link
    reset_link = request.build_absolute_uri(f"{reset_path}?uid={uidb64}&token={token}")

    send_bohn_email(
        recipient_list=[target_user.email],
        subject="Password Reset Instructions - Beacons of Hope Network",
        html_message=(
            f"<p>Hello <strong>{target_user.first_name or target_user.username}</strong>,</p>"
            f"<p>An administrator has generated a secure password reset link for your account.</p>"
            f"<p>Please click the button below or copy the following link to sign in or reset your password:</p>"
            f"<p><code>{reset_link}</code></p>"
        ),
        triggered_by=request.user,
        cta_text="Sign In / Reset Password",
        cta_url=reset_link,
    )

    messages.success(
        request,
        f"Password reset link generated and emailed to {target_user.email}. (Link: {reset_link})"
    )
    return redirect('admin_users_list')


@admin_required
@require_POST
def admin_user_update_status(request, user_id):
    target_user = get_object_or_404(User, pk=user_id)
    profile = target_user.profile
    new_role = request.POST.get('role')
    new_status = request.POST.get('approval_status')

    if new_role in dict(UserProfile.ROLE_CHOICES):
        profile.role = new_role
        if new_role in (UserProfile.ROLE_ADMIN, UserProfile.ROLE_STAFF):
            target_user.is_staff = True
        else:
            target_user.is_staff = False
        target_user.save()

    if new_status in dict(UserProfile.STATUS_CHOICES):
        profile.approval_status = new_status
        target_user.is_active = (new_status == UserProfile.STATUS_APPROVED)
        target_user.save()

    profile.save()
    messages.success(request, f"Updated role/status for {target_user.username}.")
    return redirect('admin_users_list')


@admin_required
def admin_homepage_manager(request):
    site_settings_obj = SiteSettings.get_solo()

    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'save_slide':
            slide_form = HeroSlideForm(request.POST, request.FILES)
            if slide_form.is_valid():
                slide_form.save()
                messages.success(request, 'New hero slide added to homepage slider!')
                return redirect('admin_homepage_manager')
            else:
                messages.error(request, FORM_ERROR_MESSAGE)
        elif action == 'save_settings':
            settings_form = SiteSettingsForm(request.POST, instance=site_settings_obj)
            if settings_form.is_valid():
                settings_form.save()
                messages.success(request, 'Site settings, urgent appeal banner, and branding updated!')
                return redirect('admin_homepage_manager')
            else:
                messages.error(request, FORM_ERROR_MESSAGE)

    slides = HeroSlide.objects.all()
    slide_form = HeroSlideForm()
    settings_form = SiteSettingsForm(instance=site_settings_obj)

    context = {
        'slides': slides,
        'slide_form': slide_form,
        'settings_form': settings_form,
        'site_settings_obj': site_settings_obj,
    }
    return render(request, 'dashboard/admin_homepage.html', context)


@admin_required
@require_POST
def admin_hero_slide_delete(request, pk):
    slide = get_object_or_404(HeroSlide, pk=pk)
    slide.delete()
    messages.success(request, 'Hero slide deleted successfully.')
    return redirect('admin_homepage_manager')


@admin_required
@require_POST
def admin_hero_slide_toggle(request, pk):
    slide = get_object_or_404(HeroSlide, pk=pk)
    slide.is_active = not slide.is_active
    slide.save(update_fields=['is_active'])
    status_str = "activated" if slide.is_active else "deactivated"
    messages.success(request, f"Hero slide '{slide.title}' {status_str}.")
    return redirect('admin_homepage_manager')


@admin_required
def admin_media_manager(request):
    if request.method == 'POST':
        form = SessionMediaForm(request.POST, request.FILES)
        if form.is_valid():
            media = form.save(commit=False)
            media.uploaded_by = request.user
            media.save()
            messages.success(request, f"Session media '{media.title}' uploaded successfully!")
            return redirect('admin_media_manager')
        else:
            messages.error(request, FORM_ERROR_MESSAGE)
    else:
        form = SessionMediaForm()

    media_items = SessionMedia.objects.select_related('program').all()
    return render(request, 'dashboard/admin_media.html', {'form': form, 'media_items': media_items})


@admin_required
@require_POST
def admin_media_delete(request, pk):
    item = get_object_or_404(SessionMedia, pk=pk)
    item.delete()
    messages.success(request, 'Session media item deleted.')
    return redirect('admin_media_manager')


@admin_required
def admin_communications_manager(request):
    site_settings_obj = SiteSettings.get_solo()
    active_tab = request.GET.get('tab', 'broadcast')

    if request.method == 'POST':
        action = request.POST.get('action')

        if action == 'send_broadcast':
            form = BroadcastEmailForm(request.POST)
            if form.is_valid():
                audience = form.cleaned_data['audience']
                single_email = form.cleaned_data.get('single_email')
                subject = form.cleaned_data['subject']
                body = form.cleaned_data['message']
                cta_text = form.cleaned_data.get('cta_text')
                cta_url = form.cleaned_data.get('cta_url')
                push_notification = form.cleaned_data.get('push_system_notification')

                recipient_list = []
                target_users = []

                if audience == 'single' and single_email:
                    recipient_list = [single_email]
                    matched_user = User.objects.filter(email__iexact=single_email).first()
                    if matched_user:
                        target_users = [matched_user]
                elif audience == 'trainees':
                    users = User.objects.filter(profile__role=UserProfile.ROLE_TRAINEE, profile__approval_status=UserProfile.STATUS_APPROVED)
                    recipient_list = [u.email for u in users if u.email]
                    target_users = list(users)
                elif audience == 'volunteers':
                    users = User.objects.filter(profile__role=UserProfile.ROLE_VOLUNTEER, profile__approval_status=UserProfile.STATUS_APPROVED)
                    recipient_list = [u.email for u in users if u.email]
                    target_users = list(users)
                elif audience == 'donors':
                    users = User.objects.filter(profile__role=UserProfile.ROLE_DONOR)
                    recipient_list = list(set([u.email for u in users if u.email] + list(Donation.objects.values_list('donor_email', flat=True))))
                    target_users = list(users)
                elif audience == 'subscribers':
                    recipient_list = list(NewsletterSubscriber.objects.filter(is_active=True).values_list('email', flat=True))
                elif audience == 'all_users':
                    users = User.objects.filter(is_active=True)
                    recipient_list = [u.email for u in users if u.email]
                    target_users = list(users)

                if not recipient_list:
                    messages.warning(request, 'No active recipients found for the selected audience.')
                    return redirect(f"{reverse('admin_communications_manager')}?tab=broadcast")

                success, failed = send_bohn_email(
                    recipient_list=recipient_list,
                    subject=subject,
                    html_message=f"<div style='white-space: pre-wrap;'>{body}</div>",
                    triggered_by=request.user,
                    cta_text=cta_text,
                    cta_url=cta_url,
                )

                if push_notification:
                    if target_users:
                        for u in target_users:
                            SystemNotification.objects.create(
                                recipient=u,
                                title=subject,
                                message=body[:300],
                                notification_type=SystemNotification.TYPE_INFO,
                                link_url=cta_url or reverse('portal'),
                            )
                    else:
                        SystemNotification.objects.create(
                            recipient=None,
                            title=subject,
                            message=body[:300],
                            notification_type=SystemNotification.TYPE_INFO,
                            link_url=cta_url or reverse('portal'),
                        )

                messages.success(request, f"Broadcast dispatched! {success} emails sent successfully, {failed} failed.")
                return redirect(f"{reverse('admin_communications_manager')}?tab=logs")
            else:
                messages.error(request, FORM_ERROR_MESSAGE)

        elif action == 'save_smtp':
            smtp_form = SmtpSettingsForm(request.POST, instance=site_settings_obj)
            if smtp_form.is_valid():
                smtp_form.save()
                messages.success(request, 'Live SMTP configuration saved successfully.')
                return redirect(f"{reverse('admin_communications_manager')}?tab=smtp")
            else:
                messages.error(request, FORM_ERROR_MESSAGE)

    broadcast_form = BroadcastEmailForm()
    smtp_form = SmtpSettingsForm(instance=site_settings_obj)
    logs = EmailLog.objects.select_related('sent_by').all()[:50]

    context = {
        'active_tab': active_tab,
        'broadcast_form': broadcast_form,
        'smtp_form': smtp_form,
        'logs': logs,
        'site_settings_obj': site_settings_obj,
    }
    return render(request, 'dashboard/admin_communications.html', context)


@admin_required
@require_POST
def admin_resend_email(request, log_id):
    log = get_object_or_404(EmailLog, pk=log_id)
    success, failed = send_bohn_email(
        recipient_list=[log.recipient_email],
        subject=log.subject,
        html_message=log.body_html,
        triggered_by=request.user,
    )
    if success:
        messages.success(request, f"Email to {log.recipient_email} re-sent successfully.")
    else:
        messages.error(request, f"Failed to re-send email to {log.recipient_email}. Check SMTP configuration.")
    return redirect(f"{reverse('admin_communications_manager')}?tab=logs")


@admin_required
@require_POST
def admin_test_smtp(request):
    test_email = request.POST.get('test_email', '').strip() or request.user.email
    success, failed = send_bohn_email(
        recipient_list=[test_email],
        subject="Test Connection: BoHN Dynamic SMTP Engine",
        html_message="<p>This is a live test message confirming your SMTP server settings are correctly configured!</p>",
        triggered_by=request.user,
    )
    if success:
        messages.success(request, f"SMTP Test successful! Check inbox for {test_email}.")
    else:
        messages.error(request, f"SMTP Connection failed. Verify host, port, credentials, and TLS options.")
    return redirect(f"{reverse('admin_communications_manager')}?tab=smtp")


@admin_required
def admin_content_manager(request):
    tab = request.GET.get('tab', 'trainees')
    trainee_apps = TraineeApplication.objects.select_related('program').all()
    volunteer_apps = VolunteerApplication.objects.all()
    donations = Donation.objects.select_related('dedicated_project').all()
    programs = Program.objects.all()
    stories = ImpactStory.objects.all()
    metrics = ImpactMetric.objects.all()
    documents = TransparencyDocument.objects.all()
    messages_list = ContactMessage.objects.all()

    context = {
        'tab': tab,
        'trainee_apps': trainee_apps,
        'volunteer_apps': volunteer_apps,
        'donations': donations,
        'programs': programs,
        'stories': stories,
        'metrics': metrics,
        'documents': documents,
        'messages_list': messages_list,
    }
    return render(request, 'dashboard/admin_content.html', context)


@admin_required
@require_POST
def admin_update_application_status(request, pk):
    app = get_object_or_404(TraineeApplication, pk=pk)
    new_status = request.POST.get('status')
    if new_status in dict(TraineeApplication.STATUSES):
        app.status = new_status
        app.save(update_fields=['status'])

        # Notify trainee if email exists
        if app.email and new_status == TraineeApplication.ACCEPTED:
            send_bohn_email(
                recipient_list=[app.email],
                subject=f"Congratulations! Enrolment Accepted for {app.program.title}",
                html_message=(
                    f"<p>Dear <strong>{app.full_name}</strong>,</p>"
                    f"<p>We are delighted to inform you that your application for the "
                    f"<strong>{app.program.title}</strong> cohort in Kisii County has been <strong>Accepted</strong>!</p>"
                    f"<p>Our instructors will contact you via WhatsApp ({app.phone_whatsapp}) with schedule details.</p>"
                ),
                triggered_by=request.user,
                cta_text="Visit Student Portal",
                cta_url=request.build_absolute_uri(reverse('portal')),
            )
        messages.success(request, f"Trainee application for {app.full_name} marked as {app.get_status_display()}.")

    return redirect(f"{reverse('admin_content_manager')}?tab=trainees")
