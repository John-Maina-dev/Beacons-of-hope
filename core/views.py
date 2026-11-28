from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth.models import User
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse_lazy
from django.views import View
from django.views.generic import CreateView, DetailView, ListView, TemplateView

from core.models import (
    AuditLog,
    Category,
    ContentPage,
    FAQ,
    HeroSlide,
    HomeSection,
    ImpactStat,
    NewsEvent,
    PartnerLogo,
    SiteSetting,
    Story,
    StorySubmission,
    TeamMember,
    Testimonial,
)
from gallery.models import Album
from notifications.models import AdminNotification, ContactMessage
from .forms import StorySubmissionForm


class HomeView(TemplateView):
    """Modern homepage integrating admin-controlled slides, sections, and counters."""

    template_name = 'pages/home.html'

    def get_context_data(self, **kwargs):
        from django.db.models import Count, Prefetch, Q
        from django.utils import timezone
        from gallery.models import MediaItem
        from programs.models import Program

        context = super().get_context_data(**kwargs)
        # Hero Slides
        context['hero_slides'] = list(HeroSlide.objects.filter(is_active=True).order_by('order', '-created_at'))

        # Home Sections Configuration (cached outside atomic blocks)
        sections_dict = {k: True for k, _ in HomeSection.SECTION_CHOICES}
        sections_dict.update(HomeSection.get_visibility_map())
        context['sections'] = sections_dict

        # Active & Published Programs for the Home Page (only when enabled)
        context['home_programs'] = (
            list(Program.objects.filter(is_active=True, show_on_home=True).order_by('order', 'title')[:6])
            if sections_dict.get('programs')
            else []
        )

        # Dynamic Modules (evaluated only when visible)
        context['impact_stats'] = (
            list(ImpactStat.objects.filter(is_active=True).order_by('order'))
            if sections_dict.get('stats')
            else []
        )
        context['testimonials'] = (
            list(Testimonial.objects.filter(is_active=True).order_by('order'))
            if sections_dict.get('testimonials')
            else []
        )
        context['team_members'] = (
            list(TeamMember.objects.filter(is_active=True).order_by('order'))
            if sections_dict.get('team')
            else []
        )
        context['partner_logos'] = (
            list(PartnerLogo.objects.filter(is_active=True).order_by('order'))
            if sections_dict.get('partners')
            else []
        )
        context['faqs'] = []

        # Gallery highlights (zero N+1 via annotation + filtered Prefetch)
        if sections_dict.get('gallery'):
            visible_photos = MediaItem.objects.filter(
                is_hidden=False, media_type=MediaItem.TYPE_PHOTO
            ).order_by('order', 'id')
            context['gallery_albums'] = list(
                Album.objects.annotate(visible_media_count=Count('items', filter=Q(items__is_hidden=False)))
                .prefetch_related(Prefetch('items', queryset=visible_photos))
                .order_by('order', '-date')[:4]
            )
        else:
            context['gallery_albums'] = []

        # Stories (only published or scheduled stories whose time has arrived)
        if sections_dict.get('news'):
            now = timezone.now()
            stories = Story.objects.select_related('category', 'program').filter(
                Q(status=Story.STATUS_PUBLISHED) | Q(status=Story.STATUS_SCHEDULED, scheduled_at__lte=now)
            )
            featured = list(stories.filter(is_featured=True)[:3])
            if not featured:
                featured = list(stories[:3])
            context['featured_stories'] = featured
            context['latest_stories'] = featured
        else:
            context['featured_stories'] = []
            context['latest_stories'] = []
        return context


class AboutView(TemplateView):
    template_name = 'pages/about.html'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        page = ContentPage.objects.filter(slug='about').first()
        context['content_page'] = page
        context['team_members'] = TeamMember.objects.filter(is_active=True).order_by('order')
        context['impact_stats'] = ImpactStat.objects.filter(is_active=True).order_by('order')
        return context


class ProgramsView(TemplateView):
    template_name = 'pages/programs.html'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        page = ContentPage.objects.filter(slug='programs').first()
        context['content_page'] = page
        return context


class GalleryView(View):
    """Redirect to official modular gallery app."""

    def get(self, request):
        return redirect('gallery:index')


class NewsView(ListView):
    model = Story
    template_name = 'pages/news.html'
    context_object_name = 'stories'
    paginate_by = 9

    def get(self, request, *args, **kwargs):
        from core.models import TypedOption
        from core.taxonomy import resolve_redirect_slug_for_scope
        raw_cat = (request.GET.get('category') or '').strip()
        if raw_cat and raw_cat.lower() != 'all':
            new_slug = resolve_redirect_slug_for_scope(TypedOption.SCOPE_STORY_CATEGORY, raw_cat)
            if new_slug and new_slug != raw_cat:
                params = request.GET.copy()
                params['category'] = new_slug
                return redirect(f'{request.path}?{params.urlencode()}')
        return super().get(request, *args, **kwargs)

    def get_queryset(self):
        from django.db.models import Q
        from django.utils import timezone
        from core.models import TypedOption
        from core.taxonomy import resolve_filter_values
        now = timezone.now()
        queryset = Story.objects.select_related('category', 'program').filter(
            Q(status=Story.STATUS_PUBLISHED) | Q(status=Story.STATUS_SCHEDULED, scheduled_at__lte=now)
        )
        category_slug = (self.request.GET.get('category') or '').strip()
        if category_slug and category_slug.lower() != 'all':
            candidates = resolve_filter_values(TypedOption.SCOPE_STORY_CATEGORY, category_slug)
            q_cat = Q(category__slug__iexact=category_slug)
            for cand in candidates:
                q_cat |= Q(category__name__iexact=cand)
            queryset = queryset.filter(q_cat)
        query = self.request.GET.get('q')
        if query:
            queryset = queryset.filter(title__icontains=query)
        return queryset

    def get_context_data(self, **kwargs):
        from core.taxonomy import get_active_story_categories_ordered
        context = super().get_context_data(**kwargs)
        context['categories'] = get_active_story_categories_ordered(only_with_published_stories=True)
        context['active_category'] = self.request.GET.get('category', '')
        context['news_events'] = NewsEvent.objects.filter(status='published').order_by('-published_at')[:5]
        return context


