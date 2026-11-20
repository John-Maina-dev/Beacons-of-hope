from django.contrib import admin
from .models import EmailConfiguration, EmailLog, EmailTemplate, NewsletterSubscriber


@admin.register(EmailConfiguration)
class EmailConfigurationAdmin(admin.ModelAdmin):
    list_display = ('host', 'port', 'username', 'from_name', 'from_email', 'use_tls', 'use_ssl', 'is_active', 'updated_at')
    readonly_fields = ('updated_at',)

    def has_add_permission(self, request):
        return not EmailConfiguration.objects.exists()

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(EmailTemplate)
class EmailTemplateAdmin(admin.ModelAdmin):
    list_display = ('name', 'template_key', 'subject', 'updated_at')
    search_fields = ('name', 'template_key', 'subject')


@admin.register(EmailLog)
class EmailLogAdmin(admin.ModelAdmin):
    list_display = ('sent_at', 'recipient', 'subject', 'status', 'sent_by', 'resend_count')
    list_filter = ('status', 'sent_at')
    search_fields = ('recipient', 'subject', 'error_message')
    readonly_fields = ('sent_at', 'recipient', 'subject', 'status', 'error_message', 'sent_by', 'resend_count', 'last_attempt_at')

    def has_add_permission(self, request):
        return False


@admin.register(NewsletterSubscriber)
class NewsletterSubscriberAdmin(admin.ModelAdmin):
    list_display = ('email', 'name', 'is_active', 'subscribed_at')
    list_filter = ('is_active', 'subscribed_at')
    search_fields = ('email', 'name')
