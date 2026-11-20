from django.contrib import admin
from .models import Program


@admin.register(Program)
class ProgramAdmin(admin.ModelAdmin):
    list_display = ('title', 'track', 'duration', 'tuition_status', 'is_active', 'order')
    list_filter = ('track', 'is_active')
    search_fields = ('title', 'summary', 'location')
    prepopulated_fields = {'slug': ('title',)}
    list_editable = ('is_active', 'order')
