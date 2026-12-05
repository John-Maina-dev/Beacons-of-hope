from django.urls import path
from admissions import views as admissions_views
from donations import views as donations_views
from partnerships import views as partnerships_views
from programs import views as programs_views
from volunteers import views as volunteers_views
from . import applications_center_views, superadmin_views, views

app_name = 'dashboard'

urlpatterns = [
    # 1. Overview
    path('', views.OverviewView.as_view(), name='overview'),

    # 1b. Unified Applications Center & Automation Settings
    path('applications/', applications_center_views.applications_center_view, name='applications_center'),
    path('applications/settings/', applications_center_views.automation_settings_view, name='automation_settings'),
    path('applications/bulk-action/', applications_center_views.applications_center_bulk_action_view, name='applications_center_bulk_action'),
    path('applications/export/<str:fmt>/', applications_center_views.applications_center_export_view, name='applications_center_export'),
    path('applications/<str:source_type>/<int:record_id>/', applications_center_views.application_center_detail_view, name='application_center_detail'),

    # 2. Users & Roles
    path('users/', views.ManageUsersView.as_view(), name='users'),
    path('users/export/csv/', views.export_users_csv, name='users_export_csv'),
    path('users/<int:user_id>/impersonate/', views.impersonate_user_view, name='users_impersonate'),
    path('users/<int:user_id>/delete/', views.delete_user_view, name='users_delete'),

    # Programs & Pathways (Phase A)
    path('programs/', programs_views.dashboard_programs_view, name='programs'),
    path('programs/<int:program_id>/edit/', programs_views.dashboard_program_edit_view, name='program_edit'),
    path('programs/<int:program_id>/toggle/', programs_views.dashboard_program_toggle_view, name='program_toggle'),
    path('programs/<int:program_id>/delete/', programs_views.dashboard_program_delete_view, name='program_delete'),

    # Trainee Admissions & Cohorts (Phase B)
    path('admissions/', admissions_views.dashboard_admissions_view, name='admissions'),
    path('admissions/<int:application_id>/', admissions_views.dashboard_application_detail_view, name='admissions_detail'),
    path('admissions/<int:application_id>/status/', admissions_views.dashboard_application_status_update, name='admissions_status_update'),
    path('admissions/export/csv/', admissions_views.export_admissions_csv, name='admissions_export_csv'),

    # Volunteers & Mentors (Phase C)
    path('volunteers/', volunteers_views.dashboard_volunteers_view, name='volunteers'),
    path('mentors/', volunteers_views.dashboard_mentors_view, name='mentors'),
    path('volunteers/<int:application_id>/status/', volunteers_views.dashboard_volunteer_status_update, name='volunteer_status_update'),
    path('volunteers/<int:application_id>/resend-invite/', volunteers_views.dashboard_volunteer_resend_invite_view, name='volunteer_resend_invite'),
    path('volunteers/opportunities/<int:opp_id>/toggle/', volunteers_views.dashboard_opportunity_toggle, name='volunteer_opp_toggle'),
    path('volunteers/export/csv/', volunteers_views.export_volunteers_csv, name='volunteers_export_csv'),

    # Donations & Financial Ledger (Phase D)
    path('donations/', donations_views.dashboard_donations_view, name='donations'),
    path('donations/errors/', donations_views.dashboard_payment_errors_view, name='payment_errors'),
    path('donations/errors/export/csv/', donations_views.export_payment_errors_csv, name='payment_errors_export_csv'),
    path('donations/errors/delete/', donations_views.dashboard_payment_errors_delete, name='payment_errors_delete'),
    path('donations/<int:donation_id>/status/', donations_views.dashboard_donation_status_update, name='donation_status_update'),
    path('donations/<int:donation_id>/requery/', donations_views.dashboard_donation_requery, name='donation_requery'),
    path('donations/transparency/<int:doc_id>/toggle/', donations_views.dashboard_transparency_toggle, name='transparency_toggle'),
    path('donations/transparency/<int:doc_id>/delete/', donations_views.dashboard_transparency_delete, name='transparency_delete'),
    path('donations/export/csv/', donations_views.export_donations_csv, name='donations_export_csv'),
    path('donations/export/xlsx/', donations_views.export_donations_excel, name='donations_export_xlsx'),

    # Payment & Messaging Integrations
    path('integrations/', views.integrations_view, name='integrations'),
    path('integrations/mpesa/', views.integrations_view, name='mpesa_integrations'),
    path('integrations/paypal/', views.paypal_integrations_view, name='paypal_integrations'),
    path('integrations/test-mpesa/', views.test_mpesa_connection_view, name='test_mpesa_connection'),
    path('integrations/test-paypal/', views.test_paypal_connection_view, name='test_paypal_connection'),
    path('integrations/test-sms/', views.test_sms_connection_view, name='test_sms_connection'),

    # Partnerships & Proposals (Phase E)
    path('partnerships/', partnerships_views.dashboard_partnerships_view, name='partnerships'),
    path('partnerships/<int:proposal_id>/', partnerships_views.dashboard_proposal_detail_view, name='partnership_detail'),
    path('partnerships/<int:proposal_id>/', partnerships_views.dashboard_proposal_detail_view, name='proposal_detail'),
    path('partnerships/<int:proposal_id>/status/', partnerships_views.dashboard_proposal_status_update, name='proposal_status_update'),
    path('partnerships/<int:proposal_id>/edit/', superadmin_views.partnership_proposal_edit_view, name='partnership_edit'),
    path('partnerships/<int:proposal_id>/edit/', superadmin_views.partnership_proposal_edit_view, name='proposal_edit'),
    path('partnerships/<int:proposal_id>/delete/', superadmin_views.partnership_proposal_delete_view, name='partnership_delete'),
    path('partnerships/<int:proposal_id>/delete/', superadmin_views.partnership_proposal_delete_view, name='proposal_delete'),
    path('partnerships/bulk-action/', superadmin_views.partnership_bulk_action_view, name='partnership_bulk_action'),
    path('partnerships/bulk-action/', superadmin_views.partnership_bulk_action_view, name='proposal_bulk_action'),
    path('partnerships/orgs/<int:partner_id>/toggle/', partnerships_views.dashboard_partner_toggle, name='partner_toggle'),
    path('partnerships/orgs/<int:partner_id>/edit/', superadmin_views.partner_org_edit_view, name='partner_edit'),
    path('partnerships/orgs/<int:partner_id>/delete/', partnerships_views.dashboard_partner_delete, name='partner_delete'),
    path('partnerships/export/csv/', partnerships_views.export_partnerships_csv, name='partnerships_export_csv'),

    # 3. Homepage & Slider
    path('home-settings/', views.home_settings_view, name='home_settings'),
    path('home-settings/slides/<int:slide_id>/delete/', views.delete_hero_slide, name='delete_hero_slide'),
    path('home-settings/sections/<int:section_id>/toggle/', views.toggle_home_section, name='toggle_home_section'),
    path('home-settings/slides/reorder/', views.reorder_slides_ajax, name='reorder_slides_ajax'),
    path('home-settings/sections/reorder/', views.reorder_sections_ajax, name='reorder_sections_ajax'),

    # 4. Global Site Settings Singleton & Categories Manager
    path('site-settings/', views.site_settings_view, name='site_settings'),
    path('categories/', views.categories_manage_view, name='categories_manage'),

    # 5. Content & Story Publishing
    path('content/', views.content_view, name='content'),

    # 6. Gallery & Unlimited Media Pipeline
    path('gallery/', views.gallery_view, name='gallery'),
    path('media/s3/presign/', views.s3_presign_upload_view, name='s3_presign_upload'),
    path('gallery/album/<int:album_id>/', views.album_manage_view, name='album_manage'),
    path('gallery/album/<int:album_id>/upload/', views.gallery_upload_ajax, name='gallery_upload_ajax'),
    path('gallery/album/<int:album_id>/register-direct/', views.gallery_register_direct_upload_view, name='gallery_register_direct_upload'),
    path('gallery/album/<int:album_id>/status/', views.album_media_status_ajax, name='album_media_status_ajax'),
    path('gallery/media/reorder/', views.reorder_media_ajax, name='reorder_media_ajax'),

    # 7. Mailer, Member Communications & Notifications
    path('member-communications/', views.member_communications_view, name='member_communications'),
    path('mailer/', views.mailer_view, name='mailer'),
    path('mailer/test-connection/', views.test_smtp_connection_view, name='test_smtp_connection'),
    path('mailer/resend/<int:log_id>/', views.resend_failed_email_view, name='resend_failed_email'),
    path('mailer/templates/<int:template_id>/edit/', views.edit_email_template_view, name='edit_email_template'),
    path('mailer/templates/<int:template_id>/preview/', views.preview_email_template_view, name='preview_email_template'),
    path('mailer/subscribers/toggle/<int:sub_id>/', views.toggle_subscriber_view, name='toggle_subscriber'),
    path('mailer/subscribers/delete/<int:sub_id>/', views.delete_subscriber_view, name='delete_subscriber'),
    path('mailer/subscribers/export/csv/', views.export_subscribers_csv, name='export_subscribers_csv'),
    path('mailer/logs/export/csv/', views.export_email_logs_csv, name='export_email_logs_csv'),
    path('notifications/', views.notifications_view, name='notifications'),

    # 8. Audit Trail & Backups
    path('audit/', views.audit_view, name='audit'),
    path('audit/', views.audit_view, name='audit_log'),
    path('audit/export/csv/', superadmin_views.audit_export_csv_view, name='audit_export_csv'),
    path('audit/purge/', superadmin_views.audit_purge_view, name='audit_purge'),
    path('audit/purge/', superadmin_views.audit_purge_view, name='audit_manage'),
    path('backups/', views.backups_view, name='backups'),

    # 9. Trash / Archive Center & Super Admin / Plain-English Editor Endpoints
    path('trash/', superadmin_views.trash_center_view, name='trash'),
    path('trash/', superadmin_views.trash_center_view, name='trash_center'),
    path('editor/upload-image/', superadmin_views.editor_upload_image_view, name='editor_upload_image'),

    # Users & Role Permissions Matrix
    path('users/<int:user_id>/', superadmin_views.user_edit_view, name='user_detail'),
    path('users/<int:user_id>/edit/', superadmin_views.user_edit_view, name='user_edit'),
    path('users/role-permissions/', superadmin_views.role_permissions_update_view, name='role_permissions_update'),

    # Volunteers Full CRUD
    path('volunteers/<int:application_id>/edit/', superadmin_views.volunteer_application_edit_view, name='volunteer_edit'),
    path('volunteers/<int:application_id>/edit/', superadmin_views.volunteer_application_edit_view, name='volunteer_app_edit'),
    path('volunteers/<int:application_id>/delete/', superadmin_views.volunteer_application_delete_view, name='volunteer_delete'),
    path('volunteers/<int:application_id>/delete/', superadmin_views.volunteer_application_delete_view, name='volunteer_app_delete'),
    path('volunteers/opportunities/<int:opp_id>/edit/', superadmin_views.volunteer_opportunity_edit_view, name='volunteer_opp_edit'),
    path('volunteers/opportunities/<int:opp_id>/delete/', superadmin_views.volunteer_opportunity_delete_view, name='volunteer_opp_delete'),

    # Trainees / Admissions Full CRUD & Bulk Actions
    path('admissions/<int:application_id>/edit/', superadmin_views.trainee_application_edit_view, name='admissions_edit'),
    path('admissions/<int:application_id>/edit/', superadmin_views.trainee_application_edit_view, name='trainee_app_edit'),
    path('admissions/<int:application_id>/delete/', superadmin_views.trainee_application_delete_view, name='admissions_delete'),
    path('admissions/<int:application_id>/delete/', superadmin_views.trainee_application_delete_view, name='trainee_app_delete'),
    path('admissions/bulk-action/', superadmin_views.trainee_bulk_action_view, name='admissions_bulk_action'),
    path('admissions/bulk-action/', superadmin_views.trainee_bulk_action_view, name='trainee_bulk_delete'),
    path('admissions/cohorts/<int:cohort_id>/edit/', superadmin_views.cohort_edit_view, name='cohort_edit'),
    path('admissions/cohorts/<int:cohort_id>/delete/', superadmin_views.cohort_delete_view, name='cohort_delete'),

    # Donations & Transparency Full CRUD
    path('donations/<int:donation_id>/edit/', superadmin_views.donation_edit_view, name='donation_edit'),
    path('donations/<int:donation_id>/delete/', superadmin_views.donation_delete_view, name='donation_delete'),
    path('donations/transparency/<int:doc_id>/edit/', superadmin_views.transparency_doc_edit_view, name='transparency_edit'),

    # Notifications Full CRUD
    path('notifications/manage/', superadmin_views.notifications_manage_action_view, name='notifications_manage'),

    # Guided Stories, Submissions, Content Pages, News, FAQs, Homepage, Gallery & Email Logs
    path('content/stories/save/', superadmin_views.story_save_view, name='story_create'),
    path('content/stories/save/', superadmin_views.story_save_view, name='story_save'),
    path('content/stories/<int:story_id>/save/', superadmin_views.story_save_view, name='story_edit'),
    path('content/stories/<int:story_id>/delete/', superadmin_views.story_delete_view, name='story_delete'),
    path('content/submissions/<int:submission_id>/action/', superadmin_views.story_submission_action_view, name='story_submission_action'),
    path('content/manage/', superadmin_views.content_item_manage_view, name='content_item_manage'),
    path('home-settings/manage/', superadmin_views.home_item_manage_view, name='home_item_manage'),
    path('gallery/manage/', superadmin_views.gallery_item_manage_view, name='gallery_item_manage'),
    path('mailer/logs/manage/', superadmin_views.email_log_manage_view, name='email_log_manage'),
    path('partnerships/manage/', superadmin_views.partnership_manage_view, name='partnership_manage'),
]
