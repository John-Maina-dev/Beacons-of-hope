from django.contrib import admin, messages
from django.utils.text import slugify

from .models import (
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


@admin.register(SiteSetting)
class SiteSettingAdmin(admin.ModelAdmin):
    list_display = ('site_name', 'contact_email', 'contact_phone', 'maintenance_mode', 'registration_enabled', 'updated_at')

    def has_add_permission(self, request):
        return not SiteSetting.objects.exists()

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(HeroSlide)
class HeroSlideAdmin(admin.ModelAdmin):
    list_display = ('title', 'badge', 'order', 'is_active', 'created_at')
    list_editable = ('order', 'is_active')
    search_fields = ('title', 'subtitle')


@admin.register(HomeSection)
class HomeSectionAdmin(admin.ModelAdmin):
    list_display = ('name', 'section_key', 'order', 'is_visible')
    list_editable = ('order', 'is_visible')


@admin.register(ImpactStat)
class ImpactStatAdmin(admin.ModelAdmin):
    list_display = ('label', 'number', 'suffix', 'icon', 'order', 'is_active')
    list_editable = ('order', 'is_active')


@admin.register(Testimonial)
class TestimonialAdmin(admin.ModelAdmin):
    list_display = ('author_name', 'author_role', 'rating', 'order', 'is_active')
    list_editable = ('order', 'is_active')
    search_fields = ('author_name', 'quote')


@admin.register(TeamMember)
class TeamMemberAdmin(admin.ModelAdmin):
    list_display = ('name', 'role', 'email', 'order', 'is_active')
    list_editable = ('order', 'is_active')
    search_fields = ('name', 'role')


@admin.register(PartnerLogo)
class PartnerLogoAdmin(admin.ModelAdmin):
    list_display = ('name', 'website_url', 'order', 'is_active')
    list_editable = ('order', 'is_active')


@admin.register(ContentPage)
class ContentPageAdmin(admin.ModelAdmin):
    list_display = ('title', 'slug', 'updated_at')
    prepopulated_fields = {'slug': ('title',)}


@admin.register(NewsEvent)
class NewsEventAdmin(admin.ModelAdmin):
    list_display = ('title', 'category', 'status', 'event_date', 'published_at', 'is_featured')
    list_filter = ('category', 'status', 'is_featured')
    search_fields = ('title', 'summary', 'content')
    prepopulated_fields = {'slug': ('title',)}


@admin.register(FAQ)
class FAQAdmin(admin.ModelAdmin):
    list_display = ('question', 'category', 'order', 'is_active')
    list_editable = ('order', 'is_active')
    search_fields = ('question', 'answer')


@admin.register(AuditLog)
class AuditLogAdmin(admin.ModelAdmin):
    list_display = ('timestamp', 'actor', 'action', 'target_model', 'target_id', 'ip_address')
    list_filter = ('action', 'target_model', 'timestamp')
    search_fields = ('action', 'details', 'target_id', 'ip_address')
    readonly_fields = ('timestamp', 'actor', 'action', 'target_model', 'target_id', 'details', 'ip_address')

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Category)
class CategoryAdmin(admin.ModelAdmin):
    list_display = ('name', 'slug')
    search_fields = ('name',)
    prepopulated_fields = {'slug': ('name',)}


@admin.register(Story)
class StoryAdmin(admin.ModelAdmin):
    list_display = ('title', 'author', 'category', 'is_featured', 'published_date')
    list_filter = ('category', 'is_featured', 'published_date')
    search_fields = ('title', 'author', 'content')
    prepopulated_fields = {'slug': ('title',)}


def _unique_story_slug(title):
    base = slugify(title)[:45] or 'story'
    slug = base
    counter = 2
    while Story.objects.filter(slug=slug).exists():
        slug = f'{base}-{counter}'
        counter += 1
    return slug


@admin.register(StorySubmission)
class StorySubmissionAdmin(admin.ModelAdmin):
    list_display = ('title', 'name', 'email', 'category', 'status', 'submitted_at')
    list_filter = ('status', 'category', 'submitted_at')
    search_fields = ('title', 'name', 'email', 'content')
    readonly_fields = ('submitted_at',)
    actions = ['approve_and_publish', 'reject_submissions']

    @admin.action(description='Approve selected submissions and publish as stories')
    def approve_and_publish(self, request, queryset):
        published = 0
        for submission in queryset.filter(status=StorySubmission.STATUS_PENDING):
            Story.objects.create(
                title=submission.title,
                slug=_unique_story_slug(submission.title),
                author=submission.name,
                category=submission.category,
                summary=submission.summary,
                content=submission.content,
                cover_image=submission.cover_image or None,
            )
            submission.status = StorySubmission.STATUS_APPROVED
            submission.save(update_fields=['status'])
            published += 1
        self.message_user(request, f'{published} submission(s) published as stories.', messages.SUCCESS)

    @admin.action(description='Reject selected submissions')
    def reject_submissions(self, request, queryset):
        updated = queryset.filter(status=StorySubmission.STATUS_PENDING).update(
            status=StorySubmission.STATUS_REJECTED
        )
        self.message_user(request, f'{updated} submission(s) rejected.', messages.WARNING)
