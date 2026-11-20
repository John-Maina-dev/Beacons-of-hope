from django.contrib import admin
from .models import ContactMessage, Notification, UserNotificationPreference


@admin.register(Notification)
class NotificationAdmin(admin.ModelAdmin):
    list_display = ('title', 'recipient', 'target_role', 'notification_type', 'is_broadcast', 'is_read', 'created_at')
    list_filter = ('notification_type', 'is_broadcast', 'is_read', 'created_at')
    search_fields = ('title', 'message', 'recipient__username')


@admin.register(UserNotificationPreference)
class UserNotificationPreferenceAdmin(admin.ModelAdmin):
    list_display = ('user', 'email_on_approval', 'email_on_announcements', 'in_app_notifications', 'updated_at')
    search_fields = ('user__username', 'user__email')


@admin.register(ContactMessage)
class ContactMessageAdmin(admin.ModelAdmin):
    list_display = ('name', 'email', 'subject', 'is_read', 'is_archived', 'replied_at', 'created_at')
    list_filter = ('is_read', 'is_archived', 'created_at')
    search_fields = ('name', 'email', 'subject', 'message')
    readonly_fields = ('created_at',)
