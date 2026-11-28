from django.conf import settings
from django.contrib.auth.models import User
from django.db import models
from django.urls import reverse
from django.utils import timezone


class Category(models.Model):
    name = models.CharField(max_length=100)
    slug = models.SlugField(unique=True)
    description = models.TextField(blank=True)

    class Meta:
        verbose_name_plural = 'Categories'
        ordering = ['name']

    def __str__(self):
        return self.name


class Story(models.Model):
    STATUS_DRAFT = 'draft'
    STATUS_SCHEDULED = 'scheduled'
    STATUS_PUBLISHED = 'published'
    STATUS_CHOICES = [
        (STATUS_DRAFT, 'Draft (Private)'),
        (STATUS_SCHEDULED, 'Scheduled'),
        (STATUS_PUBLISHED, 'Published (Live)'),
    ]

    title = models.CharField(max_length=200)
    slug = models.SlugField(unique=True)
    author = models.CharField(max_length=100)
    category = models.ForeignKey(
        Category,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='stories',
    )
    program = models.ForeignKey(
        'programs.Program',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='impact_stories',
    )
    location = models.CharField(max_length=150, blank=True, default='Kisii County, Kenya')
    summary = models.TextField(max_length=300)
    before_situation = models.TextField('Before (what life was like before)', blank=True)
    after_outcome = models.TextField('After (what changed)', blank=True)
    content = models.TextField()
    cover_image = models.ImageField(upload_to='stories/', blank=True, null=True)
    consent_given = models.BooleanField(
        'Permission to share granted',
        default=True,
        help_text='Confirm the person or guardian gave permission to share their story and photo.',
    )
    consent_name = models.CharField(
        'Consent given by (name/guardian)',
        max_length=150,
        blank=True,
    )
    status = models.CharField(max_length=15, choices=STATUS_CHOICES, default=STATUS_PUBLISHED)
    scheduled_at = models.DateTimeField(null=True, blank=True)
    is_featured = models.BooleanField(default=False)
    published_date = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-published_date']
        verbose_name_plural = 'Stories'

    def __str__(self):
        return self.title

    def get_absolute_url(self):
        return reverse('story_detail', kwargs={'slug': self.slug})

    @property
    def is_publicly_visible(self):
        if self.status == self.STATUS_PUBLISHED:
            return True
        if self.status == self.STATUS_SCHEDULED and self.scheduled_at and self.scheduled_at <= timezone.now():
            return True
        return False


class StorySubmission(models.Model):
    """A story sent in by a visitor, held for review until an admin approves it."""

    STATUS_PENDING = 'pending'
    STATUS_APPROVED = 'approved'
    STATUS_REJECTED = 'rejected'
    STATUS_CHOICES = [
        (STATUS_PENDING, 'Pending review'),
        (STATUS_APPROVED, 'Approved'),
        (STATUS_REJECTED, 'Rejected'),
    ]

    name = models.CharField('Your name', max_length=100)
    email = models.EmailField('Your email (kept private)')
    title = models.CharField('Story title', max_length=200)
    category = models.ForeignKey(
        Category,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='submissions',
    )
    summary = models.TextField('Short summary', max_length=300)
    content = models.TextField('Your story')
    cover_image = models.ImageField(upload_to='submissions/', blank=True, null=True)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=STATUS_PENDING)
    submitted_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-submitted_at']

    def __str__(self):
        return f'{self.title} by {self.name} ({self.get_status_display()})'


