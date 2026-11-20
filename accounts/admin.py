from django.contrib import admin, messages
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin
from django.contrib.auth.models import User

from .models import Profile
from .tokens import send_password_reset_link


class ProfileInline(admin.StackedInline):
    model = Profile
    can_delete = False
    fk_name = 'user'
    readonly_fields = ('approved_by', 'approved_at', 'last_reset_sent_at', 'created_at', 'updated_at')


class CustomUserAdmin(BaseUserAdmin):
    inlines = (ProfileInline,)
    list_display = ('username', 'email', 'first_name', 'last_name', 'get_role', 'get_status', 'get_last_reset', 'is_staff')
    list_select_related = ('profile',)
    actions = ['action_approve_users', 'action_suspend_users', 'action_send_reset_link']

    @admin.display(description='Role', ordering='profile__role')
    def get_role(self, obj):
        return obj.profile.get_role_display() if hasattr(obj, 'profile') else '-'

    @admin.display(description='Status', ordering='profile__status')
    def get_status(self, obj):
        return obj.profile.get_status_display() if hasattr(obj, 'profile') else '-'

    @admin.display(description='Last Reset Sent', ordering='profile__last_reset_sent_at')
    def get_last_reset(self, obj):
        return obj.profile.last_reset_sent_at if hasattr(obj, 'profile') else None

    @admin.action(description='Approve selected users')
    def action_approve_users(self, request, queryset):
        count = 0
        for u in queryset.select_related('profile'):
            if hasattr(u, 'profile'):
                u.profile.mark_approved(actor=request.user)
                count += 1
        self.message_user(request, f"{count} user(s) approved.", messages.SUCCESS)

    @admin.action(description='Suspend selected users')
    def action_suspend_users(self, request, queryset):
        count = 0
        for u in queryset.select_related('profile'):
            if hasattr(u, 'profile') and not u.is_superuser:
                u.profile.mark_suspended()
                count += 1
        self.message_user(request, f"{count} user(s) suspended.", messages.WARNING)

    @admin.action(description='Send / Resend password reset link')
    def action_send_reset_link(self, request, queryset):
        sent = 0
        for u in queryset:
            ok, _ = send_password_reset_link(u, request=request)
            if ok:
                sent += 1
        self.message_user(request, f"Password reset link sent to {sent} user(s).", messages.SUCCESS)


admin.site.unregister(User)
admin.site.register(User, CustomUserAdmin)


@admin.register(Profile)
class ProfileAdmin(admin.ModelAdmin):
    list_display = ('user', 'role', 'status', 'phone', 'approved_by', 'approved_at', 'last_reset_sent_at')
    list_filter = ('role', 'status', 'created_at')
    search_fields = ('user__username', 'user__email', 'phone')
    readonly_fields = ('approved_by', 'approved_at', 'last_reset_sent_at', 'created_at', 'updated_at')
    actions = ['approve_profiles', 'reject_profiles', 'suspend_profiles', 'send_reset_links']

    @admin.action(description='Approve selected profiles')
    def approve_profiles(self, request, queryset):
        for profile in queryset:
            profile.mark_approved(actor=request.user)
        self.message_user(request, f"{queryset.count()} profile(s) approved.", messages.SUCCESS)

    @admin.action(description='Reject selected profiles')
    def reject_profiles(self, request, queryset):
        for profile in queryset:
            profile.mark_rejected(reason="Rejected via admin bulk action.")
        self.message_user(request, f"{queryset.count()} profile(s) rejected.", messages.WARNING)

    @admin.action(description='Suspend selected profiles')
    def suspend_profiles(self, request, queryset):
        for profile in queryset:
            if not profile.user.is_superuser:
                profile.mark_suspended()
        self.message_user(request, "Selected non-superuser profiles suspended.", messages.WARNING)

    @admin.action(description='Send / Resend password reset link')
    def send_reset_links(self, request, queryset):
        sent = 0
        for profile in queryset.select_related('user'):
            ok, _ = send_password_reset_link(profile.user, request=request)
            if ok:
                sent += 1
        self.message_user(request, f"Reset link sent to {sent} user(s).", messages.SUCCESS)
