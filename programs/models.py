from django.db import models
from django.urls import reverse
from django.utils.text import slugify


class Program(models.Model):
    TRACK_ICT = 'ict'
    TRACK_AGRI = 'agriculture'
    TRACK_ENTREPRENEUR = 'entrepreneurship'

    TRACK_CHOICES = [
        (TRACK_ICT, 'Youth Digital Skills & Software Apprenticeship'),
        (TRACK_AGRI, 'Climate-Smart Agriculture & Hydroponics Incubator'),
        (TRACK_ENTREPRENEUR, 'Agri-Business & Green Micro-Enterprise'),
    ]

    title = models.CharField(max_length=200)
    slug = models.SlugField(max_length=220, unique=True, blank=True)
    track = models.CharField(max_length=100, default='Youth Digital Skills & Software Apprenticeship', db_index=True)
    tagline = models.CharField(max_length=255, blank=True, help_text='Punchy one-line summary')
    summary = models.TextField(help_text='Detailed narrative summary of the program')
    curriculum_pathways = models.TextField(
        blank=True,
        help_text='One curriculum module or step per line. Rendered as interactive learning pathway.',
    )
    objectives = models.TextField(blank=True, help_text='One core learning objective per line.')
    outcomes_achieved = models.TextField(blank=True, help_text='One measurable outcome or graduate milestone per line.')
    location = models.CharField(max_length=200, default='Kisii Innovation Center, Kenya', blank=True)
    duration = models.CharField(max_length=100, default='12 Weeks Intensive', blank=True)
    placement_rate = models.CharField(max_length=100, default='78% Employed / Enterprise', blank=True)
    tuition_status = models.CharField(max_length=100, default='100% Subsidized', blank=True)
    cover_image = models.ImageField(upload_to='programs/', blank=True, null=True)
    cover_thumb = models.ImageField(upload_to='programs/thumbs/', blank=True, null=True)
    source_sha256 = models.CharField(max_length=64, blank=True, default='')
    icon_name = models.CharField(
        max_length=50, default='laptop', blank=True,
        help_text='Lucide icon name (e.g. laptop, sprout, cpu, briefcase, book-open)',
    )
    badge_color = models.CharField(
        max_length=30, default='brand', blank=True,
        help_text='Color scheme: brand (blue/indigo), hope (amber/warm), emerald, purple',
    )
    is_active = models.BooleanField(
        default=True,
        db_index=True,
        verbose_name='Published (visible on website)',
        help_text='When checked, this program appears immediately on the public Programs page.',
    )
    show_on_home = models.BooleanField(
        default=True,
        db_index=True,
        verbose_name='Show on home page',
        help_text='When checked (and published), this program also appears in the Home page Programs section.',
    )
    order = models.PositiveIntegerField(
        default=0,
        db_index=True,
        verbose_name='Display order',
        help_text='Lower numbers appear first (e.g. 1 appears before 2).',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['order', 'title']
        verbose_name = 'Program'
        verbose_name_plural = 'Programs'
        indexes = [
            models.Index(fields=['is_active', 'order', 'title']),
            models.Index(fields=['is_active', 'show_on_home', 'order']),
        ]

    def __str__(self):
        return self.title

    def get_track_display(self):
        return dict(self.TRACK_CHOICES).get(self.track, self.track)

    def save(self, *args, **kwargs):
        if not self.slug:
            base_slug = slugify(self.title) or 'program'
            candidate = base_slug
            idx = 1
            while Program.objects.filter(slug=candidate).exclude(pk=self.pk).exists():
                candidate = f'{base_slug}-{idx}'
                idx += 1
            self.slug = candidate
        super().save(*args, **kwargs)

    def get_absolute_url(self):
        return reverse('programs:detail', kwargs={'slug': self.slug})

    @property
    def display_cover_url(self) -> str:
        if self.cover_thumb:
            return self.cover_thumb.url
        if self.cover_image:
            return self.cover_image.url
        return ''

    @staticmethod
    def _split_lines(text):
        if not text:
            return []
        return [line.strip() for line in text.splitlines() if line.strip()]

    @property
    def curriculum_list(self):
        return self._split_lines(self.curriculum_pathways)

    @property
    def objectives_list(self):
        return self._split_lines(self.objectives)

    @property
    def outcomes_list(self):
        return self._split_lines(self.outcomes_achieved)