class SiteSetting(models.Model):
    """Singleton configuration for branding, global controls, contact details, and limits."""

    site_name = models.CharField(max_length=150, default='Beacons of Hope')
    tagline = models.CharField(max_length=255, default='Illuminating Futures & Empowering Communities')
    logo_light = models.ImageField(upload_to='site/', blank=True, null=True, help_text='Logo for light backgrounds')
    logo_dark = models.ImageField(upload_to='site/', blank=True, null=True, help_text='Logo for dark backgrounds')
    favicon = models.ImageField(upload_to='site/', blank=True, null=True)

    primary_color = models.CharField(max_length=20, default='#d97706')
    secondary_color = models.CharField(max_length=20, default='#059669')
    heading_font = models.CharField(max_length=60, default='Poppins')
    body_font = models.CharField(max_length=60, default='Inter')
    allow_html_source_for_superadmin = models.BooleanField(
        default=True,
        help_text='Allow Super Admins to toggle raw HTML source view in the rich-text editor.',
    )

    contact_email = models.EmailField(default='contact@beaconsofhope.org', blank=True)
    contact_phone = models.CharField(max_length=50, default='', blank=True)
    contact_address = models.TextField(default='Kisii County, Kenya', blank=True)
    map_embed_url = models.TextField(blank=True, help_text='Google Maps embed iframe or URL')

    facebook_url = models.URLField(blank=True)
    twitter_url = models.URLField(blank=True)
    instagram_url = models.URLField(blank=True)
    linkedin_url = models.URLField(blank=True)
    youtube_url = models.URLField(blank=True)

    footer_text = models.TextField(
        default='Empowering vulnerable youth, women, and marginalized groups in Kisii County through vocational training, mentorship, and sustainable community development.'
    )
    seo_meta_title = models.CharField(
        max_length=200,
        default='Beacons of Hope — Empowering Youth & Families in Kisii',
    )
    seo_meta_description = models.TextField(
        default='Non-profit community organization dedicated to vocational training, education, and social empowerment in Kisii, Kenya.'
    )
    google_analytics_id = models.CharField(max_length=50, blank=True)
    donation_link = models.URLField(blank=True, default='')

    language = models.CharField(max_length=10, default='en')
    timezone = models.CharField(max_length=50, default='Africa/Nairobi')

    maintenance_mode = models.BooleanField(default=False)
    registration_enabled = models.BooleanField(default=True)

    max_image_upload_mb = models.PositiveIntegerField(default=25, help_text='Max size cap per image in MB')
    max_video_upload_mb = models.PositiveIntegerField(default=500, help_text='Max size cap per video in MB')
    allow_public_gallery_download = models.BooleanField(default=True)
    keep_original_gallery_photos = models.BooleanField(
        default=True,
        help_text='Keep full-resolution untouched originals for gallery albums. When disabled, photos are resized/compressed in the browser (~2400px Q88 WebP/JPEG) before upload.',
    )
    session_idle_timeout_minutes = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        help_text='Optional inactivity auto-logout override in minutes (5–120). Leave blank to use SESSION_IDLE_TIMEOUT_MINUTES from .env (default 15).',
    )

    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Site Settings'
        verbose_name_plural = 'Site Settings'

    def __str__(self):
        return f'{self.site_name} Settings'

    SOLO_CACHE_KEY = 'bohn:site_setting_solo'

    @classmethod
    def invalidate_solo_cache(cls):
        try:
            from django.core.cache import cache
            cache.delete(cls.SOLO_CACHE_KEY)
        except Exception:
            pass

    def save(self, *args, **kwargs):
        from django.db import transaction

        super().save(*args, **kwargs)
        self.invalidate_solo_cache()
        transaction.on_commit(self.invalidate_solo_cache)

    def delete(self, *args, **kwargs):
        from django.db import transaction

        res = super().delete(*args, **kwargs)
        self.invalidate_solo_cache()
        transaction.on_commit(self.invalidate_solo_cache)
        return res

    @classmethod
    def get_solo(cls, use_cache=None):
        """
        Retrieve the singleton instance (cached for 5 minutes outside atomic blocks)
        or create with defaults. Skipping shared cache inside active atomic blocks
        prevents rolled-back transactions from poisoning cached settings.
        """
        from django.db import connection

        if use_cache is None:
            use_cache = not connection.in_atomic_block

        if use_cache:
            try:
                from django.core.cache import cache
                cached = cache.get(cls.SOLO_CACHE_KEY)
                if cached is not None and isinstance(cached, cls):
                    return cached
            except Exception:
                pass

        obj = cls.objects.first()
        if not obj:
            obj = cls.objects.create()

        if use_cache:
            try:
                from django.core.cache import cache
                cache.set(cls.SOLO_CACHE_KEY, obj, 300)
            except Exception:
                pass
        return obj

    @property
    def logo_version(self) -> int:
        if self.updated_at:
            return int(self.updated_at.timestamp() * 1000000)
        return 1

    def get_light_logo_url(self) -> str:
        """Logo for light backgrounds (falls back to dark logo if only one is uploaded)."""
        try:
            if self.logo_light and self.logo_light.name:
                return f'{self.logo_light.url}?v={self.logo_version}'
            if self.logo_dark and self.logo_dark.name:
                return f'{self.logo_dark.url}?v={self.logo_version}'
        except Exception:
            pass
        return ''

    def get_dark_logo_url(self) -> str:
        """Logo for dark backgrounds (falls back to light logo if only one is uploaded)."""
        try:
            if self.logo_dark and self.logo_dark.name:
                return f'{self.logo_dark.url}?v={self.logo_version}'
            if self.logo_light and self.logo_light.name:
                return f'{self.logo_light.url}?v={self.logo_version}'
        except Exception:
            pass
        return ''

    def get_favicon_url(self) -> str:
        """Favicon or compact square mark URL (falls back to uploaded logo if favicon not set)."""
        try:
            if self.favicon and self.favicon.name:
                return f'{self.favicon.url}?v={self.logo_version}'
        except Exception:
            pass
        return self.get_dark_logo_url() or self.get_light_logo_url()

    def get_idle_timeout_minutes(self) -> int:
        """Return effective inactivity timeout in minutes (clamped 5..120 when overridden in DB)."""
        if self.session_idle_timeout_minutes is not None:
            try:
                return max(5, min(120, int(self.session_idle_timeout_minutes)))
            except (TypeError, ValueError):
                pass
        default_min = getattr(settings, 'SESSION_IDLE_TIMEOUT_MINUTES', 15)
        try:
            return max(1, int(default_min))
        except (TypeError, ValueError):
            return 15


