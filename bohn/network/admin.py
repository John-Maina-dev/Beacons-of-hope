import csv

from django.contrib import admin
from django.http import HttpResponse
from django.utils import timezone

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


@admin.action(description='Export selected records as CSV (opens in Excel)')
def export_as_csv(modeladmin, request, queryset):
    """Download the selected (or filtered) rows as an Excel-compatible CSV file.

    Choice fields are written using their human-readable labels, related objects
    by their string value, and the file carries a UTF-8 BOM so Excel opens
    names with accents and Swahili/Kisii spellings correctly.
    """
    opts = modeladmin.model._meta
    fields = list(opts.fields)
    timestamp = timezone.localtime().strftime('%Y%m%d-%H%M')

    response = HttpResponse(content_type='text/csv; charset=utf-8')
    response['Content-Disposition'] = f'attachment; filename="{opts.model_name}-{timestamp}.csv"'
    response.write('\ufeff')

    writer = csv.writer(response)
    writer.writerow([str(f.verbose_name).title() for f in fields])

    for obj in queryset:
        row = []
        for field in fields:
            if field.choices:
                value = getattr(obj, f'get_{field.name}_display')()
            else:
                value = getattr(obj, field.name)
            if value is None:
                value = ''
            elif hasattr(value, 'tzinfo') and getattr(value, 'tzinfo', None) is not None:
                value = timezone.localtime(value).strftime('%Y-%m-%d %H:%M')
            elif field.get_internal_type() in ('FileField', 'ImageField'):
                value = value.url if value else ''
            row.append(str(value))
        writer.writerow(row)
    return response


@admin.register(ImpactMetric)
class ImpactMetricAdmin(admin.ModelAdmin):
    list_display = ('title', 'baseline_value', 'current_value', 'unit_suffix', 'display_order')
    list_editable = ('display_order',)
    search_fields = ('title', 'description')


@admin.register(Program)
class ProgramAdmin(admin.ModelAdmin):
    list_display = ('title', 'location', 'is_active')
    list_filter = ('is_active', 'location')
    search_fields = ('title', 'summary', 'objectives')
    prepopulated_fields = {'slug': ('title',)}


@admin.register(ImpactStory)
class ImpactStoryAdmin(admin.ModelAdmin):
    list_display = ('title', 'beneficiary_name', 'program', 'is_featured', 'published_date')
    list_filter = ('program', 'is_featured', 'published_date')
    search_fields = ('title', 'beneficiary_name', 'full_story', 'testimonial_quote')
    prepopulated_fields = {'slug': ('title',)}


@admin.register(TeamMember)
class TeamMemberAdmin(admin.ModelAdmin):
    list_display = ('name', 'role', 'member_type', 'display_order')
    list_filter = ('member_type',)
    list_editable = ('display_order',)
    search_fields = ('name', 'role', 'bio')


@admin.register(TransparencyDocument)
class TransparencyDocumentAdmin(admin.ModelAdmin):
    list_display = ('title', 'doc_type', 'fiscal_year', 'published_date')
    list_filter = ('doc_type', 'fiscal_year')
    search_fields = ('title', 'summary')
    date_hierarchy = 'published_date'


@admin.register(Donation)
class DonationAdmin(admin.ModelAdmin):
    list_display = (
        'transaction_reference', 'donor_name', 'donor_country', 'amount', 'currency',
        'frequency', 'payment_method', 'status', 'dedicated_project', 'created_at',
    )
    list_filter = ('status', 'currency', 'frequency', 'payment_method', 'dedicated_project', 'created_at')
    search_fields = ('transaction_reference', 'donor_name', 'donor_email', 'donor_country')
    readonly_fields = ('transaction_reference', 'created_at')
    date_hierarchy = 'created_at'
    actions = [export_as_csv]


