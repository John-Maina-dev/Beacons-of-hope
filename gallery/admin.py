from django.contrib import admin
from .models import Album, MediaItem


class MediaItemInline(admin.TabularInline):
    model = MediaItem
    extra = 1
    fields = ('media_type', 'thumbnail_file', 'caption', 'order', 'is_featured', 'is_hidden')
    readonly_fields = ('thumbnail_file',)


@admin.register(Album)
class AlbumAdmin(admin.ModelAdmin):
    list_display = ('title', 'date', 'location', 'visibility', 'is_featured', 'order', 'media_count')
    list_filter = ('visibility', 'is_featured', 'date')
    search_fields = ('title', 'location', 'description')
    prepopulated_fields = {'slug': ('title',)}
    inlines = [MediaItemInline]


@admin.register(MediaItem)
class MediaItemAdmin(admin.ModelAdmin):
    list_display = ('id', 'album', 'media_type', 'caption', 'order', 'is_featured', 'is_hidden', 'created_at')
    list_filter = ('media_type', 'is_featured', 'is_hidden', 'album')
    search_fields = ('caption',)