class HeroSlide(models.Model):
    """Dynamic hero banner slide for the homepage carousel."""

    TEXT_POSITION_CHOICES = [
        ('left', 'Left aligned'),
        ('center', 'Centered'),
        ('right', 'Right aligned'),
    ]

    title = models.CharField(max_length=200)
    subtitle = models.TextField(max_length=500)
    badge = models.CharField(max_length=100, blank=True, default='Empowering Tomorrow')
    image = models.ImageField(upload_to='hero_slides/', blank=True, null=True)
    image_web = models.ImageField(upload_to='hero_slides/web/', blank=True, null=True, help_text='Sharp web-optimized hero banner (up to 2000px)')
    image_thumb = models.ImageField(upload_to='hero_slides/thumbs/', blank=True, null=True, help_text='Fast admin preview thumbnail (400px)')
    image_width = models.PositiveIntegerField(null=True, blank=True)
    image_height = models.PositiveIntegerField(null=True, blank=True)
    source_sha256 = models.CharField(max_length=64, blank=True, default='')

    primary_button_text = models.CharField(max_length=60, default='Discover Our Impact')
    primary_button_url = models.CharField(max_length=200, default='/about/')

    secondary_button_text = models.CharField(max_length=60, default='Join Our Mission', blank=True)
    secondary_button_url = models.CharField(max_length=200, default='/accounts/register/', blank=True)

    overlay_opacity = models.PositiveSmallIntegerField(default=50, help_text='Dark overlay percentage (0-100)')
    text_position = models.CharField(max_length=20, choices=TEXT_POSITION_CHOICES, default='center')

    order = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['order', '-created_at']
        indexes = [
            models.Index(fields=['is_active', 'order']),
        ]

    @property
    def web_image_url(self) -> str:
        if self.image_web:
            return self.image_web.url
        if self.image:
            return self.image.url
        return ''

    @property
    def thumb_image_url(self) -> str:
        if self.image_thumb:
            return self.image_thumb.url
        if self.image_web:
            return self.image_web.url
        if self.image:
            return self.image.url
        return ''

    @property
    def responsive_srcset(self) -> str:
        parts = []
        if self.image_thumb:
            parts.append(f'{self.image_thumb.url} 420w')
        if self.image_web:
            parts.append(f'{self.image_web.url} 2000w')
        elif self.image:
            parts.append(f'{self.image.url} 2000w')
        return ', '.join(parts)

    def __str__(self):
        return f'{self.title} (Order: {self.order})'


class HomeSection(models.Model):
    """Admin-controlled homepage sections show/hide and visual sequence."""

    SECTION_CHOICES = [
        ('about', 'About Us & Purpose'),
        ('programs', 'Vocational Programs'),
        ('stats', 'Impact Stats Counters'),
        ('gallery', 'Gallery Highlights'),
        ('news', 'Chronicles & News'),
        ('testimonials', 'Voices of Impact (Testimonials)'),
        ('team', 'Leadership & Team'),
        ('partners', 'Partners & Allies'),
        ('cta', 'Call to Action Banner'),
    ]

    section_key = models.CharField(max_length=50, unique=True, choices=SECTION_CHOICES)
    name = models.CharField(max_length=100)
    order = models.PositiveIntegerField(default=0)
    is_visible = models.BooleanField(default=True)

    VISIBILITY_CACHE_KEY = 'bohn:home_sections_visibility'

    class Meta:
        ordering = ['order', 'name']

    @classmethod
    def invalidate_visibility_cache(cls):
        try:
            from django.core.cache import cache
            cache.delete(cls.VISIBILITY_CACHE_KEY)
        except Exception:
            pass

    @classmethod
    def get_visibility_map(cls):
        from django.db import connection
        use_cache = not connection.in_atomic_block
        if use_cache:
            try:
                from django.core.cache import cache
                cached = cache.get(cls.VISIBILITY_CACHE_KEY)
                if isinstance(cached, dict):
                    return cached
            except Exception:
                pass
        data = {s.section_key: s.is_visible for s in cls.objects.only('section_key', 'is_visible')}
        if use_cache:
            try:
                from django.core.cache import cache
                cache.set(cls.VISIBILITY_CACHE_KEY, data, 300)
            except Exception:
                pass
        return data

    def save(self, *args, **kwargs):
        from django.db import transaction
        super().save(*args, **kwargs)
        self.invalidate_visibility_cache()
        transaction.on_commit(self.invalidate_visibility_cache)

    def delete(self, *args, **kwargs):
        from django.db import transaction
        res = super().delete(*args, **kwargs)
        self.invalidate_visibility_cache()
        transaction.on_commit(self.invalidate_visibility_cache)
        return res

    def __str__(self):
        return f'{self.name} ({"Visible" if self.is_visible else "Hidden"})'


