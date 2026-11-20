from django.db import models
from django.urls import reverse
from django.utils import timezone


class Album(models.Model):
    """An organized session or collection of photo and video chronicles."""

    VISIBILITY_PUBLIC = 'public'
    VISIBILITY_MEMBERS = 'members_only'
    VISIBILITY_CHOICES = [
        (VISIBILITY_PUBLIC, 'Public — Visible to all visitors'),
        (VISIBILITY_MEMBERS, 'Members Only — Approved users only'),
    ]

    title = models.CharField(max_length=200)
    slug = models.SlugField(unique=True, max_length=200)
    category = models.CharField(max_length=100, default='Community Chronicles', blank=True, db_index=True)
    date = models.DateField(default=timezone.now)
    location = models.CharField(max_length=200, default='Kisii, Kenya')
    description = models.TextField(blank=True)
    cover_image = models.ImageField(upload_to='gallery/covers/', blank=True, null=True)
    cover_thumb = models.ImageField(upload_to='gallery/covers/thumbs/', blank=True, null=True)
    source_sha256 = models.CharField(max_length=64, blank=True, default='')
    visibility = models.CharField(
        max_length=20,
        choices=VISIBILITY_CHOICES,
        default=VISIBILITY_PUBLIC,
    )
    is_featured = models.BooleanField(default=False)
    order = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['order', '-date', '-created_at']
        indexes = [
            models.Index(fields=['order', '-date']),
            models.Index(fields=['is_featured', 'order']),
        ]

    def __str__(self):
        return f'{self.title} ({self.date.strftime("%b %Y")})'

    def get_absolute_url(self):
        return reverse('gallery:album_detail', kwargs={'slug': self.slug})

    @property
    def media_count(self):
        annotated = getattr(self, 'visible_media_count', None)
        if annotated is not None:
            return annotated
        prefetched = getattr(self, '_prefetched_objects_cache', None)
        if prefetched and 'items' in prefetched:
            return sum(1 for item in prefetched['items'] if not item.is_hidden)
        return self.items.filter(is_hidden=False).count()

    @property
    def cover_url(self):
        if self.cover_thumb:
            return self.cover_thumb.url
        if self.cover_image:
            return self.cover_image.url
        prefetched = getattr(self, '_prefetched_objects_cache', None)
        if prefetched and 'items' in prefetched:
            first_item = next(
                (i for i in prefetched['items'] if not i.is_hidden and i.media_type == MediaItem.TYPE_PHOTO),
                None,
            )
        else:
            first_item = self.items.filter(is_hidden=False, media_type=MediaItem.TYPE_PHOTO).first()
        if first_item:
            if first_item.medium_file:
                return first_item.medium_file.url
            if first_item.thumbnail_file:
                return first_item.thumbnail_file.url
            if first_item.original_file:
                return first_item.original_file.url
        return '/static/images/placeholder_album.svg'


class MediaItem(models.Model):
    """Individual high-definition image or video element within an Album."""

    TYPE_PHOTO = 'photo'
    TYPE_VIDEO = 'video'
    MEDIA_TYPE_CHOICES = [
        (TYPE_PHOTO, 'High-Resolution Photo'),
        (TYPE_VIDEO, 'Video Chronicle (Upload / Embed)'),
    ]

    PROC_READY = 'ready'
    PROC_PROCESSING = 'processing'
    PROC_FAILED = 'failed'
    PROCESSING_STATUS_CHOICES = [
        (PROC_READY, 'Ready'),
        (PROC_PROCESSING, 'Optimizing Variants'),
        (PROC_FAILED, 'Optimization Failed'),
    ]

    album = models.ForeignKey(
        Album,
        on_delete=models.CASCADE,
        related_name='items',
    )
    media_type = models.CharField(
        max_length=10,
        choices=MEDIA_TYPE_CHOICES,
        default=TYPE_PHOTO,
    )
    processing_status = models.CharField(
        max_length=16,
        choices=PROCESSING_STATUS_CHOICES,
        default=PROC_READY,
        db_index=True,
    )
    processing_error = models.TextField(blank=True, default='')
    source_sha256 = models.CharField(max_length=64, blank=True, default='', db_index=True)

    # Image files
    original_file = models.FileField(upload_to='gallery/originals/', blank=True, null=True)
    large_web_file = models.ImageField(upload_to='gallery/large/', blank=True, null=True, help_text='Up to 2400px wide sharp web version')
    medium_file = models.ImageField(upload_to='gallery/medium/', blank=True, null=True, help_text='Up to 1200px wide responsive version')
    thumbnail_file = models.ImageField(upload_to='gallery/thumbs/', blank=True, null=True, help_text='Up to 450px wide crisp thumbnail')

    # Video fields
    video_file = models.FileField(upload_to='gallery/videos/', blank=True, null=True)
    external_video_url = models.URLField(blank=True, help_text='YouTube or Vimeo link')

    caption = models.CharField(max_length=300, blank=True)
    order = models.PositiveIntegerField(default=0)
    is_featured = models.BooleanField(default=False)
    is_hidden = models.BooleanField(default=False)

    width = models.PositiveIntegerField(null=True, blank=True)
    height = models.PositiveIntegerField(null=True, blank=True)
    file_size = models.PositiveBigIntegerField(default=0, help_text='File size in bytes')

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['order', 'id']
        indexes = [
            models.Index(fields=['album', 'is_hidden', 'order']),
            models.Index(fields=['album', 'is_hidden', 'media_type']),
        ]

    def __str__(self):
        return self.caption or f'{self.get_media_type_display()} #{self.pk} in {self.album.title}'

    @property
    def display_url(self):
        """Best sharp URL for full-screen lightbox presentation."""
        if self.large_web_file:
            return self.large_web_file.url
        if self.original_file:
            return self.original_file.url
        if self.video_file:
            return self.video_file.url
        return ''

    @property
    def thumbnail_url(self):
        """URL for grid cards and responsive galleries."""
        if self.thumbnail_file:
            return self.thumbnail_file.url
        if self.medium_file:
            return self.medium_file.url
        if self.large_web_file:
            return self.large_web_file.url
        if self.original_file:
            return self.original_file.url
        if self.external_video_url and 'youtube.com' in self.external_video_url:
            import re
            m = re.search(r'(?:v=|\/)([0-9A-Za-z_-]{11})', self.external_video_url)
            if m:
                return f'https://img.youtube.com/vi/{m.group(1)}/hqdefault.jpg'
        return '/static/images/placeholder_media.svg'

    @property
    def responsive_srcset(self) -> str:
        """Responsive srcset string for public gallery images."""
        parts = []
        if self.thumbnail_file:
            parts.append(f'{self.thumbnail_file.url} 450w')
        if self.medium_file:
            parts.append(f'{self.medium_file.url} 1200w')
        if self.large_web_file:
            parts.append(f'{self.large_web_file.url} 2400w')
        return ', '.join(parts)

    @property
    def formatted_size(self):
        """Human-readable size format."""
        num = self.file_size
        for unit in ['B', 'KB', 'MB', 'GB']:
            if abs(num) < 1024.0:
                return f'{num:3.1f} {unit}'
            num /= 1024.0
        return f'{num:.1f} TB'
