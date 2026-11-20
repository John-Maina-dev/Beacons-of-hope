from django.contrib import admin
from .models import VolunteerOpportunity, VolunteerApplication


@admin.register(VolunteerOpportunity)
class VolunteerOpportunityAdmin(admin.ModelAdmin):
    list_display = ('title', 'category', 'location', 'time_commitment', 'is_active', 'order')
    list_filter = ('category', 'is_active')
    search_fields = ('title', 'description')
    prepopulated_fields = {'slug': ('title',)}


@admin.register(VolunteerApplication)
class VolunteerApplicationAdmin(admin.ModelAdmin):
    list_display = ('reference_no', 'full_name', 'email', 'country_of_origin', 'applicant_type', 'status', 'created_at')
    list_filter = ('status', 'applicant_type', 'area_of_interest')
    search_fields = ('reference_no', 'full_name', 'email', 'phone')
    readonly_fields = ('reference_no', 'created_at')
