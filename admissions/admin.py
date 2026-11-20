from django.contrib import admin
from .models import Cohort, TraineeApplication


@admin.register(Cohort)
class CohortAdmin(admin.ModelAdmin):
    list_display = ('name', 'program', 'start_date', 'end_date', 'capacity', 'status', 'is_active')
    list_filter = ('status', 'program', 'is_active')
    search_fields = ('name', 'program__title')
    prepopulated_fields = {'slug': ('name',)}


@admin.register(TraineeApplication)
class TraineeApplicationAdmin(admin.ModelAdmin):
    list_display = ('reference_no', 'full_name', 'program', 'cohort', 'sub_county_ward', 'status', 'applied_at')
    list_filter = ('status', 'program', 'gender', 'applied_at')
    search_fields = ('reference_no', 'full_name', 'phone_whatsapp', 'email', 'sub_county_ward')
    readonly_fields = ('reference_no', 'applied_at')