class ImpactStat(models.Model):
    """Measurable counter statistics displayed on homepage."""

    label = models.CharField(max_length=120)
    number = models.PositiveIntegerField(default=100)
    suffix = models.CharField(max_length=15, blank=True, default='+')
    icon = models.CharField(max_length=50, default='users', help_text='Lucide icon name, e.g. users, award, heart')
    order = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['order', 'id']
        indexes = [
            models.Index(fields=['is_active', 'order']),
        ]

    def __str__(self):
        return f'{self.number}{self.suffix} {self.label}'


class Testimonial(models.Model):
    """Testimonial from community members, beneficiaries, or partners."""

    author_name = models.CharField(max_length=150)
    author_role = models.CharField(max_length=150, help_text='e.g. Tailoring Graduate, Class of 2024')
    author_photo = models.ImageField(upload_to='testimonials/', blank=True, null=True)
    photo_thumb = models.ImageField(upload_to='testimonials/thumbs/', blank=True, null=True)
    source_sha256 = models.CharField(max_length=64, blank=True, default='')
    quote = models.TextField()
    rating = models.PositiveSmallIntegerField(default=5)
    order = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['order', '-created_at']
        indexes = [
            models.Index(fields=['is_active', 'order']),
        ]

    @property
    def display_photo_url(self) -> str:
        if self.photo_thumb:
            return self.photo_thumb.url
        if self.author_photo:
            return self.author_photo.url
        return ''

    def __str__(self):
        return f'{self.author_name} ({self.author_role})'


class TeamMember(models.Model):
    """Team & Leadership members."""

    name = models.CharField(max_length=150)
    role = models.CharField(max_length=150)
    bio = models.TextField(blank=True)
    photo = models.ImageField(upload_to='team/', blank=True, null=True)
    photo_thumb = models.ImageField(upload_to='team/thumbs/', blank=True, null=True)
    source_sha256 = models.CharField(max_length=64, blank=True, default='')
    email = models.EmailField(blank=True)
    linkedin_url = models.URLField(blank=True)
    twitter_url = models.URLField(blank=True)
    order = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['order', 'name']
        indexes = [
            models.Index(fields=['is_active', 'order']),
        ]

    @property
    def display_photo_url(self) -> str:
        if self.photo_thumb:
            return self.photo_thumb.url
        if self.photo:
            return self.photo.url
        return ''

    def __str__(self):
        return f'{self.name} — {self.role}'


class PartnerLogo(models.Model):
    """Partner, donor, and sponsor logos."""

    name = models.CharField(max_length=150)
    logo = models.ImageField(upload_to='partners/')
    website_url = models.URLField(blank=True)
    order = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['order', 'name']
        indexes = [
            models.Index(fields=['is_active', 'order']),
        ]

    def __str__(self):
        return self.name


class ContentPage(models.Model):
    """Editable static content pages such as About, Programs, Terms, and Privacy."""

    slug = models.SlugField(unique=True, max_length=100)
    title = models.CharField(max_length=200)
    content = models.TextField(help_text='HTML / Rich content')
    meta_description = models.CharField(max_length=300, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['title']

    def __str__(self):
        return self.title


class NewsEvent(models.Model):
    """News, events, and community announcements."""

    CATEGORY_CHOICES = [
        ('news', 'News Chronicle'),
        ('event', 'Community Event'),
        ('announcement', 'Official Announcement'),
    ]

    STATUS_CHOICES = [
        ('draft', 'Draft'),
        ('published', 'Published'),
        ('scheduled', 'Scheduled'),
    ]

    title = models.CharField(max_length=250)
    slug = models.SlugField(unique=True, max_length=250)
    category = models.CharField(max_length=100, default='news')
    summary = models.TextField(max_length=400)
    content = models.TextField()
    cover_image = models.ImageField(upload_to='news/', blank=True, null=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='published')
    event_date = models.DateTimeField(blank=True, null=True)
    published_at = models.DateTimeField(default=timezone.now)
    is_featured = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-published_at']

    def __str__(self):
        return self.title

    def get_category_display(self):
        return dict(self.CATEGORY_CHOICES).get(self.category, self.category)


class FAQ(models.Model):
    """Frequently asked questions for community guidance."""

    question = models.CharField(max_length=300)
    answer = models.TextField()
    category = models.CharField(max_length=100, default='General')
    order = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        verbose_name = 'FAQ'
        verbose_name_plural = 'FAQs'
        ordering = ['order', 'id']

    def __str__(self):
        return self.question


class AuditLog(models.Model):
    """System-wide audit trail recording admin actions, security events, and modifications."""

    actor = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='audit_logs',
    )
    action = models.CharField(max_length=120)
    target_model = models.CharField(max_length=100, blank=True)
    target_id = models.CharField(max_length=100, blank=True)
    details = models.TextField(blank=True)
    old_values = models.JSONField(default=dict, blank=True)
    new_values = models.JSONField(default=dict, blank=True)
    is_protected = models.BooleanField(
        default=False,
        help_text='Undeletable audit record created when logs are purged.',
    )
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    timestamp = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-timestamp']

    def __str__(self):
        actor_name = self.actor.username if self.actor else 'System'
        return f'[{self.timestamp.strftime("%Y-%m-%d %H:%M")}] {actor_name} -> {self.action}'

    PROTECTED_ACTIONS = frozenset({
        'AUDIT_LOG_PURGED',
        'PAYMENT_ERRORS_DELETED',
        'PAYMENT_ERRORS_CLEARED',
        'PAYMENT_ERRORS_AUTO_PURGED',
    })

    def delete(self, *args, **kwargs):
        if self.is_protected or self.action in self.PROTECTED_ACTIONS:
            raise ValueError(f'Protected {self.action} audit entries cannot be deleted.')
        return super().delete(*args, **kwargs)

    @classmethod
    def log(
        cls,
        action,
        actor=None,
        target_model='',
        target_id='',
        details='',
        request=None,
        old_values=None,
        new_values=None,
        is_protected=False,
    ):
        """Helper to create an audit log entry conveniently."""
        ip = None
        if request:
            if not actor and request.user.is_authenticated:
                actor = request.user
            x_forwarded = request.META.get('HTTP_X_FORWARDED_FOR')
            if x_forwarded:
                ip = x_forwarded.split(',')[0].strip()
            else:
                ip = request.META.get('REMOTE_ADDR')
        return cls.objects.create(
            actor=actor,
            action=action,
            target_model=target_model,
            target_id=str(target_id),
            details=details,
            old_values=old_values or {},
            new_values=new_values or {},
            is_protected=bool(is_protected or action in cls.PROTECTED_ACTIONS),
            ip_address=ip,
        )