@admin.register(TraineeApplication)
class TraineeApplicationAdmin(admin.ModelAdmin):
    list_display = ('full_name', 'program', 'age', 'gender', 'sub_county_ward', 'phone_whatsapp', 'status', 'applied_at')
    list_filter = ('status', 'program', 'gender', 'applied_at')
    list_editable = ('status',)
    search_fields = ('full_name', 'email', 'phone_whatsapp', 'sub_county_ward', 'guardian_name_contact')
    actions = [export_as_csv]


@admin.register(VolunteerApplication)
class VolunteerApplicationAdmin(admin.ModelAdmin):
    list_display = (
        'full_name', 'applicant_type', 'area_of_interest', 'country_of_origin',
        'available_start_date', 'available_end_date', 'needs_accommodation', 'created_at',
    )
    list_filter = ('applicant_type', 'area_of_interest', 'needs_accommodation', 'country_of_origin', 'created_at')
    search_fields = ('full_name', 'email', 'country_of_origin', 'skills_summary')
    actions = [export_as_csv]


@admin.register(PartnershipInquiry)
class PartnershipInquiryAdmin(admin.ModelAdmin):
    list_display = ('organization_name', 'contact_person', 'org_type', 'support_type', 'email', 'submitted_at')
    list_filter = ('org_type', 'support_type', 'submitted_at')
    search_fields = ('organization_name', 'contact_person', 'email', 'equipment_or_proposal_details')
    actions = [export_as_csv]


@admin.register(NewsletterSubscriber)
class NewsletterSubscriberAdmin(admin.ModelAdmin):
    list_display = ('email', 'is_active', 'subscribed_at')
    list_filter = ('is_active', 'subscribed_at')
    search_fields = ('email',)
    actions = [export_as_csv]


@admin.register(ContactMessage)
class ContactMessageAdmin(admin.ModelAdmin):
    list_display = ('subject', 'name', 'email', 'created_at')
    list_filter = ('created_at',)
    search_fields = ('name', 'email', 'subject', 'message')
    readonly_fields = ('created_at',)


@admin.register(UserProfile)
class UserProfileAdmin(admin.ModelAdmin):
    list_display = ('user', 'role', 'approval_status', 'phone_whatsapp', 'sub_county_ward', 'created_at')
    list_filter = ('role', 'approval_status', 'created_at')
    search_fields = ('user__username', 'user__first_name', 'user__last_name', 'user__email', 'phone_whatsapp', 'sub_county_ward')
    actions = [export_as_csv]


@admin.register(SiteSettings)
class SiteSettingsAdmin(admin.ModelAdmin):
    list_display = ('site_name', 'contact_email', 'contact_phone', 'show_urgent_appeal_banner')


@admin.register(HeroSlide)
class HeroSlideAdmin(admin.ModelAdmin):
    list_display = ('title', 'badge_text', 'display_order', 'is_active')
    list_editable = ('display_order', 'is_active')
    search_fields = ('title', 'subtitle', 'badge_text')


@admin.register(SessionMedia)
class SessionMediaAdmin(admin.ModelAdmin):
    list_display = ('title', 'media_type', 'program', 'session_date', 'location', 'is_featured_on_home')
    list_filter = ('media_type', 'is_featured_on_home', 'program', 'session_date')
    search_fields = ('title', 'caption', 'location')
    date_hierarchy = 'session_date'


@admin.register(SystemNotification)
class SystemNotificationAdmin(admin.ModelAdmin):
    list_display = ('title', 'recipient', 'notification_type', 'is_read', 'created_at')
    list_filter = ('notification_type', 'is_read', 'created_at')
    search_fields = ('title', 'message')


@admin.register(EmailLog)
class EmailLogAdmin(admin.ModelAdmin):
    list_display = ('subject', 'recipient_email', 'status', 'sent_by', 'sent_at')
    list_filter = ('status', 'sent_at')
    search_fields = ('recipient_email', 'subject', 'body_html', 'error_message')
    readonly_fields = ('sent_at',)
    actions = [export_as_csv]

