from django.contrib import admin
from .models import PartnerOrganization, PartnershipProposal


@admin.register(PartnerOrganization)
class PartnerOrganizationAdmin(admin.ModelAdmin):
    list_display = ('name', 'tier', 'website_url', 'order', 'is_active')
    list_filter = ('tier', 'is_active')
    search_fields = ('name', 'description')
    prepopulated_fields = {'slug': ('name',)}


@admin.register(PartnershipProposal)
class PartnershipProposalAdmin(admin.ModelAdmin):
    list_display = ('reference_no', 'organization_name', 'contact_person', 'org_type', 'support_type', 'status', 'submitted_at')
    list_filter = ('status', 'support_type', 'org_type')
    search_fields = ('reference_no', 'organization_name', 'contact_person', 'email')
    readonly_fields = ('reference_no', 'submitted_at')