class TypedOption(models.Model):
    """Managed registry for typed categories, tracks, and collaboration types across the platform."""

    SCOPE_PROGRAM_TRACK = 'program_track'
    SCOPE_OPPORTUNITY_CATEGORY = 'opportunity_category'
    SCOPE_PARTNERSHIP_SUPPORT = 'partnership_support'
    SCOPE_STORY_CATEGORY = 'story_category'
    SCOPE_NEWS_CATEGORY = 'news_category'
    SCOPE_FAQ_CATEGORY = 'faq_category'
    SCOPE_DOCUMENT_CATEGORY = 'document_category'
    SCOPE_PARTNER_TIER = 'partner_tier'
    SCOPE_GALLERY_CATEGORY = 'gallery_category'

    SCOPE_CHOICES = [
        (SCOPE_PROGRAM_TRACK, 'Program Track / Category'),
        (SCOPE_OPPORTUNITY_CATEGORY, 'Opportunity & Volunteer Category'),
        (SCOPE_PARTNERSHIP_SUPPORT, 'Partnership Support / Collaboration Type'),
        (SCOPE_STORY_CATEGORY, 'Story & Submission Category'),
        (SCOPE_NEWS_CATEGORY, 'News & Event Category'),
        (SCOPE_FAQ_CATEGORY, 'FAQ Category'),
        (SCOPE_DOCUMENT_CATEGORY, 'Transparency Document Category'),
        (SCOPE_PARTNER_TIER, 'Partner Organization Tier / Type'),
        (SCOPE_GALLERY_CATEGORY, 'Gallery Album Category'),
    ]

    scope = models.CharField(max_length=40, choices=SCOPE_CHOICES, db_index=True)
    name = models.CharField(max_length=100)
    slug = models.SlugField(max_length=120, db_index=True)
    previous_slugs = models.JSONField(default=list, blank=True)
    legacy_code = models.CharField(max_length=50, blank=True, db_index=True)
    display_order = models.PositiveIntegerField(default=0, db_index=True)
    is_active = models.BooleanField(default=True, db_index=True)
    is_deleted = models.BooleanField(default=False, db_index=True)
    deleted_at = models.DateTimeField(null=True, blank=True)
    deleted_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='deleted_typed_options',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['scope', 'display_order', 'name']
        unique_together = [('scope', 'name'), ('scope', 'slug')]
        verbose_name = 'Category / Typed Option'
        verbose_name_plural = 'Categories & Types'

    def __str__(self):
        return f'{self.name} ({self.get_scope_display()})'

    def soft_delete(self, actor=None):
        self.is_deleted = True
        self.is_active = False
        self.deleted_at = timezone.now()
        self.deleted_by = actor
        self.save(update_fields=['is_deleted', 'is_active', 'deleted_at', 'deleted_by', 'updated_at'])

    def restore(self):
        self.is_deleted = False
        self.is_active = True
        self.deleted_at = None
        self.deleted_by = None
        self.save(update_fields=['is_deleted', 'is_active', 'deleted_at', 'deleted_by', 'updated_at'])

    def save(self, *args, **kwargs):
        from django.utils.text import slugify
        import re

        self.name = re.sub(r'\s+', ' ', (self.name or '')).strip()[:100]
        if not self.slug:
            base = slugify(self.name)[:100] or 'category'
            candidate = base
            idx = 2
            while TypedOption.objects.filter(scope=self.scope, slug=candidate).exclude(pk=self.pk).exists():
                suffix = f'-{idx}'
                candidate = f'{base[:115 - len(suffix)]}{suffix}'
                idx += 1
            self.slug = candidate
        super().save(*args, **kwargs)
        from django.core.cache import cache
        from django.db import transaction
        keys = [f'bohn_typed_opts_{self.scope}', f'bohn_typed_suggestions_{self.scope}']
        cache.delete_many(keys)
        transaction.on_commit(lambda ks=keys: cache.delete_many(ks))

    def delete(self, *args, **kwargs):
        scope = self.scope
        res = super().delete(*args, **kwargs)
        from django.core.cache import cache
        from django.db import transaction
        keys = [f'bohn_typed_opts_{scope}', f'bohn_typed_suggestions_{scope}']
        cache.delete_many(keys)
        transaction.on_commit(lambda ks=keys: cache.delete_many(ks))
        return res