class ContactView(View):
    template_name = 'pages/contact.html'

    def get(self, request):
        return render(request, self.template_name)

    def post(self, request):
        # Honeypot spam trap: bots autofill hidden fields
        if request.POST.get('website_url_hp'):
            messages.success(request, "Thank you! Your message has been received. Our team will get back to you shortly.")
            return redirect('contact')

        name = request.POST.get('name', '').strip()
        email = request.POST.get('email', '').strip()
        phone = request.POST.get('phone', '').strip()
        subject = request.POST.get('subject', '').strip() or 'General Community Inquiry'
        message_text = request.POST.get('message', '').strip()

        if name and email and message_text:
            from accounts.services import route_submission
            result = route_submission(
                {
                    'name': name,
                    'email': email,
                    'phone': phone,
                    'subject': subject,
                    'message': message_text,
                    'ip_address': request.META.get('REMOTE_ADDR'),
                },
                'enquiry',
                request=request,
                async_email=True,
            )
            msg = result['record']
            if result.get('duplicate'):
                messages.info(request, result['message'])
            else:
                messages.success(
                    request,
                    f"Thank you, {name}! Your message regarding '{subject}' has been received (Reference: {msg.reference_no}). Our team will get back to you shortly.",
                )
        else:
            messages.error(request, "Please fill out all required fields before sending.")

        return redirect('contact')


class NewsletterSubscribeView(View):
    """Public newsletter subscription endpoint supporting standard form posts and AJAX."""

    def post(self, request):
        from mailer.models import NewsletterSubscriber

        # Honeypot spam trap
        if request.POST.get('company_hp'):
            if request.headers.get('x-requested-with') == 'XMLHttpRequest':
                return JsonResponse({'status': 'success', 'message': 'Subscribed successfully!'})
            messages.success(request, "Thank you for subscribing to our community newsletter!")
            return redirect(request.META.get('HTTP_REFERER', 'home'))

        email = request.POST.get('email', '').strip().lower()
        name = request.POST.get('name', '').strip()

        if email and '@' in email and '.' in email:
            sub, created = NewsletterSubscriber.objects.get_or_create(
                email=email,
                defaults={'name': name, 'ip_address': request.META.get('REMOTE_ADDR')},
            )
            if not created and not sub.is_active:
                sub.is_active = True
                sub.save(update_fields=['is_active'])

            if request.headers.get('x-requested-with') == 'XMLHttpRequest':
                return JsonResponse({'status': 'success', 'message': 'Welcome to the Beacons of Hope newsletter!'})
            messages.success(request, "Welcome to the Beacons of Hope newsletter! You will receive our monthly community updates.")
        else:
            if request.headers.get('x-requested-with') == 'XMLHttpRequest':
                return JsonResponse({'status': 'error', 'message': 'Please provide a valid email address.'}, status=400)
            messages.error(request, "Please enter a valid email address.")

        return redirect(request.META.get('HTTP_REFERER', 'home'))


class StoryListView(NewsView):
    """Alias for backwards-compatibility."""
    pass


class StoryDetailView(DetailView):
    model = Story
    template_name = 'core/story_detail.html'
    context_object_name = 'story'

    def get_queryset(self):
        qs = Story.objects.select_related('category', 'program')
        user = getattr(self.request, 'user', None)
        if user and user.is_authenticated and (user.is_staff or user.is_superuser):
            return qs
        from django.db.models import Q
        from django.utils import timezone
        now = timezone.now()
        return qs.filter(
            Q(status=Story.STATUS_PUBLISHED) | Q(status=Story.STATUS_SCHEDULED, scheduled_at__lte=now)
        )


class StorySubmitView(CreateView):
    model = StorySubmission
    form_class = StorySubmissionForm
    template_name = 'core/story_submit.html'
    success_url = reverse_lazy('story_submit')

    def form_valid(self, form):
        response = super().form_valid(form)
        messages.success(
            self.request,
            'Thank you for sharing your story! Our team will review it and, once approved, '
            'it will appear on the site.',
        )
        return response


def stop_impersonating_view(request):
    """Restore the original superuser session from an active impersonation."""
    impersonator_id = request.session.pop('impersonator_id', None)
    if impersonator_id:
        try:
            admin_user = User.objects.get(pk=impersonator_id, is_superuser=True)
            login(request, admin_user)
            messages.info(request, "You have exited user impersonation and returned to your Super Admin account.")
        except User.DoesNotExist:
            pass
    return redirect('dashboard:users')