class ApplicationTypeConfig(models.Model):
    """
    Data-driven Application Type Registry with Super Admin editable automation settings.
    Defines destination lists, workflow statuses, notification recipients, reminder SLAs,
    email template keys, account invitation rules, and auto-approval per application type.
    """

    TYPE_STUDENT = 'student'
    TYPE_VOLUNTEER = 'volunteer'
    TYPE_MENTOR = 'mentor'
    TYPE_INTERN = 'intern'
    TYPE_PARTNER = 'partner'
    TYPE_EQUIPMENT = 'equipment'
    TYPE_SPONSOR = 'sponsor'
    TYPE_ENQUIRY = 'enquiry'

    TYPE_CHOICES = [
        (TYPE_STUDENT, 'Student / Trainee Admission'),
        (TYPE_VOLUNTEER, 'Volunteer'),
        (TYPE_MENTOR, 'Mentor'),
        (TYPE_INTERN, 'Intern'),
        (TYPE_PARTNER, 'Partner (Institutional)'),
        (TYPE_EQUIPMENT, 'Equipment Proposal'),
        (TYPE_SPONSOR, 'Sponsor / Supporter'),
        (TYPE_ENQUIRY, 'General Enquiry'),
    ]

    type_key = models.CharField(max_length=30, choices=TYPE_CHOICES, unique=True, db_index=True)
    label = models.CharField(max_length=100)
    reference_prefix = models.CharField(max_length=10, default='APP')
    destination_list = models.CharField(max_length=120, default='Applications Center')
    destination_url_name = models.CharField(max_length=80, default='dashboard:applications_center')
    workflow_statuses = models.JSONField(default=list, blank=True)
    auto_approve = models.BooleanField(
        default=False,
        help_text='When enabled, new submissions of this type are automatically approved and promoted on submission.',
    )
    send_account_invite = models.BooleanField(
        default=True,
        help_text='Automatically send a 7-day single-use account invitation link if the applicant does not yet have an account.',
    )
    notify_roles = models.CharField(
        max_length=150,
        default='super_admin,admin',
        help_text='Comma-separated staff roles or coordinators who receive in-app notifications.',
    )
    coordinator_title = models.CharField(
        max_length=100,
        default='Program & Admissions Coordinator',
        help_text='Responsible coordinator role label for this application stream.',
    )
    staff_recipient_emails = models.TextField(
        blank=True,
        help_text='Optional comma-separated staff email addresses to receive instant or digest email alerts for this type.',
    )
    send_staff_email_digest = models.BooleanField(
        default=False,
        help_text='Send email notifications/digests to the configured staff recipient emails when new applications arrive.',
    )
    reminder_pending_days = models.PositiveSmallIntegerField(
        default=3,
        help_text='Remind staff when an application remains pending review for more than N days.',
    )
    reminder_incomplete_days = models.PositiveSmallIntegerField(
        default=2,
        help_text='Remind applicants who have not yet activated their invitation link after N days.',
    )
    invitation_expiry_days = models.PositiveSmallIntegerField(
        default=7,
        help_text='Number of days before an unused account creation invitation link expires.',
    )
    tpl_submission_confirm = models.CharField(max_length=80, default='volunteer_application_invite')
    tpl_under_review = models.CharField(max_length=80, default='application_under_review')
    tpl_more_info = models.CharField(max_length=80, default='application_more_info_requested')
    tpl_accepted = models.CharField(max_length=80, default='application_accepted_next_steps')
    tpl_waitlisted = models.CharField(max_length=80, default='application_waitlisted')
    tpl_rejected = models.CharField(max_length=80, default='application_rejected')
    acceptance_action_description = models.TextField(
        blank=True,
        help_text='Plain-English description of what happens automatically when an application of this type is accepted.',
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['id']
        verbose_name = 'Application Type Configuration'
        verbose_name_plural = 'Application Type Configurations'

    def __str__(self):
        return f'{self.label} ({self.reference_prefix})'

    DEFAULT_SPECS = [
        {
            'type_key': TYPE_STUDENT,
            'label': 'Student / Trainee Admission',
            'reference_prefix': 'STU',
            'destination_list': 'Students / Trainees (Admissions & Cohorts)',
            'destination_url_name': 'dashboard:admissions',
            'workflow_statuses': ['pending', 'under_review', 'more_info', 'waitlisted', 'accepted', 'rejected', 'withdrawn'],
            'auto_approve': False,
            'send_account_invite': True,
            'notify_roles': 'super_admin,admin',
            'coordinator_title': 'Program Coordinator',
            'tpl_submission_confirm': 'student_application_invite',
            'tpl_under_review': 'application_under_review',
            'tpl_more_info': 'application_more_info_requested',
            'tpl_accepted': 'application_accepted_next_steps',
            'tpl_waitlisted': 'application_waitlisted',
            'tpl_rejected': 'application_rejected',
            'acceptance_action_description': (
                'Assigns the "Student / Trainee" group and permissions, enrols the student into their selected '
                'Cohort and updates the cohort seat count, activates their Student Member Portal, and sends '
                'the acceptance email with cohort start date, login link, and documents to bring.'
            ),
        },
        {
            'type_key': TYPE_VOLUNTEER,
            'label': 'Volunteer',
            'reference_prefix': 'VOL',
            'destination_list': 'Volunteers Roster',
            'destination_url_name': 'dashboard:volunteers',
            'workflow_statuses': ['pending', 'under_review', 'more_info', 'waitlisted', 'approved', 'declined', 'withdrawn'],
            'auto_approve': False,
            'send_account_invite': True,
            'notify_roles': 'super_admin,admin',
            'coordinator_title': 'Volunteer Coordinator',
            'tpl_submission_confirm': 'volunteer_application_invite',
            'tpl_under_review': 'application_under_review',
            'tpl_more_info': 'application_more_info_requested',
            'tpl_accepted': 'application_accepted_next_steps',
            'tpl_waitlisted': 'application_waitlisted',
            'tpl_rejected': 'application_rejected',
            'acceptance_action_description': (
                'Assigns the "Volunteer" group and permissions, marks the profile as an Active Volunteer, '
                'places them in the Volunteers list, unlocks Volunteer Member Portal resources and events, '
                'and sends the onboarding welcome email.'
            ),
        },
        {
            'type_key': TYPE_MENTOR,
            'label': 'Mentor',
            'reference_prefix': 'MNT',
            'destination_list': 'Mentors Roster',
            'destination_url_name': 'dashboard:mentors',
            'workflow_statuses': ['pending', 'under_review', 'more_info', 'waitlisted', 'approved', 'declined', 'withdrawn'],
            'auto_approve': False,
            'send_account_invite': True,
            'notify_roles': 'super_admin,admin',
            'coordinator_title': 'Mentorship Coordinator',
            'tpl_submission_confirm': 'mentor_application_invite',
            'tpl_under_review': 'application_under_review',
            'tpl_more_info': 'application_more_info_requested',
            'tpl_accepted': 'application_accepted_next_steps',
            'tpl_waitlisted': 'application_waitlisted',
            'tpl_rejected': 'application_rejected',
            'acceptance_action_description': (
                'Assigns the "Mentor" group and permissions, marks the profile as an Active Technical/Career Mentor, '
                'places them in the Mentors list, unlocks Mentor Portal resources, and sends the mentor onboarding email.'
            ),
        },
        {
            'type_key': TYPE_INTERN,
            'label': 'Intern',
            'reference_prefix': 'INT',
            'destination_list': 'Interns & Fellows Roster',
            'destination_url_name': 'dashboard:volunteers',
            'workflow_statuses': ['pending', 'under_review', 'more_info', 'waitlisted', 'approved', 'declined', 'withdrawn'],
            'auto_approve': False,
            'send_account_invite': True,
            'notify_roles': 'super_admin,admin',
            'coordinator_title': 'Internship & Placement Coordinator',
            'tpl_submission_confirm': 'intern_application_invite',
            'tpl_under_review': 'application_under_review',
            'tpl_more_info': 'application_more_info_requested',
            'tpl_accepted': 'application_accepted_next_steps',
            'tpl_waitlisted': 'application_waitlisted',
            'tpl_rejected': 'application_rejected',
            'acceptance_action_description': (
                'Assigns the "Intern" and "Volunteer" groups, marks the profile as an Active Intern, '
                'places them in the Interns/Volunteers roster, unlocks Intern Portal materials, and sends the acceptance email.'
            ),
        },
        {
            'type_key': TYPE_PARTNER,
            'label': 'Partner (Institutional)',
            'reference_prefix': 'PRT',
            'destination_list': 'Institutional Partnerships Hub',
            'destination_url_name': 'dashboard:partnerships',
            'workflow_statuses': ['new', 'under_review', 'more_info', 'accepted', 'partner_onboarded', 'declined', 'completed'],
            'auto_approve': False,
            'send_account_invite': True,
            'notify_roles': 'super_admin,admin',
            'coordinator_title': 'Partnerships Desk Lead',
            'tpl_submission_confirm': 'partner_proposal_received',
            'tpl_under_review': 'application_under_review',
            'tpl_more_info': 'application_more_info_requested',
            'tpl_accepted': 'application_accepted_next_steps',
            'tpl_waitlisted': 'application_waitlisted',
            'tpl_rejected': 'application_rejected',
            'acceptance_action_description': (
                'Assigns the "Partner" group to the contact person, creates or activates the PartnerOrganization '
                'record in the Institutional Partners directory, unlocks Partner Portal content, and sends the partnership acceptance email.'
            ),
        },
        {
            'type_key': TYPE_EQUIPMENT,
            'label': 'Equipment Proposal',
            'reference_prefix': 'EQP',
            'destination_list': 'Equipment Proposals & Hardware Donations',
            'destination_url_name': 'dashboard:partnerships',
            'workflow_statuses': ['new', 'under_review', 'more_info', 'accepted', 'partner_onboarded', 'declined', 'completed'],
            'auto_approve': False,
            'send_account_invite': True,
            'notify_roles': 'super_admin,admin',
            'coordinator_title': 'Operations & Hardware Partnerships Lead',
            'tpl_submission_confirm': 'equipment_proposal_received',
            'tpl_under_review': 'application_under_review',
            'tpl_more_info': 'application_more_info_requested',
            'tpl_accepted': 'application_accepted_next_steps',
            'tpl_waitlisted': 'application_waitlisted',
            'tpl_rejected': 'application_rejected',
            'acceptance_action_description': (
                'Assigns the "Partner" group to the proposer, registers the organization under Technology & Hardware Partners, '
                'unlocks Partner Portal tracking, and sends next-step delivery/handover instructions.'
            ),
        },
        {
            'type_key': TYPE_SPONSOR,
            'label': 'Sponsor / Supporter',
            'reference_prefix': 'SPN',
            'destination_list': 'Sponsors & Cohort Supporters',
            'destination_url_name': 'dashboard:partnerships',
            'workflow_statuses': ['new', 'under_review', 'more_info', 'accepted', 'partner_onboarded', 'declined', 'completed'],
            'auto_approve': False,
            'send_account_invite': True,
            'notify_roles': 'super_admin,admin',
            'coordinator_title': 'Resource Mobilization Coordinator',
            'tpl_submission_confirm': 'sponsor_proposal_received',
            'tpl_under_review': 'application_under_review',
            'tpl_more_info': 'application_more_info_requested',
            'tpl_accepted': 'application_accepted_next_steps',
            'tpl_waitlisted': 'application_waitlisted',
            'tpl_rejected': 'application_rejected',
            'acceptance_action_description': (
                'Assigns the "Donor / Supporter" and "Partner" groups, activates Sponsor/Donor Member Portal access '
                'with impact reports and cohort sponsorship tracking, and sends the sponsorship welcome email.'
            ),
        },
        {
            'type_key': TYPE_ENQUIRY,
            'label': 'General Enquiry',
            'reference_prefix': 'ENQ',
            'destination_list': 'Enquiries & Contact Inbox',
            'destination_url_name': 'dashboard:notifications',
            'workflow_statuses': ['submitted', 'under_review', 'responded', 'archived'],
            'auto_approve': False,
            'send_account_invite': False,
            'notify_roles': 'super_admin,admin',
            'coordinator_title': 'Community Communications Desk',
            'tpl_submission_confirm': 'enquiry_received',
            'tpl_under_review': 'application_under_review',
            'tpl_more_info': 'application_more_info_requested',
            'tpl_accepted': 'application_accepted_next_steps',
            'tpl_waitlisted': 'application_waitlisted',
            'tpl_rejected': 'application_rejected',
            'acceptance_action_description': (
                'Marks the enquiry as resolved/responded or allows one-click reclassification into a Student, '
                'Volunteer, Mentor, Intern, or Partnership application.'
            ),
        },
    ]

    @classmethod
    def seed_defaults(cls):
        for spec in cls.DEFAULT_SPECS:
            cls.objects.get_or_create(type_key=spec['type_key'], defaults=spec)

    @classmethod
    def get_for_type(cls, type_key: str):
        key = (type_key or '').strip().lower()
        obj = cls.objects.filter(type_key=key).first()
        if not obj:
            cls.seed_defaults()
            obj = cls.objects.filter(type_key=key).first()
        return obj
